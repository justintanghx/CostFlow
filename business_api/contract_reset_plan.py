"""Explicit one-run historical contract reset planning, never a default policy.

The owning replacement transaction compares the complete current snapshot
before applying canonical patches. Ordinary jobs never inherit the exception.
"""

from copy import deepcopy
from datetime import datetime

from .contract_edit_history import CONTRACT_INPUTS
from .source_contract_import import digest

SCOPE = "historical_contract_inputs_and_allocations_once"
TABLES = frozenset(
    {
        "cloud_contract_ledger",
        "cloud_contract_ledger_lines",
        "cloud_contract_row_overrides",
        "split_rows",
        "cloud_custom_cell_values",
    }
)
PROTECTED_FLOW_FIELDS = (
    "split_amount",
    "recognized_project_name",
    "recognized_cost_code",
    "recognized_project_id",
    "recognized_project_state",
    "recognized_cost_code_state",
    "recognized_cost_code_desc",
)


def build_reset_plan(snapshot, *, run_id, cutoff):
    if not run_id or not isinstance(run_id, str):
        raise ValueError("explicit reset run required")
    instant = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("timezone-aware cutoff required")
    if set(snapshot) != TABLES:
        raise ValueError("complete reset inventory required")
    for row in snapshot["cloud_custom_cell_values"]:
        if row.get("view_key") != "contract_ledger":
            raise ValueError("noncontract cell outside reset")
    patches = []
    for row in snapshot["cloud_contract_row_overrides"]:
        if row.get("is_deleted"):
            continue
        patches.append(
            {
                "table": "cloud_contract_row_overrides",
                "identity": row["row_id"],
                "before_hash": digest(row),
                "expected_revision": row["revision"],
                "changes": {"is_deleted": 1},
                "retain_original_choice_and_audit": True,
            }
        )
    for row in snapshot["split_rows"]:
        import json

        raw = row.get("leaf_overrides_json") or "{}"
        raw = json.loads(raw) if isinstance(raw, str) else deepcopy(raw)
        contract_data = row.get("raw_json") or "{}"
        contract_data = (
            json.loads(contract_data) if isinstance(contract_data, str) else contract_data
        )
        choices = {
            r["row_id"] for r in snapshot["cloud_contract_row_overrides"] if not r.get("is_deleted")
        }
        if (
            "attributed_contract" not in raw
            and not contract_data.get("contract_allocation")
            and row["row_id"] not in choices
        ):
            continue
        after = {k: v for k, v in raw.items() if k != "attributed_contract"}
        patches.append(
            {
                "table": "split_rows",
                "identity": row["row_id"],
                "before_hash": digest(row),
                "expected_revision": row["revision"],
                "changes": {
                    "leaf_overrides_json": after,
                    "raw_json": {
                        **{k: v for k, v in contract_data.items() if k != "contract_allocation"},
                        "contract_attribution_origin": "automatic",
                    },
                },
                "protected_flow_values": {k: row.get(k) for k in PROTECTED_FLOW_FIELDS},
            }
        )
    plan = {
        "scope": SCOPE,
        "run_id": run_id,
        "cutoff": instant.isoformat(),
        "snapshot_hash": digest(snapshot),
        "inventory_counts": {k: len(v) for k, v in snapshot.items()},
        "contract_input_fields": {k: list(v[1]) for k, v in CONTRACT_INPUTS.items()},
        "patches": patches,
        "default_protection_changed": False,
        "reversible": True,
    }
    return {**plan, "plan_hash": digest(plan)}


def validate_reset_plan(plan, current_snapshot, *, run_id):
    body = {k: v for k, v in plan.items() if k != "plan_hash"}
    if (
        plan.get("scope") != SCOPE
        or plan.get("run_id") != run_id
        or digest(body) != plan.get("plan_hash")
    ):
        raise ValueError("reset run binding invalid")
    if digest(current_snapshot) != plan["snapshot_hash"]:
        raise ValueError("new or changed input protected; reset repreview required")
    canonical = build_reset_plan(current_snapshot, run_id=run_id, cutoff=plan["cutoff"])
    if plan != canonical:
        raise ValueError("reset patches differ from canonical protected-field plan")
    return deepcopy(plan["patches"])


async def apply_reset_patches(cur, plan, before, *, org_id):
    """Only called by the original snapshotted replacement transaction."""
    import json

    from .source_contract_rebuild import publish_recovery_input_revisions

    patches = validate_reset_plan(plan, before, run_id=plan["run_id"])
    rows_after = []
    counts = {"choices": 0, "flow_contract_keys": 0}
    for patch in patches:
        table = patch["table"]
        if table == "cloud_contract_row_overrides":
            await cur.execute(
                "update cloud_contract_row_overrides set is_deleted=1,deleted_at=now(),updated_at=now(),revision=revision+1 "
                "where org_id=%s and row_id=%s and revision=%s and coalesce(is_deleted,0)=0 returning to_jsonb(cloud_contract_row_overrides) as row_data",
                (org_id, patch["identity"], patch["expected_revision"]),
            )
            count = "choices"
        elif table == "split_rows":
            await cur.execute(
                "update split_rows set leaf_overrides_json=%s,raw_json=%s,updated_at=extract(epoch from now()),revision=revision+1 "
                "where org_id=%s and row_id=%s and revision=%s returning to_jsonb(split_rows) as row_data",
                (
                    json.dumps(patch["changes"]["leaf_overrides_json"], sort_keys=True),
                    json.dumps(patch["changes"]["raw_json"], sort_keys=True),
                    org_id,
                    patch["identity"],
                    patch["expected_revision"],
                ),
            )
            count = "flow_contract_keys"
        else:
            raise ValueError("reset table not approved")
        row = await cur.fetchone()
        if row is None:
            raise ValueError("new manual edit protected; reset compare-and-swap failed")
        row = dict(row["row_data"])
        if table == "split_rows":
            if any(row.get(k) != v for k, v in patch["protected_flow_values"].items()):
                raise ValueError("protected flow value changed")
            rows_after.append(
                {"row_id": row["row_id"], "row_hash": digest(row), "revision": row["revision"]}
            )
        await publish_recovery_input_revisions(cur, table, [row])
        counts[count] += 1
    return {
        "scope": SCOPE,
        "run_id": plan["run_id"],
        "cutoff": plan["cutoff"],
        "plan_hash": plan["plan_hash"],
        "counts": counts,
        "post_reset_flow_rows": rows_after,
        "default_protection_changed": False,
    }


async def bind_reset_sources(cur, job, sources):
    """Rebuild job can use the exception only for unchanged, journal-bound rows."""
    import json

    for source in sources:
        source.pop("_historical_contract_reset_rows", None)
    scope = job.get("request_scope") or {}
    scope = json.loads(scope) if isinstance(scope, str) else scope
    rebuild_id = scope.get("historical_reset_rebuild_id")
    if not rebuild_id:
        return
    if scope.get("source_contract_rebuild") is not True:
        raise ValueError("reset requires original rebuild queue scope")
    await cur.execute(
        "select result,status from business_source_contract_rebuilds where org_id=%s and rebuild_id=%s",
        ("local", rebuild_id),
    )
    journal = await cur.fetchone()
    if not journal or journal["status"] != "applied":
        raise ValueError("reset journal not applied")
    result = journal["result"]
    result = json.loads(result) if isinstance(result, str) else result
    reset = result.get("historical_contract_reset") or {}
    if reset.get("scope") != SCOPE or not reset.get("plan_hash"):
        raise ValueError("reset journal scope invalid")
    expected = {r["row_id"]: r for r in reset.get("post_reset_flow_rows", [])}
    if not expected:
        return
    # Existing publication locks/final input guards still protect changes after
    # this read. Changed rows keep ordinary manual behavior, never reset again.
    await cur.execute(
        "select to_jsonb(t) as row_data from split_rows t where org_id=%s and row_id=any(%s::text[]) "
        "and not exists(select 1 from cloud_contract_row_overrides a where a.org_id=t.org_id "
        "and a.row_id=t.row_id and coalesce(a.is_deleted,0)=0)",
        ("local", list(expected)),
    )
    by_record = {}
    for item in await cur.fetchall():
        row = item["row_data"]
        bound = expected[row["row_id"]]
        if row.get("revision") == bound["revision"] and digest(row) == bound["row_hash"]:
            by_record.setdefault(row.get("record_key"), []).append(row["row_id"])
    for source in sources:
        source["_historical_contract_reset_rows"] = by_record.get(source.get("record_key"), [])

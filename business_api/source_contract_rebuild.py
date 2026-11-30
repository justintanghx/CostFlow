"""Recoverable ledger replacement inside the existing authorized import fence.

No connection, actor, permission or schedule is created here. The import owns
the short transaction; historic flow reidentification runs in existing jobs.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from io import BytesIO

from costflow.services.contract_manual_migration import (
    ContractLineIdentity,
    ContractReferenceIdentity,
    plan_manual_reference,
)
from costflow.services.contract_source_records import assess_source_contract_packet

from .source_contract_import import _digest_safe_shape, digest

REPLACE_MODE = "replace_all_recoverable"
TABLES = {
    "cloud_contract_ledger": ("id", "true"),
    "cloud_contract_ledger_lines": ("id", "true"),
    "cloud_contract_row_overrides": ("row_id", "true"),
    "split_rows": ("row_id", "(leaf_overrides_json::jsonb ? 'attributed_contract' "
        "or coalesce(nullif(raw_json,''),'{}')::jsonb ? 'contract_allocation' "
        "or exists(select 1 from cloud_contract_row_overrides a "
        "where a.org_id={alias}.org_id and a.row_id={alias}.row_id))"),
    "cloud_custom_cell_values": (
        "row_key,column_key,view_key",
        "view_key='contract_ledger'",
    ),
}


def _snapshot_json_bytes(value):
    """Serialize complete snapshots without retaining a whole Unicode copy."""
    if not _digest_safe_shape(value):
        return json.dumps(value, ensure_ascii=False).encode()
    try:
        with BytesIO() as buffer:
            for chunk in json.JSONEncoder(ensure_ascii=False).iterencode(value):
                buffer.write(chunk.encode())
            return buffer.getvalue()
    except RecursionError:
        return json.dumps(value, ensure_ascii=False).encode()


def obj(value):
    if isinstance(value, str) and not value.strip():
        return {}
    result = json.loads(value) if isinstance(value, str) else value or {}
    if not isinstance(result, dict):
        raise ValueError("source_contract_rebuild_metadata_invalid")
    return result


async def read_rebuild_snapshot(cur, *, org_id, fixed_split_row_ids=()):
    """Read latest inputs, including manual choices committed during preparation."""
    result = {}
    for table, (order, predicate) in TABLES.items():
        predicate=predicate.replace("{alias}","t")
        params = (org_id,)
        if table == "split_rows" and fixed_split_row_ids:
            predicate = f"({predicate}) or t.row_id=any(%s::text[])"
            params = (org_id, sorted(set(fixed_split_row_ids)))
        await cur.execute(
            f"select to_jsonb(t) as row_data from {table} t "
            f"where org_id=%s and ({predicate}) order by {order}",
            params,
        )
        result[table] = [row["row_data"] for row in await cur.fetchall()]
    return result


def ledger_snapshot_hash(snapshot):
    """OCC preview token prevents replacing new ledger edits with an old preview."""
    return digest(
        {
            k: snapshot[k]
            for k in (
                "cloud_contract_ledger",
                "cloud_contract_ledger_lines",
                "cloud_custom_cell_values",
            )
        }
    )


def reference_identity(head, lines, *, packet=None, dictionary=frozenset()):
    raw = obj(head.get("raw_json"))
    packet = packet or raw.get("_source_contract")
    if packet:
        assessed = assess_source_contract_packet(
            packet, contract_id=head["id"], dictionary=dictionary
        )
        contract = assessed.contract
        return ContractReferenceIdentity(
            head["id"],
            tuple(packet["source_identity"]),
            tuple(contract.projects),
            contract.supplier_key,
            contract.scope,
            contract.signed_date,
            contract.awarded,
            contract.change_order,
            tuple(
                ContractLineIdentity(line.line_id, line.project_id, line.code)
                for line in contract.details
            ),
            assessed.eligible,
        )
    # Legacy captions/amounts cannot prove a complete business identity. A
    # retained provider identity may still prove the source; line mapping then
    # requires unchanged project/code, never an ordinal or equal amount.
    identity = raw.get("source_identity") or ()
    if not isinstance(identity, (tuple, list)) or len(identity) != 5:
        identity = ()
    active = [line for line in lines if not line.get("is_deleted")]
    projects = tuple(
        sorted(
            {str(line.get("project_id") or head.get("project_id") or "") for line in active}
            | {str(head.get("project_id") or "")} - {""}
        )
    )
    return ContractReferenceIdentity(
        head["id"],
        tuple(identity),
        projects,
        str(head.get("vendor_id") or ""),
        str(head.get("contract_name") or ""),
        str(head.get("signed_date") or ""),
        raw.get("source_awarded") if type(raw.get("source_awarded")) is bool else None,
        raw.get("source_change_order") if type(raw.get("source_change_order")) is bool else None,
        tuple(
            ContractLineIdentity(
                line["id"],
                str(line.get("project_id") or head.get("project_id") or ""),
                str(line.get("scope_cost_code") or ""),
            )
            for line in active
        ),
    )


def manual_reference_plans(before, packets, dictionary):
    heads = {row["id"]: row for row in before["cloud_contract_ledger"]}
    lines = before["cloud_contract_ledger_lines"]
    old = {
        cid: reference_identity(head, [line for line in lines if line["contract_id"] == cid])
        for cid, head in heads.items()
    }
    replacements = tuple(
        reference_identity(
            {"id": packet["source_contract"]["contract_id"]},
            [],
            packet=packet,
            dictionary=dictionary,
        )
        for packet in packets
    )
    manual = {row["row_id"]: row for row in before["split_rows"]}
    plans = []
    for choice in before["cloud_contract_row_overrides"]:
        if choice.get("is_deleted"):
            continue
        ids = json.loads(choice.get("contract_ids_json") or "[]")
        if not isinstance(ids, list):
            raise ValueError("source_contract_manual_ids_invalid")
        row = manual.get(choice["row_id"], {})
        snapshot = {**row, **choice}
        # Preserve a multi-selection as pending, rather than treating its first
        # contract as the entire manual decision.
        first = ids[0] if ids else ""
        snapshot["contract_id"] = first
        plan = plan_manual_reference(snapshot, old.get(first), replacements, explicit_clear=not ids)
        plans.append((choice["row_id"], plan))
    # A split-only manual line choice must also remain protected and visible.
    seen = {row_id for row_id, _ in plans}
    line_owner = {line["id"]: line["contract_id"] for line in lines}
    for row_id, row in manual.items():
        if row_id in seen or row.get("is_deleted"):
            continue
        line_id = obj(row.get("leaf_overrides_json")).get("attributed_contract")
        cid = line_owner.get(line_id, "")
        snapshot = {**row, "contract_id": cid}
        plans.append(
            (
                row_id,
                plan_manual_reference(
                    snapshot,
                    old.get(cid),
                    replacements,
                    old_line_id=str(line_id or ""),
                    explicit_clear=line_id == "",
                ),
            )
        )
    return plans


def replacement_id(metadata):
    """One identity for journal creation and terminal receipt lookup."""
    identity = {"source": metadata["source_hash"], "before": metadata["expected_ledger_hash"]}
    reset = metadata.get("historical_contract_reset")
    if reset is not None:
        identity["historical_reset_plan_hash"] = reset["plan_hash"]
    return digest(identity)


async def read_replacement_result(cur, metadata, *, org_id):
    await cur.execute(
        "select result from business_source_contract_rebuilds where org_id=%s and rebuild_id=%s",
        (org_id, replacement_id(metadata)),
    )
    saved = await cur.fetchone()
    if not saved:
        raise ValueError("source_contract_rebuild_terminal_result_missing")
    return saved["result"]


async def begin_replacement(cur, parsed, *, user):
    if parsed.source_metadata.get("mode") != REPLACE_MODE:
        return None
    expected = parsed.source_metadata.get("expected_ledger_hash")
    if not isinstance(expected, str) or len(expected) != 64:
        raise ValueError("source_contract_rebuild_preview_required")
    reset = parsed.source_metadata.get("historical_contract_reset")
    if reset is not None:
        # Short transaction only: prevent a new manual input between inventory
        # validation and the recoverable reset. No global client read-only flag.
        await cur.execute("lock table cloud_contract_ledger,cloud_contract_ledger_lines,cloud_contract_row_overrides,cloud_custom_cell_values,split_rows in share row exclusive mode")
    before = await read_rebuild_snapshot(cur, org_id=user.org_id)
    if reset is not None:
        from .contract_reset_plan import validate_reset_plan
        validate_reset_plan(reset, before, run_id=reset.get("run_id"))
    rebuild_id = replacement_id(parsed.source_metadata)
    if reset is not None:
        parsed.source_metadata["historical_reset_rebuild_id"]=rebuild_id
    await cur.execute(
        "select status,after_snapshot from business_source_contract_rebuilds where org_id=%s and rebuild_id=%s",
        (user.org_id, rebuild_id),
    )
    previous = await cur.fetchone()
    if previous:
        if previous["status"] != "applied":
            raise ValueError("source_contract_rebuild_identity_already_consumed")
        if ledger_snapshot_hash(before) != ledger_snapshot_hash(previous["after_snapshot"]):
            raise ValueError("source_contract_ledger_changed_repreview_required")
        # A repeated, still-current manifest reuses its receipt. New manual
        # flow edits made after the completed operation remain untouched.
        return rebuild_id, None
    if ledger_snapshot_hash(before) != expected:
        raise ValueError("source_contract_ledger_changed_repreview_required")
    await cur.execute(
        """insert into business_source_contract_rebuilds
        (rebuild_id,org_id,actor_user_id,source_hash,before_hash,before_snapshot)
        values(%s,%s,%s,%s,%s,%s::jsonb) returning before_snapshot""",
        (
            rebuild_id,
            user.org_id,
            user.user_id,
            parsed.source_metadata["source_hash"],
            digest(before),
            json.dumps(before, ensure_ascii=False),
        ),
    )
    saved = await cur.fetchone()
    if not saved or digest(saved["before_snapshot"]) != digest(before):
        raise ValueError("source_contract_rebuild_snapshot_readback_failed")
    return (rebuild_id, before, reset) if reset is not None else (rebuild_id, before)


async def finish_replacement(cur, state, packets, dictionary, *, user, changed_rows):
    if state is None:
        return None
    from psycopg.types.json import Jsonb

    from .contract_edit_history import publish_cascade_line_revisions

    rebuild_id, before = state[:2]
    reset = state[2] if len(state)==3 else None
    ids = [packet["source_contract"]["contract_id"] for packet in packets]
    removed = {}
    for table, entity, predicate in (
        ("cloud_contract_ledger", "contract_ledger", "not(id=any(%s::text[]))"),
        ("cloud_contract_ledger_lines", "contract_ledger_line", "not(contract_id=any(%s::text[]))"),
    ):
        returning = "id,revision,contract_id" if entity == "contract_ledger_line" else "id,revision"
        await cur.execute(
            f"update {table} set is_deleted=1,deleted_at=now(),updated_at=now(),revision=revision+1 "
            f"where org_id=%s and coalesce(is_deleted,0)=0 and {predicate} returning {returning}",
            (user.org_id, ids),
        )
        rows = [dict(row) for row in await cur.fetchall()]
        removed[entity] = len(rows)
        changed_rows.extend(row.get("contract_id", row["id"]) for row in rows)
        await publish_cascade_line_revisions(cur, rows, entity_type=entity)
    # Contract-ledger manual values are part of the explicitly replaced input;
    # values in every other view remain untouched.
    await cur.execute(
        """update cloud_custom_cell_values set is_deleted=1,deleted_at=now(),updated_at=now(),revision=revision+1
        where org_id=%s and view_key='contract_ledger' and coalesce(is_deleted,0)=0 returning *""",
        (user.org_id,),
    )
    retired_cells = [dict(row) for row in await cur.fetchall()]
    changed_rows.extend(row["row_key"] for row in retired_cells)
    await publish_recovery_input_revisions(cur, "cloud_custom_cell_values", retired_cells)
    reset_result = None
    if reset is not None:
        from .contract_reset_plan import apply_reset_patches
        reset_result = await apply_reset_patches(cur, reset, before, org_id=user.org_id)
    plans = [] if reset is not None else manual_reference_plans(before, packets, dictionary)
    for row_id, plan in plans:
        original = plan.original_choice
        raw = obj(original.get("raw_json"))
        raw["contract_rebuild"] = {"rebuild_id": rebuild_id, **asdict(plan)}
        ids_json = original.get("contract_ids_json") or json.dumps(
            [plan.old_contract_id] if plan.old_contract_id else []
        )
        if plan.status == "migrated":
            ids_json = json.dumps([plan.new_contract_id])
            if plan.new_line_id:
                raw["allocation_line_id"] = plan.new_line_id
        # Pending references retain original IDs and snapshot, never become
        # active substitute contracts. Source matching excludes them.
        await cur.execute(
            """insert into cloud_contract_row_overrides
            (org_id,row_id,contract_ids_json,raw_json,created_at,updated_at,revision,is_deleted)
            values(%s,%s,%s,%s,now(),now(),1,0)
            on conflict(org_id,row_id) do update set contract_ids_json=excluded.contract_ids_json,
            raw_json=excluded.raw_json,updated_at=now(),revision=cloud_contract_row_overrides.revision+1
            returning *""",
            (user.org_id, row_id, ids_json, json.dumps(raw, ensure_ascii=False)),
        )
        await publish_recovery_input_revisions(
            cur, "cloud_contract_row_overrides", [dict(row) for row in await cur.fetchall()]
        )
        if plan.status == "migrated" and plan.new_line_id:
            await cur.execute(
                """update split_rows set leaf_overrides_json=
                (leaf_overrides_json::jsonb || jsonb_build_object('attributed_contract',%s::text))::text,
                revision=revision+1,updated_at=extract(epoch from now())
                where org_id=%s and row_id=%s and coalesce(is_deleted,0)=0
                and leaf_overrides_json::jsonb ? 'attributed_contract' returning *""",
                (plan.new_line_id, user.org_id, row_id),
            )
            await publish_recovery_input_revisions(cur, "split_rows", [dict(row) for row in await cur.fetchall()])
    after = await read_rebuild_snapshot(cur, org_id=user.org_id,
        fixed_split_row_ids=[row["row_id"] for row in before["split_rows"]])
    summary = {
        "rebuild_id": rebuild_id,
        "removed": removed,
        "manual_migrated": sum(plan.status == "migrated" for _, plan in plans),
        "manual_pending": sum(plan.status == "pending_restore" for _, plan in plans),
        "manual_clear": sum(plan.status == "manual_clear" for _, plan in plans),
        "historical_contract_reset": reset_result,
    }
    await cur.execute(
        """update business_source_contract_rebuilds set after_hash=%s,after_snapshot=%s::jsonb,
        result=%s::jsonb,status='applied',completed_at=now() where rebuild_id=%s""",
        (digest(after), Jsonb(after, dumps=_snapshot_json_bytes), json.dumps(summary), rebuild_id),
    )
    return summary


async def restore_replacement(cur, rebuild_id, *, user):
    """Restore under the caller's authenticated recovery transaction.

    Never overwrite changes made after replacement. This is an exact recovery
    of inputs, not a historical projection rollback; existing compute jobs must
    rebuild the authoritative outputs after this transaction commits.
    """
    from psycopg import sql

    from .contract_edit_history import publish_cascade_line_revisions
    from .dependency_scopes import lock_global_scope
    from .models import UserContext

    if (
        type(user) is not UserContext
        or user.org_id != "local"
        or user.role not in {"admin", "super_admin"}
        or not user.user_id
        or user.user_id == "local"
        or user.force_password_change
    ):
        raise ValueError("source_contract_global_recovery_actor_required")
    await lock_global_scope(cur, org_id=user.org_id)
    await cur.execute(
        "select * from business_source_contract_rebuilds where org_id=%s and rebuild_id=%s for update",
        (user.org_id, rebuild_id),
    )
    saved = await cur.fetchone()
    if not saved or saved["status"] != "applied":
        raise ValueError("source_contract_recovery_not_applied")
    before, after = saved["before_snapshot"], saved["after_snapshot"]
    if digest(before) != saved["before_hash"] or digest(after) != saved["after_hash"]:
        raise ValueError("source_contract_recovery_snapshot_invalid")
    # Freeze every recoverable input while validating and restoring. The saved
    # affected IDs remain in scope even after reset removed their contract keys.
    await cur.execute("lock table cloud_contract_ledger,cloud_contract_ledger_lines,cloud_contract_row_overrides,cloud_custom_cell_values,split_rows in share row exclusive mode")
    fixed_ids = sorted({row["row_id"] for snapshot in (before, after)
                        for row in snapshot["split_rows"]})
    if not {row["row_id"] for row in before["split_rows"]}.issubset(
            {row["row_id"] for row in after["split_rows"]}):
        raise ValueError("source_contract_recovery_incomplete_affected_set")
    current = await read_rebuild_snapshot(cur, org_id=user.org_id, fixed_split_row_ids=fixed_ids)
    if digest(current) != saved["after_hash"]:
        from .historical_contract_choices import matches_released_snapshot

        if not await matches_released_snapshot(cur, rebuild_id, current, after):
            raise ValueError("source_contract_recovery_inputs_changed_no_overwrite")
    for table, (order, predicate) in TABLES.items():
        keys = ["org_id", *order.split(",")]
        await cur.execute(
            "select column_name from information_schema.columns "
            "where table_schema=current_schema() and table_name=%s order by ordinal_position",
            (table,),
        )
        columns = [row["column_name"] for row in await cur.fetchall()]
        fields = [
            column
            for column in columns
            if column not in {*keys, "revision", "content_hash", "updated_at"}
        ]
        if not fields or "revision" not in columns:
            raise ValueError("source_contract_recovery_schema_changed")
        matching = sql.SQL(" and ").join(
            sql.SQL("current.{}=saved.{}").format(sql.Identifier(key), sql.Identifier(key))
            for key in keys
        )
        updated = "extract(epoch from now())" if table == "split_rows" else "now()::text"
        statement = sql.SQL("""with saved as (
          select * from jsonb_populate_recordset(null::{table},%s::jsonb)
        ) update {table} current set {values},revision=current.revision+1,updated_at={updated}
        from saved where {matching} returning current.*""").format(
            table=sql.Identifier(table),
            matching=matching,
            updated=sql.SQL(updated),
            values=sql.SQL(",").join(
                sql.SQL("{}=saved.{}").format(sql.Identifier(field), sql.Identifier(field))
                for field in fields
            ),
        )
        await cur.execute(statement, (json.dumps(before[table], ensure_ascii=False),))
        restored = [dict(row) for row in await cur.fetchall()]
        if len(restored) != len(before[table]):
            raise ValueError("source_contract_recovery_original_rows_missing")
        # Rows created by the replacement are recoverable tombstones. Never
        # delete the replacement or an audit record permanently.
        await cur.execute(
            sql.SQL("""with saved as (
          select * from jsonb_populate_recordset(null::{table},%s::jsonb)
        ) update {table} current set is_deleted=1,deleted_at=now(),
          revision=current.revision+1,updated_at={updated}
        where current.org_id=%s and ({predicate}) and coalesce(current.is_deleted,0)=0
          and not exists(select 1 from saved where {matching}) returning current.*""").format(
                table=sql.Identifier(table),
                updated=sql.SQL(updated),
                predicate=sql.SQL(predicate.replace("{alias}","current")),
                matching=matching,
            ),
            (json.dumps(before[table], ensure_ascii=False), user.org_id),
        )
        retired = [dict(row) for row in await cur.fetchall()]
        if table in {"cloud_contract_ledger", "cloud_contract_ledger_lines"}:
            await publish_cascade_line_revisions(
                cur,
                restored + retired,
                entity_type="contract_ledger"
                if table == "cloud_contract_ledger"
                else "contract_ledger_line",
            )
        else:
            await publish_recovery_input_revisions(cur, table, restored + retired)
    # Read back every original business field; revisions intentionally advance.
    actual = await read_rebuild_snapshot(cur, org_id=user.org_id, fixed_split_row_ids=fixed_ids)
    volatile = {"revision", "content_hash", "updated_at"}
    for table, (order, _) in TABLES.items():
        keys = order.split(",")

        def identity(row, keys=keys):
            return tuple(row[key] for key in keys)

        found = {identity(row): row for row in actual[table]}
        for old in before[table]:
            restored = found.get(identity(old), {})
            if {k: v for k, v in old.items() if k not in volatile} != {
                k: v for k, v in restored.items() if k not in volatile
            }:
                raise ValueError("source_contract_recovery_readback_failed")
    await cur.execute(
        "update business_source_contract_rebuilds set status='restored',completed_at=now() where rebuild_id=%s",
        (rebuild_id,),
    )
    return {"rebuild_id": rebuild_id, "status": "restored", "requires_reprojection": True}


def recovery_input_revision_rows(table, rows):
    """The same row-scoped keys for replacement/recovery as editable descriptors."""
    result = {}
    for row in rows:
        if table == "cloud_contract_row_overrides":
            keys = [f"contract_row_override:{row['row_id']}"]
        elif table == "split_rows":
            keys = [f"split_row:{row['row_id']}"]
        elif table == "cloud_custom_cell_values" and row["view_key"] == "contract_ledger":
            keys = [f"custom_cell_value:{row['view_key']}:{row['row_key']}:{row['column_key']}"]
            if row["column_key"] == "recognized_vendor_id":
                keys.append(f"contract_vendor_resolution_override:{row['row_key']}")
        else:
            raise ValueError("source_contract_recovery_revision_scope_invalid")
        for key in keys:
            result[key] = max(result.get(key, 0), row["revision"])
    return sorted(result.items())


async def publish_recovery_input_revisions(cur, table, rows):
    # Physical revisions alone do not fence a retained editor: mutations compare
    # business_revisions, including both routes to a ledger vendor override.
    revisions = recovery_input_revision_rows(table, rows)
    for offset in range(0, len(revisions), 256):
        batch = revisions[offset:offset + 256]
        await cur.execute("""insert into business_revisions(entity_key,revision)
            select * from unnest(%s::text[],%s::bigint[])
            on conflict(entity_key) do update
            set revision=greatest(business_revisions.revision+1,excluded.revision),updated_at=now()""",
            ([key for key, _ in batch], [revision for _, revision in batch]))


async def queue_source_contract_projection_jobs(
    cur,
    impact,
    *,
    audit_id,
    operation_id,
    diagnostics_id,
    source_detail,
    rows_imported,
    rows_skipped,
    batch_size=256,
    historical_reset_rebuild_id=None,
    source_schedule_import=None,
    incremental_scope=None,
    changed_contract_ids=None,
):
    """Use existing leased jobs, with exact bounded source transactions.

    The existing job dependency order makes final contract/supplier/project
    consumers wait for every FLOW batch in this operation. No scheduler,
    per-row client upload, global read-only flag or second compute engine.
    """
    from .file_imports import _queue_jobs

    if type(batch_size) is not int or not 1 <= batch_size <= 512:
        raise ValueError("source_contract_rebuild_batch_size_invalid")
    if incremental_scope is None:
        await cur.execute(
            """select source_key,record_key from source_transactions where org_id='local'
            and coalesce(is_deleted,0)=0 and source_key=any(%s::text[]) order by source_key,record_key""",
            (["payment_lark", "speed_lark", "ramp"],),
        )
        records = [dict(row) for row in await cur.fetchall()]
        projects = []
    else:
        if historical_reset_rebuild_id or not changed_contract_ids:
            raise ValueError("incremental_contract_change_scope_invalid")
        projects = list(incremental_scope.project_ids)
        records = [{"source_key": src, "record_key": key} for src, key in incremental_scope.source_records]
    common = dict(
        audit_id=audit_id,
        operation_id=operation_id,
        diagnostics_id=diagnostics_id,
        source_detail=source_detail,
        rows_imported=rows_imported,
        rows_skipped=rows_skipped,
    )
    if incremental_scope is not None:
        common["project_ids"] = projects
    queued = []
    for offset in range(0, len(records), batch_size):
        scoped = records[offset : offset + batch_size]
        request = {
            "scope_version": 2,
            # The authenticated global import repairs all three sources. New
            # raw-name owners do not exist in the old project closure, so take
            # the organization input fence while retaining exact record work.
            "scope_kind": "global",
            "global_reason": "explicit_repair",
            "source_records": scoped,
            "write_project_ids": [],
            "comparison_project_ids": [],
            "source_contract_rebuild": True,
            "candidate_change": True,
        }
        if incremental_scope is not None:
            del request["global_reason"]
            request.update(scope_kind="records", write_project_ids=projects, comparison_project_ids=projects,
                           source_contract_changed_ids=changed_contract_ids)
        if historical_reset_rebuild_id:
            request["historical_reset_rebuild_id"] = historical_reset_rebuild_id
        if source_schedule_import is not None:
            request["source_schedule_import"] = dict(source_schedule_import)
        queued.extend(
            await _queue_jobs(
                cur,
                impact.model_copy(
                    update={"compute_jobs": ["rebuild_split_rows", "rebuild_vendor_resolution"]}
                ),
                **common,
                request_scope=request,
            )
        )
    # Resolve the complete financial directory at execution, not import time:
    # FLOW can create raw-name groups absent from both the master and old leaves.
    # Contract attribution may advance FLOW and rebind vendors, so suppliers
    # must consume that final generation before project financial publication.
    request = {
        "scope_version": 2,
        "scope_kind": "global",
        "global_reason": "explicit_repair",
        "write_project_ids": [],
        "comparison_project_ids": [],
        "source_contract_rebuild": True,
    }
    if source_schedule_import is not None:
        request["source_schedule_import"] = dict(source_schedule_import)
    if incremental_scope is None:
        final_types = ["recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"]
    else:
        del request["global_reason"]
        request.update(scope_kind="records", write_project_ids=projects, comparison_project_ids=projects,
                       source_records=records, source_contract_changed_ids=changed_contract_ids)
        final_types = ["recalculate_contract_rollups"]
        if records:
            final_types.append("recalculate_supplier_rollups")
        if projects:
            from .project_grouping import cost_project_directory_sql, project_directory_sql

            # The financial writer retires a departed raw group's current pointer.
            # Hidden but still active projects keep their last publication.
            await cur.execute(f"""select p.project_id from {cost_project_directory_sql()} p
                where p.org_id='local' and p.project_id=any(%s)
                union select r.project_id from business_project_financial_current_read r
                where r.org_id='local' and r.project_id=any(%s) and left(r.project_id,4)='raw:'
                  and not exists(select 1 from {project_directory_sql()} p
                      where (p.org_id,p.project_id)=(r.org_id,r.project_id) and coalesce(p.is_deleted,0)=0)
                order by project_id""", (projects, projects))
            visible = [row["project_id"] for row in await cur.fetchall()]
        else:
            visible = []
    queued.extend(await _queue_jobs(cur, impact.model_copy(update={"compute_jobs": final_types}),
                                    **common, request_scope=request))
    if incremental_scope is not None and visible:
        queued.extend(await _queue_jobs(cur, impact.model_copy(update={"compute_jobs": ["recalculate_project_rollups"]}),
            **{**common, "project_ids": visible}, request_scope={**request, "write_project_ids": visible,
            "requires_supplier_rollup": bool(records)}))
    return queued

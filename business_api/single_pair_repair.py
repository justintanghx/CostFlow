"""Internal single code/display migration; no public endpoint or DB connection.

The caller supplies pinned old/new automatic trees from identical locked inputs,
owns the exact scope, audited receipt, job enqueue and transaction. This module
never commits. Any exception must roll back that surrounding transaction.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from .repository import MutationRejected

PROJECT = (
    "recognized_project_id",
    "recognized_project_state",
    "recognized_project_name",
)
ROOT_FIELDS = (
    "level",
    "split_amount",
    "split_basis",
    "warning_flags",
    "recognized_cost_code",
    "recognized_cost_code_state",
    "recognized_cost_code_desc",
    *PROJECT,
    "is_user_modified",
    "leaf_overrides_json",
    "raw_json",
)
CHANGED_FIELDS = (*ROOT_FIELDS, "parent_row_id", "is_deleted")
MANUAL = {"user", "manual_override"}


def reject(reason):
    raise MutationRejected(409, "source_code_pair_repair_conflict", reason)


def mapping(value):
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        reject("invalid retained provenance")
    if not isinstance(value, dict):
        reject("missing retained provenance")
    return value


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount != amount.quantize(Decimal(".01")):
            reject("nonfinite or subcent amount")
        return amount
    except (InvalidOperation, ValueError):
        reject("invalid retained amount")


def single_source_code_display_repair_plan(persisted, previous, replacement):
    """Promote the existing root; retain both former leaves as detached tombstones."""
    from .manual_source_amounts import AMOUNT_ORIGIN

    if len(persisted) != 3 or len(previous) != 3 or len(replacement) != 1:
        reject("single-pair topology is not proved")
    target = replacement[0]
    rid = target.record_id
    ids = {f"{rid}-L1", f"{rid}-L3-0", f"{rid}-L3-1"}
    old = {r.row_id: r for r in previous}
    current = {r.get("row_id"): r for r in persisted}
    if set(old) != ids or set(current) != ids or target.row_id != f"{rid}-L1":
        reject("single-pair identities changed")
    root = current[target.row_id]
    anchor, display = (current[f"{rid}-L3-{n}"] for n in (0, 1))
    if (
        target.level != 0
        or target.parent_row_id is not None
        or old[target.row_id].level != 1
        or old[target.row_id].parent_row_id is not None
        or any(
            old[r["row_id"]].level != 3 or r["parent_row_id"] != target.row_id
            for r in (anchor, display)
        )
    ):
        reject("single-pair parentage changed")
    parts = [p.strip() for p in target.cost_code.split("|")]
    if (
        len(parts) != 2
        or not all(parts)
        or anchor["cost_code"] != parts[0]
        or display["cost_code"] != parts[1]
        or parts[0] == parts[1]
        or target.recognized_cost_code != parts[0]
        or target.recognized_cost_code_state != "confirmed"
        or target.warning_flags
    ):
        reject("candidate does not prove one dictionary code/display entry")
    identity = (
        "record_id",
        "parent_row_id",
        "level",
        "sort_order",
        "project_name",
        "cost_code",
        "split_amount",
        "split_basis",
    )
    source_markers = set()
    for row in persisted:
        if (
            any(row.get(k) != getattr(old[row["row_id"]], k) for k in identity)
            or row.get("record_id") != rid
            or row.get("is_deleted")
            or type(row.get("revision")) is not int
            or row["revision"] < 0
            or row.get("has_manual_contract_override") is not False
            or row.get("recognized_cost_code_state") in MANUAL
            or any(
                row.get(k) not in (None, "")
                for k in (
                    "remark",
                    "note",
                    "attributed_contract",
                    "recognized_vendor_name",
                )
            )
        ):
            reject("manual input, assignment, revision or structure requires review")
        raw = mapping(row.get("raw_json"))
        if raw.get("materialized_from") != "flow_projection":
            reject("not an automatic materialization")
        marker = (raw.get("source_key"), raw.get("record_key"))
        if not all(marker) or row.get("record_key") not in (None, marker[1]):
            reject("source provenance missing")
        source_markers.add(marker)
        money(row["split_amount"])
    if len(source_markers) != 1:
        reject("source provenance differs across tree")
    if (
        root.get("is_user_modified")
        or root.get("recognized_project_state") in MANUAL
        or mapping(root.get("leaf_overrides_json", {})) != {}
    ):
        reject("root has protected inputs")
    for row in (anchor, display):
        if (
            mapping(row.get("leaf_overrides_json", {})) != {AMOUNT_ORIGIN: "auto"}
            or row.get("is_user_modified")
            and row.get("recognized_project_state") not in MANUAL
        ):
            reject("leaf amount ownership or edit origin is unproved")
    if any(anchor.get(k) != display.get(k) for k in PROJECT):
        reject("manual projects cannot be merged")
    total = money(target.split_amount)
    if (
        money(root["split_amount"]) != total
        or money(anchor["split_amount"]) + money(display["split_amount"]) != total
        or target.project_name != root["project_name"]
        or [p.strip() for p in root["cost_code"].split("|")] != parts
    ):
        reject("source amount or labels differ")
    changes = {
        k: getattr(target, k)
        for k in ROOT_FIELDS
        if k not in {*PROJECT, "is_user_modified", "leaf_overrides_json", "raw_json"}
    }
    manual_project = anchor.get("recognized_project_state") in MANUAL
    changes.update(
        {
            k: anchor.get(k, "") if manual_project else getattr(target, k)
            for k in PROJECT
        }
    )
    changes.update(
        is_user_modified=int(manual_project),
        leaf_overrides_json={AMOUNT_ORIGIN: "auto"},
    )
    changes["raw_json"] = {
        **mapping(root["raw_json"]),
        "single_pair_repair_v1": {
            "project_tokens": list(
                dict.fromkeys(
                    p.strip() for p in root["project_name"].split("|") if p.strip()
                )
            ),
            "code_tokens": parts,
            "amount_slots": 1,
        },
    }

    return {
        "kind": "single_pair_root_promotion",
        "updates": [
            {"row_id": target.row_id, "revision": root["revision"], "changes": changes}
        ],
        "retirements": [
            {
                "row_id": r["row_id"],
                "revision": r["revision"],
                "changes": {"is_deleted": 1, "parent_row_id": None},
            }
            for r in (anchor, display)
        ],
        "root_row_id": target.row_id,
        "root_revision": root["revision"],
        "root_split_basis": target.split_basis,
    }


def same(left, right):
    return json.dumps(left, sort_keys=True, default=str) == json.dumps(
        right, sort_keys=True, default=str
    )


async def validate(
    cur, guard, before, source_hash, dictionary_hash, project_dictionary_hash=None
):
    from .dependency_scopes import ScopeGuard, validate_projection_scope
    from .manual_source_amounts import enabled
    from .split_edit_inputs import _require_source_code_repair_inputs

    if not enabled():
        reject("explicit automatic amount mode must remain enabled")
    if not isinstance(guard, ScopeGuard) or guard.scope.global_write:
        reject("exact record scope required")
    await validate_projection_scope(cur, guard)
    raw = mapping(before[0].get("raw_json"))
    source = (raw.get("source_key"), raw.get("record_key"))
    if (
        not all(source)
        or source not in guard.scope.source_records
        or f"record:{source[0]}:{source[1]}" not in guard.scope.write_keys
        or any(r.get("org_id") != guard.scope.org_id for r in before)
    ):
        reject("record is outside mutation scope")
    projects = {str(r.get("recognized_project_id") or "") for r in before} - {""}
    if not projects <= set(guard.scope.write_project_ids or ()):
        reject("manual project is outside mutation scope")
    await _require_source_code_repair_inputs(
        cur,
        org_id=guard.scope.org_id,
        source=source,
        record_id=before[0]["record_id"],
        source_hash=source_hash,
        dictionary_hash=dictionary_hash,
    )
    import hashlib

    await cur.execute(
        "select project_id,project_number,project_name from cloud_project_master "
        "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id",
        (guard.scope.org_id,),
    )
    project_rows = [dict(row) for row in await cur.fetchall()]
    actual = hashlib.sha256(
        json.dumps(
            project_rows, sort_keys=True, default=str, separators=(",", ":")
        ).encode()
    ).hexdigest()
    if not project_dictionary_hash or actual != project_dictionary_hash:
        reject("project dictionary changed after preview")


async def update(cur, org_id, row_id, revision, changes):
    if not changes or not set(changes) <= set(CHANGED_FIELDS):
        reject("unapproved migration fields")
    columns = sorted(changes)
    values = [
        json.dumps(changes[k])
        if isinstance(changes[k], (dict, list, tuple))
        else changes[k]
        for k in columns
    ]
    # Column names come exclusively from the fixed internal allowlist above.
    await cur.execute(
        "update split_rows set "
        + ",".join(k + "=%s" for k in columns)
        + ",revision=revision+1,updated_at=extract(epoch from now())"
        " where org_id=%s and row_id=%s and revision=%s returning row_id,revision",
        (*values, org_id, row_id, revision),
    )
    if await cur.fetchone() is None:
        reject("single-pair row revision changed")


async def finish(cur, guard, record_id):
    from .dependency_scopes import validate_projection_scope
    from .split_edit_inputs import _read_source_code_repair_rows
    from .split_structure import advance_split_structure, publish_split_child_revisions

    after = await _read_source_code_repair_rows(
        cur, org_id=guard.scope.org_id, record_id=record_id
    )
    await publish_split_child_revisions(cur, after, root_id="")
    await advance_split_structure(cur, record_id, org_id=guard.scope.org_id)
    await validate_projection_scope(cur, guard)
    return after


async def apply_single_pair_repair(
    cur,
    *,
    guard,
    before,
    previous,
    replacement,
    source_hash,
    dictionary_hash,
    project_dictionary_hash=None,
):
    from .split_edit_inputs import _read_source_code_repair_rows

    plan = single_source_code_display_repair_plan(before, previous, replacement)
    await validate(
        cur, guard, before, source_hash, dictionary_hash, project_dictionary_hash
    )
    new_projects = {
        entry["changes"]["recognized_project_id"] for entry in plan["updates"]
    } - {""}
    if not new_projects <= set(guard.scope.write_project_ids or ()):
        reject("new effective project is outside mutation scope")
    current = await _read_source_code_repair_rows(
        cur, org_id=guard.scope.org_id, record_id=previous[0].record_id
    )
    if not same(current, before):
        reject("split inputs changed after preview")
    for entry in plan["updates"] + plan["retirements"]:
        await update(
            cur,
            guard.scope.org_id,
            entry["row_id"],
            entry["revision"],
            entry["changes"],
        )
    after = await finish(cur, guard, previous[0].record_id)
    return {"plan": plan, "before": before, "after": after}


async def restore_single_pair_repair(
    cur,
    *,
    guard,
    before,
    after,
    source_hash,
    dictionary_hash,
    project_dictionary_hash=None,
):
    from .split_edit_inputs import _read_source_code_repair_rows

    if len(before) != 3 or len(after) != 3:
        reject("invalid single-pair recovery frame")
    old = {r["row_id"]: r for r in before}
    new = {r["row_id"]: r for r in after}
    if set(old) != set(new) or len(old) != 3:
        reject("recovery identities differ")
    await validate(
        cur, guard, before, source_hash, dictionary_hash, project_dictionary_hash
    )
    projects = {
        str(row.get("recognized_project_id") or "") for row in before + after
    } - {""}
    if not projects <= set(guard.scope.write_project_ids or ()):
        reject("recovery projects exceed mutation scope")
    roots = [row for row in before if row.get("parent_row_id") is None]
    if len(roots) != 1 or roots[0].get("level") != 1:
        reject("recovery root shape changed")
    root_id = roots[0]["row_id"]
    for row_id, row in old.items():
        promoted = row_id == root_id
        expected_fields = set(
            ROOT_FIELDS if promoted else ("parent_row_id", "is_deleted")
        )
        current_frame = new[row_id]
        if (
            type(row.get("revision")) is not int
            or row["revision"] < 0
            or current_frame.get("revision") != row["revision"] + 1
            or row.get("is_deleted")
            or current_frame.get("parent_row_id") is not None
            or current_frame.get("is_deleted") != (0 if promoted else 1)
            or (
                current_frame.get("level") != 0
                if promoted
                else row.get("level") != 3 or row.get("parent_row_id") != root_id
            )
            or any(
                not same(row.get(k), current_frame.get(k))
                for k in set(row) | set(current_frame)
                if k not in expected_fields | {"revision", "updated_at"}
            )
        ):
            reject("recovery frame is not this root-promotion transition")
    current = await _read_source_code_repair_rows(
        cur, org_id=guard.scope.org_id, record_id=before[0]["record_id"]
    )
    if not same(current, after):
        reject("later edits prevent exact recovery")
    for row_id, row in old.items():
        columns = (
            ROOT_FIELDS
            if row["parent_row_id"] is None
            else ("parent_row_id", "is_deleted")
        )
        await update(
            cur,
            guard.scope.org_id,
            row_id,
            new[row_id]["revision"],
            {k: row.get(k) for k in columns},
        )
    return await finish(cur, guard, before[0]["record_id"])

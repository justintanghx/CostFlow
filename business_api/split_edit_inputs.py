"""Editable split inputs and their automatic mode, separate from raw source fields."""

from __future__ import annotations

import json
import re

from .leaf_cell_overrides import LEAF_EDIT_FIELDS
from .repository import MutationRejected
from .single_pair_repair import single_source_code_display_repair_plan

SPLIT_INPUT_FIELDS = (
    "recognized_project_id", "recognized_project_state", "recognized_project_name",
    "recognized_cost_code", "recognized_cost_code_state", "recognized_cost_code_desc",
    "split_amount", "is_user_modified", "is_deleted",
)
SPLIT_EDIT_FIELDS = {"recognized_project_name", "recognized_cost_code", "split_amount"} | LEAF_EDIT_FIELDS


def source_code_display_repair_plan(persisted, previous, replacement):
    """Plan only a proved display-token defect; the caller owns locks and audit.

    Both automatic trees must come from the same locked source and dictionary,
    using the pinned previous and repaired engines. This is not permission to
    resplit a manual tree or to infer that a legacy amount was automatic.
    The caller must supply a current boolean contract-assignment probe for
    every leaf and fence those assignments in the same transaction.
    """
    if len(replacement) == 1:
        return single_source_code_display_repair_plan(persisted, previous, replacement)
    from decimal import Decimal

    from .manual_source_amounts import AMOUNT_ORIGIN, _overrides

    def reject():
        raise MutationRejected(409, "source_code_pair_repair_conflict",
                               "source split or protected manual inputs require review")

    old = {row.row_id: row for row in previous}
    new = {row.row_id: row for row in replacement}
    current = {str(row.get("row_id") or ""): row for row in persisted}
    old_leaves = [row for row in previous if row.level == 3]
    new_leaves = [row for row in replacement if row.level == 3]
    roots = [row for row in replacement if row.parent_row_id is None]
    if (len(current) != len(persisted) or len(old) != len(previous)
            or len(new) != len(replacement) or set(current) != set(old)
            or len(new_leaves) < 2 or len(old_leaves) != 2 * len(new_leaves)
            or len(roots) != 1 or len(previous) != len(old_leaves) + 1
            or len(replacement) != len(new_leaves) + 1):
        reject()
    identity = ("record_id", "parent_row_id", "level", "sort_order", "project_name",
                "cost_code", "split_amount", "split_basis")
    for row_id, row in current.items():
        raw = row.get("raw_json") or {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                reject()
        if (not isinstance(raw, dict) or raw.get("materialized_from") != "flow_projection"
                or row.get("is_deleted") or any(row.get(key) != getattr(old[row_id], key)
                                        for key in identity)):
            reject()
    root = current.get(roots[0].row_id, {})
    if (root.get("is_user_modified") or type(root.get("revision")) is not int
            or root["revision"] < 0
            or any(row.record_id != roots[0].record_id for row in replacement)):
        reject()
    old_total = sum((Decimal(str(row.split_amount)) for row in old_leaves), Decimal(0))
    new_total = sum((Decimal(str(row.split_amount)) for row in new_leaves), Decimal(0))
    if old_total.quantize(Decimal("0.01")) != new_total.quantize(Decimal("0.01")):
        reject()
    updates, retirements = [], []
    project_fields = ("recognized_project_id", "recognized_project_state", "recognized_project_name")
    for row in new_leaves:
        prefix, _, suffix = row.row_id.rpartition("-L3-")
        if not suffix.isdecimal() or int(suffix) % 2:
            reject()
        other_id = f"{prefix}-L3-{int(suffix) + 1}"
        anchor, other = current.get(row.row_id), current.get(other_id)
        parts = row.cost_code.split("|")
        if (anchor is None or other is None or len(parts) != 2
                or anchor.get("cost_code") != parts[0].strip()
                or other.get("cost_code") != parts[1].strip()
                or any(anchor.get(key) != other.get(key) for key in project_fields)):
            reject()
        for item in (anchor, other):
            try:
                overrides = _overrides(item)
            except (TypeError, ValueError):
                reject()
            if (overrides != {AMOUNT_ORIGIN: "auto"}
                    or item.get("has_manual_contract_override") is not False
                    or item.get("recognized_cost_code_state") in {"user", "manual_override"}
                    or type(item.get("revision")) is not int or item["revision"] < 0):
                reject()
        changes = {key: getattr(row, key) for key in (
            "split_amount", "split_basis", "warning_flags", "recognized_cost_code",
            "recognized_cost_code_state", "recognized_cost_code_desc")}
        updates.append({"row_id": row.row_id, "revision": anchor["revision"], "changes": changes})
        retirements.append({"row_id": other_id, "revision": other["revision"]})
    if {item["row_id"] for item in updates + retirements} != {row.row_id for row in old_leaves}:
        reject()
    return {"updates": updates, "retirements": retirements,
            "root_row_id": roots[0].row_id, "root_revision": root["revision"],
            "root_split_basis": roots[0].split_basis}


async def apply_source_code_display_repair(cur, *, guard, before, previous, replacement,
                                         source_hash, dictionary_hash, project_dictionary_hash=None):
    """Apply a pinned maintenance preview inside its authorized transaction.

    The producer must verify source/dictionary hashes, record its immutable
    before/after audit and queue the normal dependent jobs in this same cursor.
    No HTTP or ordinary job entry accepts a caller-provided repair plan.
    """
    if len(replacement) == 1:
        from .single_pair_repair import apply_single_pair_repair
        return await apply_single_pair_repair(cur, guard=guard, before=before,
            previous=previous, replacement=replacement, source_hash=source_hash,
            dictionary_hash=dictionary_hash, project_dictionary_hash=project_dictionary_hash)

    from .dependency_scopes import ScopeGuard, validate_projection_scope
    from .split_structure import advance_split_structure, publish_split_child_revisions

    if not isinstance(guard, ScopeGuard) or guard.scope.global_write:
        raise MutationRejected(409, "source_code_pair_repair_scope", "exact record scope is required")
    await validate_projection_scope(cur, guard)
    plan = source_code_display_repair_plan(before, previous, replacement)
    record_id = previous[0].record_id
    marker = before[0].get("raw_json") or {}
    marker = json.loads(marker) if isinstance(marker, str) else marker
    source = (str(marker.get("source_key") or ""), str(marker.get("record_key") or ""))
    projects = {str(row.get("recognized_project_id") or "") for row in before if row.get("level") == 3}
    if (not all(source) or source not in guard.scope.source_records
            or f"record:{source[0]}:{source[1]}" not in guard.scope.write_keys
            or not (projects - {""}) <= set(guard.scope.write_project_ids or ())):
        raise MutationRejected(409, "source_code_pair_repair_scope", "repair writes exceed the exact scope")
    await _require_source_code_repair_inputs(cur, org_id=guard.scope.org_id, source=source,
        record_id=record_id, source_hash=source_hash, dictionary_hash=dictionary_hash)
    current = await _read_source_code_repair_rows(cur, org_id=guard.scope.org_id, record_id=record_id)
    if json.dumps(current, sort_keys=True, default=str) != json.dumps(before, sort_keys=True, default=str):
        raise MutationRejected(409, "source_code_pair_repair_conflict", "split inputs changed after preview")
    for item in plan["updates"]:
        values = item["changes"]
        await cur.execute("""update split_rows set split_amount=%s,split_basis=%s,warning_flags=%s,
            recognized_cost_code=%s,recognized_cost_code_state=%s,recognized_cost_code_desc=%s,
            revision=revision+1,updated_at=extract(epoch from now())
            where org_id=%s and row_id=%s and revision=%s and coalesce(is_deleted,0)=0
            returning row_id,revision""",
            (values["split_amount"], values["split_basis"], json.dumps(values["warning_flags"]),
             values["recognized_cost_code"], values["recognized_cost_code_state"],
             values["recognized_cost_code_desc"], guard.scope.org_id, item["row_id"], item["revision"]))
        if await cur.fetchone() is None:
            raise MutationRejected(409, "source_code_pair_repair_conflict", "split revision changed")
    for item in plan["retirements"]:
        # Retain every old identity and field for audit and guarded recovery.
        await cur.execute("""update split_rows set is_deleted=1,revision=revision+1,
            updated_at=extract(epoch from now()) where org_id=%s and row_id=%s and revision=%s
            and coalesce(is_deleted,0)=0 returning row_id,revision""",
            (guard.scope.org_id, item["row_id"], item["revision"]))
        if await cur.fetchone() is None:
            raise MutationRejected(409, "source_code_pair_repair_conflict", "split revision changed")
    await cur.execute("""update split_rows set split_basis=%s,revision=revision+1,
        updated_at=extract(epoch from now()) where org_id=%s and row_id=%s and revision=%s
        returning row_id,revision""", (plan["root_split_basis"], guard.scope.org_id,
                                      plan["root_row_id"], plan["root_revision"]))
    if await cur.fetchone() is None:
        raise MutationRejected(409, "source_code_pair_repair_conflict", "split parent changed")
    after = await _read_source_code_repair_rows(cur, org_id=guard.scope.org_id, record_id=record_id)
    await publish_split_child_revisions(cur, after, root_id="")
    await advance_split_structure(cur, record_id, org_id=guard.scope.org_id)
    await validate_projection_scope(cur, guard)
    return {"plan": plan, "before": before, "after": after}


async def _read_source_code_repair_rows(cur, *, org_id, record_id):
    await cur.execute("""select selected.*,exists(select 1 from cloud_contract_row_overrides assignment
        where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
          and coalesce(assignment.is_deleted,0)=0) as has_manual_contract_override
        from split_rows selected where selected.org_id=%s and selected.record_id=%s
        order by selected.sort_order,selected.row_id for update of selected""", (org_id, record_id))
    return [dict(row) for row in await cur.fetchall()]


async def _require_source_code_repair_inputs(cur, *, org_id, source, record_id,
                                           source_hash, dictionary_hash):
    import hashlib

    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                        separators=(",", ":")).encode()).hexdigest()

    await cur.execute("select * from source_transactions where org_id=%s and source_key=%s "
                      "and record_key=%s and coalesce(is_deleted,0)=0 for share", (org_id, *source))
    row = await cur.fetchone()
    if row is None or digest(dict(row)) != source_hash:
        raise MutationRejected(409, "source_code_pair_repair_conflict", "source changed after preview")
    await cur.execute("select code,description,desc_zh,scope_en,scope_zh,level,sort_index "
                      "from cloud_cost_code_dict where org_id=%s and coalesce(is_deleted,0)=0 order by code",
                      (org_id,))
    if digest([dict(row) for row in await cur.fetchall()]) != dictionary_hash:
        raise MutationRejected(409, "source_code_pair_repair_conflict", "dictionary changed after preview")
    await cur.execute("select 1 from cell_state where org_id=%s and record_id=%s "
                      "and coalesce(is_deleted,0)=0 limit 1", (org_id, record_id))
    if await cur.fetchone() is not None:
        raise MutationRejected(409, "source_code_pair_repair_conflict", "source cell overrides require review")


async def restore_source_code_display_repair(cur, *, guard, before, after,
                                           source_hash, dictionary_hash, project_dictionary_hash=None):
    """Restore only this repair's inputs; later edits reject the whole restore.

    The operator must also restore the pinned previous parser and run the same
    scoped dependent jobs. A program-only rollback cannot restore these inputs.
    """
    if (len(before) == len(after) == 3 and
            any(row.get("level") == 0 and not row.get("is_deleted") for row in after)):
        from .single_pair_repair import restore_single_pair_repair
        return await restore_single_pair_repair(cur, guard=guard, before=before,
            after=after, source_hash=source_hash, dictionary_hash=dictionary_hash, project_dictionary_hash=project_dictionary_hash)

    from .dependency_scopes import ScopeGuard, validate_projection_scope
    from .split_structure import advance_split_structure, publish_split_child_revisions

    if (not isinstance(guard, ScopeGuard) or guard.scope.global_write or not before or not after
            or {row["row_id"] for row in before} != {row["row_id"] for row in after}
            or len(before) != len(after)):
        raise MutationRejected(409, "source_code_pair_repair_conflict", "repair recovery identity changed")
    await validate_projection_scope(cur, guard)
    record_id = before[0]["record_id"]
    marker = before[0].get("raw_json") or {}
    marker = json.loads(marker) if isinstance(marker, str) else marker
    source = (str(marker.get("source_key") or ""), str(marker.get("record_key") or ""))
    projects = {str(row.get("recognized_project_id") or "") for row in before if row.get("level") == 3}
    if (not all(source) or source not in guard.scope.source_records
            or f"record:{source[0]}:{source[1]}" not in guard.scope.write_keys
            or not (projects - {""}) <= set(guard.scope.write_project_ids or ())):
        raise MutationRejected(409, "source_code_pair_repair_scope", "recovery writes exceed the exact scope")
    await _require_source_code_repair_inputs(cur, org_id=guard.scope.org_id, source=source,
        record_id=record_id, source_hash=source_hash, dictionary_hash=dictionary_hash)
    current = await _read_source_code_repair_rows(cur, org_id=guard.scope.org_id, record_id=record_id)
    if json.dumps(current, sort_keys=True, default=str) != json.dumps(after, sort_keys=True, default=str):
        raise MutationRejected(409, "source_code_pair_repair_conflict", "later edits prevent exact recovery")
    for row in before:
        await cur.execute("""update split_rows set split_amount=%s,split_basis=%s,warning_flags=%s,
            recognized_cost_code=%s,recognized_cost_code_state=%s,recognized_cost_code_desc=%s,
            is_deleted=%s,deleted_at=%s,revision=revision+1,updated_at=extract(epoch from now())
            where org_id=%s and row_id=%s""",
            (row["split_amount"], row["split_basis"], row["warning_flags"], row["recognized_cost_code"],
             row["recognized_cost_code_state"], row["recognized_cost_code_desc"], row["is_deleted"],
             row.get("deleted_at"), guard.scope.org_id, row["row_id"]))
    restored = await _read_source_code_repair_rows(cur, org_id=guard.scope.org_id, record_id=record_id)
    await publish_split_child_revisions(cur, restored, root_id="")
    await advance_split_structure(cur, record_id, org_id=guard.scope.org_id)
    await validate_projection_scope(cur, guard)
    return restored


async def commit_source_code_display_repair(cur, *, scope, before, previous, replacement,
                                          source_hash, dictionary_hash, project_dictionary_hash=None,
                                          projection_before=None):
    """Internal maintenance writer: original idempotency, audit and job tables.

    The controlled operator supplies a reviewed source preview and exact scope.
    This function is deliberately not registered as a user or worker endpoint.
    """
    import hashlib
    import uuid
    from pathlib import Path

    from psycopg.types.json import Jsonb

    from costflow import split_engine

    from .dependency_scopes import acquire_scope
    from .file_imports import _queue_jobs
    from .impact import ImpactGraph
    from .postgres_repository import _authoritative_json_dump

    def normalized(value):
        return json.loads(_authoritative_json_dump(value))
    manifest = normalized({"org_id": scope.org_id, "before": before,
        "source_hash": source_hash, "dictionary_hash": dictionary_hash,
        "engine_hash": hashlib.sha256(Path(split_engine.__file__).read_bytes()).hexdigest(),
        "writer_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
    if len(replacement) == 1:
        from dataclasses import asdict

        from . import single_pair_repair
        from .manual_source_amounts import enabled
        manifest.update(single_pair_helper_hash=hashlib.sha256(
            Path(single_pair_repair.__file__).read_bytes()).hexdigest(),
            previous_automatic=normalized([asdict(row) for row in previous]),
            replacement_automatic=normalized([asdict(row) for row in replacement]),
            manual_source_amounts_enabled=enabled(), project_dictionary_hash=project_dictionary_hash)
    if projection_before is not None:
        if len(replacement) != 1 or not isinstance(projection_before, list) or not projection_before:
            raise MutationRejected(409, "source_code_pair_repair_conflict", "invalid reviewed projection frame")
        manifest["projection_before"] = normalized(projection_before)
    key = "source-code-display-repair:" + hashlib.sha256(
        _authoritative_json_dump(manifest).encode()).hexdigest()
    # Same lock and receipt tables as ordinary mutation commits. Replayed
    # responses return before acquiring a write scope or advancing versions.
    await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
    await cur.execute("select user_id,payload,authoritative_result from business_mutations "
                      "where idempotency_key=%s", (key,))
    existing = await cur.fetchone()
    if existing is not None:
        if (existing["user_id"] != "system:controlled-maintenance"
                or existing["payload"] != manifest):
            raise MutationRejected(409, "source_code_pair_repair_conflict", "repair receipt binding changed")
        return existing["authoritative_result"]
    guard = await acquire_scope(cur, scope)
    if projection_before is not None:
        marker = before[0].get("raw_json") or {}
        marker = json.loads(marker) if isinstance(marker, str) else marker
        await cur.execute("select * from business_flow_projection_leaf_rows where org_id=%s "
            "and source_key=%s and record_key=%s order by sort_order,row_id",
            (scope.org_id, marker["source_key"], marker["record_key"]))
        if normalized([dict(row) for row in await cur.fetchall()]) != manifest["projection_before"]:
            raise MutationRejected(409, "source_code_pair_repair_conflict", "reviewed projection changed before repair")
    result = await apply_source_code_display_repair(cur, guard=guard, before=before,
        previous=previous, replacement=replacement, source_hash=source_hash,
        dictionary_hash=dictionary_hash, project_dictionary_hash=project_dictionary_hash)
    audit_id, operation_id, diagnostics_id = (uuid.uuid4().hex for _ in range(3))
    impact = ImpactGraph().resolve("update", "split_row")
    await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
        entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,payload,impact)
        values(%s,%s,%s,'system:controlled-maintenance',%s,%s,'repair_source_code_display',
               'split_row',%s,%s,%s,%s,%s)""",
        (audit_id, operation_id, diagnostics_id, key, key, result["plan"]["root_row_id"],
         result["plan"]["root_revision"], result["plan"]["root_revision"] + 1,
         Jsonb(manifest), Jsonb(impact.model_dump())))
    projects = list(scope.write_project_ids or ())
    marker = before[0].get("raw_json") or {}
    marker = json.loads(marker) if isinstance(marker, str) else marker
    jobs = await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=operation_id,
        diagnostics_id=diagnostics_id, source_detail="controlled source code/display repair",
        rows_imported=0, rows_skipped=0, project_ids=projects, request_scope={
            "scope_version": 2, "scope_kind": "records", "global_reason": None,
            "source_records": [{"source_key": marker["source_key"], "record_key": marker["record_key"]}],
            "write_project_ids": projects, "comparison_project_ids": list(scope.comparison_project_ids or ()),
            "candidate_change": True, "financial_change": True, "requires_supplier_rollup": True,
        })
    result = normalized({**result, "audit_id": audit_id, "operation_id": operation_id,
        "diagnostics_id": diagnostics_id, "idempotency_key": key,
        "queued_jobs": [job.model_dump(mode="json") for job in jobs]})
    if projection_before is not None:
        result["projection_before"] = manifest["projection_before"]
    await cur.execute("update business_mutations set authoritative_result=%s where audit_id=%s",
                      (Jsonb(result), audit_id))
    return result


async def commit_source_code_display_restore(cur, *, scope, original_receipt):
    """Audited inverse of one committed single-pair repair, in caller transaction.

    This internal maintenance entry has no HTTP/job endpoint. It restores only
    the exact unchanged post-image and queues the normal dependent publishers.
    A returned receipt is admission, not evidence those publications completed.
    """
    import hashlib
    import uuid
    from pathlib import Path

    from psycopg.types.json import Jsonb

    from costflow import split_engine

    from . import single_pair_repair
    from .dependency_scopes import acquire_scope
    from .file_imports import _queue_jobs
    from .impact import ImpactGraph
    from .postgres_repository import _authoritative_json_dump
    from .single_pair_restore_runtime import PREVIOUS_ENGINE_SHA256

    def normalized(value):
        return json.loads(_authoritative_json_dump(value))

    def reject(reason):
        raise MutationRejected(409, "source_code_pair_restore_conflict", reason)

    original_receipt = normalized(original_receipt)
    if original_receipt.get("plan", {}).get("kind") != "single_pair_root_promotion":
        reject("only a proved single-pair receipt can use this inverse")
    await cur.execute("select operation,user_id,payload,authoritative_result from business_mutations "
                      "where audit_id=%s and idempotency_key=%s",
                      (original_receipt.get("audit_id"), original_receipt.get("idempotency_key")))
    original_audit = await cur.fetchone()
    if (original_audit is None or original_audit["operation"] != "repair_source_code_display"
            or original_audit["user_id"] != "system:controlled-maintenance"
            or original_audit["authoritative_result"] != original_receipt
            or original_audit["payload"].get("org_id") != scope.org_id):
        reject("original repair audit binding differs")
    original_jobs = original_receipt.get("queued_jobs") or []
    if (len(original_jobs) != 4 or {job.get("job_type") for job in original_jobs} != {
            "rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"}):
        reject("original dependent job receipt is incomplete")
    approved = original_jobs[0].get("request_scope") or {}
    for job in original_jobs:
        request = job.get("request_scope") or {}
        if (request.get("scope_version") != 2 or request.get("scope_kind") != "records"
                or any(request.get(field) != approved.get(field) for field in
                       ("source_records", "write_project_ids", "comparison_project_ids"))
                or job.get("project_ids") != approved.get("write_project_ids")):
            reject("original dependent job scopes disagree")
    if (scope.global_write or set(scope.write_project_ids or ()) != set(approved.get("write_project_ids") or ())
            or set(scope.comparison_project_ids or ()) != set(approved.get("comparison_project_ids") or ())):
        reject("inverse write scope differs from original repair")
    pins = original_audit["payload"]
    projection_before = pins.get("projection_before")
    if (not isinstance(projection_before, list) or len(projection_before) != 3
            or projection_before != original_receipt.get("projection_before")
            or {row.get("row_id") for row in projection_before} != {row["row_id"] for row in original_receipt["before"]}
            or len([row for row in projection_before if row.get("is_leaf")]) != 2):
        reject("original audited projection frame is unavailable or incomplete")
    manifest = normalized({"org_id": scope.org_id, "restores_audit_id": original_receipt["audit_id"],
        "restores_operation_id": original_receipt["operation_id"],
        "original_result_hash": hashlib.sha256(_authoritative_json_dump(original_receipt).encode()).hexdigest(),
        "previous_engine_sha256": PREVIOUS_ENGINE_SHA256,
        "projection_before_hash": hashlib.sha256(_authoritative_json_dump(projection_before).encode()).hexdigest(),
        "source_hash": pins["source_hash"], "dictionary_hash": pins["dictionary_hash"],
        "project_dictionary_hash": pins["project_dictionary_hash"],
        "engine_hash": hashlib.sha256(Path(split_engine.__file__).read_bytes()).hexdigest(),
        "writer_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "single_pair_helper_hash": hashlib.sha256(Path(single_pair_repair.__file__).read_bytes()).hexdigest(),
        "write_project_ids": list(scope.write_project_ids or ()),
        "comparison_project_ids": list(scope.comparison_project_ids or ())})
    key = "source-code-display-restore:" + hashlib.sha256(_authoritative_json_dump(manifest).encode()).hexdigest()
    await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
    await cur.execute("select user_id,payload,authoritative_result from business_mutations where idempotency_key=%s", (key,))
    existing = await cur.fetchone()
    if existing is not None:
        if existing["user_id"] != "system:controlled-maintenance" or existing["payload"] != manifest:
            reject("inverse receipt binding changed")
        return existing["authoritative_result"]
    guard = await acquire_scope(cur, scope)
    restored = await restore_source_code_display_repair(cur, guard=guard,
        before=original_receipt["before"], after=original_receipt["after"],
        source_hash=pins["source_hash"], dictionary_hash=pins["dictionary_hash"],
        project_dictionary_hash=pins["project_dictionary_hash"])
    root_id = original_receipt["plan"]["root_row_id"]
    previous_root = next(row for row in original_receipt["after"] if row["row_id"] == root_id)
    restored_root = next(row for row in restored if row["row_id"] == root_id)
    audit_id, operation_id, diagnostics_id = (uuid.uuid4().hex for _ in range(3))
    impact = ImpactGraph().resolve("update", "split_row")
    await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
        entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,payload,impact)
        values(%s,%s,%s,'system:controlled-maintenance',%s,%s,'restore_source_code_display',
               'split_row',%s,%s,%s,%s,%s)""",
        (audit_id, operation_id, diagnostics_id, key, key, root_id, previous_root["revision"],
         restored_root["revision"], Jsonb(manifest), Jsonb(impact.model_dump())))
    marker = original_receipt["before"][0].get("raw_json") or {}
    marker = json.loads(marker) if isinstance(marker, str) else marker
    projects = list(scope.write_project_ids or ())
    jobs = await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=operation_id,
        diagnostics_id=diagnostics_id, source_detail="controlled source code/display restore",
        rows_imported=0, rows_skipped=0, project_ids=projects, request_scope={
            "scope_version": 2, "scope_kind": "records", "global_reason": None,
            "source_records": [{"source_key": marker["source_key"], "record_key": marker["record_key"]}],
            "write_project_ids": projects, "comparison_project_ids": list(scope.comparison_project_ids or ()),
            "candidate_change": True, "financial_change": True, "requires_supplier_rollup": True,
            "single_pair_restore": {"original_audit_id": original_receipt["audit_id"],
                "original_result_hash": manifest["original_result_hash"],
                "previous_engine_sha256": PREVIOUS_ENGINE_SHA256},
        })
    result = normalized({"restores_audit_id": original_receipt["audit_id"],
        "restores_operation_id": original_receipt["operation_id"],
        "before": original_receipt["after"], "after": restored,
        "projection_before": projection_before,
        "audit_id": audit_id, "operation_id": operation_id, "diagnostics_id": diagnostics_id,
        "idempotency_key": key, "queued_jobs": [job.model_dump(mode="json") for job in jobs]})
    await cur.execute("update business_mutations set authoritative_result=%s where audit_id=%s", (Jsonb(result), audit_id))
    return result


def projection_materialization(row):
    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return False
    return isinstance(raw, dict) and raw.get("materialized_from") == "flow_projection"


def automatic_materialization(row):
    return not row.get("is_user_modified") and not row.get("is_deleted") and projection_materialization(row)


def retired_automatic_alias(row):
    from .source_identity import record_id_for_key

    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return False
    marker = raw.get("superseded_by_projection") if isinstance(raw, dict) else None
    row_id = str(row.get("row_id") or "")
    prefix, separator, suffix = row_id.partition("-")
    record_key = str(row.get("record_key") or "")
    overrides = row.get("leaf_overrides_json") or {}
    if isinstance(overrides, str):
        try:
            overrides = json.loads(overrides)
        except (TypeError, ValueError):
            return False
    return bool(row.get("is_deleted") and not row.get("is_user_modified")
        and overrides == {} and not row.get("has_manual_contract_override")
        and all(str(row.get(field) or "") not in {"user", "manual_override"}
                for field in ("recognized_project_state", "recognized_cost_code_state"))
        and isinstance(marker, dict) and marker.get("materialized_from") == "flow_projection"
        and marker.get("source_key") and marker.get("record_key") == record_key
        and record_key and record_id_for_key(record_key) == row.get("record_id")
        and isinstance(marker.get("output_revision"), int) and marker["output_revision"] > 0
        and separator and prefix.isdigit() and int(prefix) != row.get("record_id")
        and re.fullmatch(r"L[123](?:-\d+)*", suffix)
        and marker.get("row_id") == f"{row['record_id']}-{suffix}")


def superseded_legacy_automatic_rows(rows, sources):
    """Identify migrated automatic trees already replaced by a bound materialization.

    Identity migration retains historic row ids for audit. A first edit of the
    new automatic tree must not reactivate those dormant inputs. Require a full
    automatic component and an exact numeric-id/suffix/parentage counterpart;
    amount or display-label similarity never establishes replacement identity.
    Durable user topology, tombstones and row overrides remain untouched.
    """
    from .source_identity import record_id_for_key

    identities = {(record_id_for_key(str(source.get("record_key") or "")),
                   str(source.get("record_key") or "")): str(source.get("source_key") or "")
                  for source in sources}
    by_id = {str(row.get("row_id") or ""): row for row in rows}
    children = {}
    for row in rows:
        children.setdefault(str(row.get("parent_row_id") or ""), []).append(row)

    def mapping(value):
        try:
            return json.loads(value) if isinstance(value, str) else value or {}
        except (TypeError, ValueError):
            return None

    def replacement(row, prefix, record_id, record_key, source_key):
        row_id = str(row.get("row_id") or "")
        if (not row_id.startswith(prefix + "-")
                or not re.fullmatch(r"L[123](?:-\d+)*", row_id[len(prefix) + 1:])
                or row.get("is_user_modified") or row.get("is_deleted")
                or mapping(row.get("raw_json")) != {}
                or mapping(row.get("leaf_overrides_json")) != {}
                or row.get("has_manual_contract_override")
                or str(row.get("recognized_project_state") or "") in {"user", "manual_override"}
                or str(row.get("recognized_cost_code_state") or "") in {"user", "manual_override"}
                or int(row.get("record_id") or 0) != record_id
                or str(row.get("record_key") or "") != record_key):
            return None
        target_id = str(record_id) + row_id[len(prefix):]
        target = by_id.get(target_id)
        if target is None:
            return None
        provenance = mapping(target.get("raw_json"))
        if (not isinstance(provenance, dict) or provenance.get("materialized_from") != "flow_projection"
                or provenance.get("source_key") != source_key or provenance.get("record_key") != record_key
                or not isinstance(provenance.get("output_revision"), int) or provenance["output_revision"] <= 0
                or int(target.get("record_id") or 0) != record_id
                or str(target.get("record_key") or "") != record_key
                or any(row.get(field) != target.get(field) for field in
                       ("level", "sort_order", "project_name", "cost_code"))):
            return None
        parent = str(row.get("parent_row_id") or "")
        mapped_parent = str(record_id) + parent[len(prefix):] if parent.startswith(prefix + "-") else parent
        return target_id if mapped_parent == str(target.get("parent_row_id") or "") else None

    superseded = set()
    for root in children.get("", ()):
        record_id, record_key = int(root.get("record_id") or 0), str(root.get("record_key") or "")
        source_key = identities.get((record_id, record_key))
        prefix, separator, _suffix = str(root.get("row_id") or "").partition("-")
        if not source_key or not separator or not prefix.isdigit() or int(prefix) == record_id:
            continue
        component, pending = [], [root]
        seen = set()
        while pending:
            row = pending.pop()
            row_id = str(row.get("row_id") or "")
            if row_id in seen:
                break
            seen.add(row_id)
            component.append(row)
            pending.extend(children.get(row_id, ()))
        else:
            if all(replacement(row, prefix, record_id, record_key, source_key) is not None for row in component):
                superseded.update(str(row["row_id"]) for row in component)
    return superseded


async def retire_superseded_automatic_inputs(cur, *, org_id, record_id, record_key):
    """Retain proven obsolete automatic ids as audit-only rows in the edit transaction.

    Freeze the replacement while both topologies still match, so later user
    deletion, insertion or reordering cannot reactivate the historic alias.
    This is separate from a user tombstone and never changes raw source fields.
    """
    await cur.execute("""select source_key,record_key from source_transactions
        where org_id=%s and record_key=%s and coalesce(is_deleted,0)=0""", (org_id, record_key))
    sources = [dict(row) for row in await cur.fetchall()]
    if len(sources) != 1:
        return set()
    await cur.execute("""select selected.*,
        exists(select 1 from cloud_contract_row_overrides assignment
               where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
                 and coalesce(assignment.is_deleted,0)=0) as has_manual_contract_override
        from split_rows selected where selected.org_id=%s
          and (selected.record_id=%s or selected.record_key=%s)
        order by selected.row_id for update of selected""", (org_id, record_id, record_key))
    rows = [dict(row) for row in await cur.fetchall()]
    superseded = superseded_legacy_automatic_rows(rows, sources)
    by_id = {row["row_id"]: row for row in rows}
    for row_id in sorted(superseded):
        target_id = str(record_id) + row_id[row_id.index("-"):]
        provenance = by_id[target_id]["raw_json"]
        provenance = json.loads(provenance) if isinstance(provenance, str) else provenance
        marker = {"superseded_by_projection": {**provenance, "row_id": target_id}}
        await cur.execute("""update split_rows set is_deleted=1,deleted_at=now(),
            updated_at=extract(epoch from now()),revision=revision+1,raw_json=%s
            where org_id=%s and row_id=%s""", (json.dumps(marker), org_id, row_id))
    return superseded


async def require_current_automatic_source(cur, rows, *, org_id):
    """Check automatic input while the mutation holds its source/record guards."""
    identities = {(row.get("source_key"), row.get("record_key")) for row in rows}
    if len(identities) != 1 or any(row.get("org_id") != org_id for row in rows):
        raise MutationRejected(409, "split_automatic_input_unavailable",
                               "the automatic split changed; refresh and retry")
    source_key, record_key = next(iter(identities))
    await cur.execute(
        """select source_batch_id from source_transactions
        where org_id=%s and source_key=%s and record_key=%s
          and coalesce(is_deleted,0)=0""", (org_id, source_key, record_key),
    )
    source = await cur.fetchone()
    if source is None:
        raise MutationRejected(404, "entity_not_found", "flow record is unavailable")
    # A source import commits before its flow job. Row OCC can still match the
    # old leaf, so never freeze that leaf's old amount into a manual input.
    # Match the existing NULL-safe coverage rule; no global job barrier is needed.
    if any(row.get("source_batch_id") != source["source_batch_id"] for row in rows):
        raise MutationRejected(409, "split_projection_pending",
                               "source projections are updating; refresh and retry")


async def automatic_input(cur, body, user):
    await cur.execute(
        """select * from business_flow_projection_leaf_rows
        where org_id=%s and row_id=%s and is_leaf""", (user.org_id, body.entity_id),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) != 1:
        raise MutationRejected(409, "split_automatic_input_unavailable",
                               "the automatic split changed; refresh and retry")
    row = rows[0]
    if row.get("is_user_modified"):
        raise MutationRejected(409, "split_projection_pending",
                               "the restored automatic split is still being published; retry after refresh")
    await require_current_automatic_source(cur, rows, org_id=user.org_id)
    return {**{key: row.get(key) for key in SPLIT_INPUT_FIELDS},
            "is_user_modified": 0, "is_deleted": 0}


async def prepare_split_input(cur, body, user):
    """Refresh a dormant materialization before a new forward field edit.

    Revisions stay attached to the physical input row. Only the already
    published automatic input values are refreshed; source fields are untouched.
    History restoration deliberately bypasses this forward-only preparation.
    """
    from psycopg import sql

    from .postgres_mutations import _descriptor_field_key, _materialize_automatic_projection_tree

    if body.entity_type in {"split_row", "contract_row_override"}:
        await cur.execute("select * from split_rows where org_id=%s and row_id=%s for update",
                          (user.org_id, body.entity_id))
        existing = dict(await cur.fetchone() or {})
        if retired_automatic_alias(existing):
            raise MutationRejected(409, "split_row_superseded", "this historic split was replaced; refresh before editing")
        if existing:
            await retire_superseded_automatic_inputs(cur, org_id=user.org_id,
                record_id=existing["record_id"], record_key=existing["record_key"])

    if body.entity_type == "split_row" and body.operation == "insert":
        from .split_creation import prepare_split_creation

        prepared = await prepare_split_creation(cur, body, user)
        await retire_superseded_automatic_inputs(cur, org_id=user.org_id,
            record_id=int(body.payload["record_id"]), record_key=prepared["record_key"])
        return prepared["materialized_ids"]
    if body.entity_type == "split_row" and body.operation == "delete":
        await cur.execute("select row_id from split_rows where org_id=%s and row_id=%s", (user.org_id, body.entity_id))
        if await cur.fetchone() is None:
            await _materialize_automatic_projection_tree(cur, body, row_id=body.entity_id, allow_parent=True)
            await cur.execute("select row_id from split_rows where org_id=%s and record_id=(select record_id from split_rows where org_id=%s and row_id=%s)",
                              (user.org_id, user.org_id, body.entity_id))
            return [row["row_id"] for row in await cur.fetchall()]
        return

    split_edit = body.entity_type == "split_row" and body.operation == "update" and _descriptor_field_key(body) in SPLIT_EDIT_FIELDS
    assignment = body.entity_type == "contract_row_override" and body.operation == "upsert"
    if not split_edit and not assignment:
        return
    await cur.execute("select * from split_rows where org_id=%s and row_id=%s for update",
                      (user.org_id, body.entity_id))
    row = dict(await cur.fetchone() or {})
    if not automatic_materialization(row):
        return
    values = await automatic_input(cur, body, user)
    await cur.execute(
        sql.SQL("update split_rows set {} where org_id=%s and row_id=%s").format(
            sql.SQL(",").join(sql.SQL("{}=%s").format(sql.Identifier(key)) for key in values),
        ), (*values.values(), user.org_id, body.entity_id),
    )

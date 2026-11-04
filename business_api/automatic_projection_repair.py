"""Internal queue-only repair of reviewed automatic code/display projections.

Install beside flow_projection_jobs; no endpoint and no direct derived writes.
All callers own the surrounding transaction and must roll it back on rejection.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, fields
from decimal import Decimal
from importlib import import_module
from pathlib import Path

from business_api import flow_leaf_projection as projection
from business_api.repository import MutationRejected
from business_api.source_identity import record_id_for_key
from costflow import split_engine


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), default=str).encode()).hexdigest()


def algorithm_hashes():
    modules = {name: import_module(name) for name in (
        "costflow.amount_classifier", "costflow.cost_code", "costflow.project_map",
        "costflow.services.cost_code_utils", "costflow.services.budget_recognition",
        "costflow.services.contract_matching", "costflow.services.contract_index",
        "costflow.services.retained_recognition", "business_api.supplier_retirement",
        "business_api.legacy_project_owners")}
    modules.update({"costflow.split_engine": split_engine, "business_api.flow_leaf_projection": projection})
    result = {name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
              for name, module in modules.items()}
    guard_path = Path(projection.__file__).with_name("single_pair_projection_guard.py")
    result["business_api.single_pair_projection_guard"] = (
        hashlib.sha256(guard_path.read_bytes()).hexdigest() if guard_path.exists() else None)
    return result


def reject(reason):
    raise MutationRejected(409, "automatic_projection_repair_conflict", reason)


def projection_values(row):
    """All product projection fields except its newly allocated publication id."""
    result = {field.name: row.get(field.name) for field in fields(projection.FlowLeafProjectionRow)
              if field.name not in {"output_revision", "amount_origin"}}
    result["warning_flags"] = list(result["warning_flags"] or [])
    result["split_amount"] = str(Decimal(str(result["split_amount"])).normalize())
    return result


def request_scope(manifest):
    return {"scope_version": 2, "scope_kind": "records", "global_reason": None,
        "source_records": [{"source_key": r["source_key"], "record_key": r["record_key"]}
                           for r in manifest["scope"]["records"]],
        "write_project_ids": manifest["write_project_ids"],
        "comparison_project_ids": manifest["comparison_project_ids"],
        "candidate_change": True, "financial_change": True, "requires_supplier_rollup": True}


async def read_preview(cur, scope):
    """Read only; use the exact production authority and automatic projector."""
    from business_api.dependency_scopes import _expand_scope

    if scope.get("org_id") != "local" or not scope.get("records"):
        reject("invalid or empty reviewed scope")
    selected = scope["records"]
    pairs = [(r["source_key"], r["record_key"]) for r in selected]
    if len(pairs) != len(set(pairs)):
        reject("duplicate source in reviewed scope")
    sk, rk = map(list, zip(*pairs, strict=True))
    ids = [record_id_for_key(key) for key in rk]
    await cur.execute("""with selected(source_key,record_key) as (
        select * from unnest(%s::text[],%s::text[]))
        select s.* from source_transactions s join selected using(source_key,record_key)
        where s.org_id='local' and coalesce(s.is_deleted,0)=0
        order by s.source_key,s.record_key""", (sk, rk))
    sources = {(r["source_key"], r["record_key"]): dict(r) for r in await cur.fetchall()}
    if set(sources) != set(pairs):
        reject("source missing or deleted")
    await cur.execute("""select count(*) as n from split_rows where org_id='local'
        and (record_id=any(%s::bigint[]) or record_key=any(%s::text[]))""", (ids, rk))
    if (await cur.fetchone())["n"]:
        reject("persisted split input appeared, including tombstones")
    await cur.execute("""select count(*) as n from cell_state where org_id='local'
        and record_id=any(%s::bigint[]) and coalesce(is_deleted,0)=0""", (ids,))
    if (await cur.fetchone())["n"]:
        reject("manual source cell appeared")
    await cur.execute("""with selected(source_key,record_key) as (
        select * from unnest(%s::text[],%s::text[]))
        select p.*,exists(select 1 from cloud_contract_row_overrides c
        where c.org_id=p.org_id and c.row_id=p.row_id and coalesce(c.is_deleted,0)=0)
        as has_manual_contract_override from business_flow_projection_leaf_rows p
        join selected using(source_key,record_key) where p.org_id='local'
        order by p.source_key,p.record_key,p.sort_order,p.row_id""", (sk, rk))
    before = {pair: [] for pair in pairs}
    for item in await cur.fetchall():
        row = dict(item)
        row["has_contract_override"] = row["has_manual_contract_override"]
        before[(row["source_key"], row["record_key"])].append(row)
        if (row["has_manual_contract_override"] is not False or row["is_user_modified"]
                or "amount_origin" in row and row["amount_origin"] != "auto"
                or row["recognized_project_state"] in {"user", "manual_override"}
                or row["recognized_cost_code_state"] in {"user", "manual_override"}):
            reject("manual or unknown projection authority appeared")
    row_ids = [r["row_id"] for rows in before.values() for r in rows]
    await cur.execute("""select count(*) as n from cloud_custom_cell_values
        where org_id='local' and row_key=any(%s::text[]) and coalesce(is_deleted,0)=0""", (row_ids,))
    if (await cur.fetchone())["n"]:
        reject("manual custom projection cell appeared")
    code_rows = await projection._cost_code_rows(cur)
    if digest(sorted(code_rows, key=lambda x: x["code"])) != scope["dictionary_sha256"]:
        reject("cost dictionary drift")
    await cur.execute("""select project_id,project_number,project_name from cloud_project_master
        where org_id='local' and coalesce(is_deleted,0)=0 order by project_id""")
    if digest([dict(r) for r in await cur.fetchall()]) != scope["project_dictionary_sha256"]:
        reject("project dictionary drift")
    projects = await projection._project_authority_rows(cur)
    vendors = await projection._vendor_authority_rows(cur)
    contracts = await projection._contract_authority_rows(cur)
    _, identities = projection._project_recognition_authority_from_rows(projects)
    effective = await projection._source_rows(cur, source_key="", source_records=tuple(pairs))
    if {(s["source_key"], s["record_key"]) for s in effective} != set(pairs):
        reject("effective source coverage differs")
    computed = projection._project_automatic_chunk((list(enumerate(effective)), projects,
        code_rows, vendors, contracts, identities, 0, None, None))
    expected = {(effective[i]["source_key"], effective[i]["record_key"]):
        [asdict(r) for r in rows] for i, rows in computed}
    outputs = []
    conflicts = []
    for entry in selected:
        pair = (entry["source_key"], entry["record_key"])
        source, old, new = sources[pair], before[pair], expected[pair]
        if (digest(source) != entry["source_sha256"] or source["revision"] != entry["source_revision"]
                or source["source_batch_id"] != entry["source_batch_id"]):
            reject("source hash, revision or batch drift")
        if {r["row_id"]: digest(r) for r in old} != entry["before_rows"]:
            reject("projection drift or already repaired")
        leaves = [r for r in new if r["is_leaf"]]
        slots = [[r["recognized_cost_code"], str(Decimal(str(r["split_amount"])).normalize())]
                 for r in leaves]
        if slots != entry["expected_leaf_slots"] or len(leaves) != entry["expected_leaf_count"]:
            conflicts.append({"source_key": pair[0], "record_key": pair[1],
                "reason": "code_amount_slots_differ", "expected_slots": entry["expected_leaf_slots"],
                "candidate_slots": slots, "expected_leaf_count": entry["expected_leaf_count"],
                "candidate_leaf_count": len(leaves)})
        if any(r["recognized_project_id"] != entry["expected_project_id"] for r in leaves):
            conflicts.append({"source_key": pair[0], "record_key": pair[1],
                "reason": "project_attribution_differs", "current_project_id": entry["expected_project_id"],
                "candidate_project_ids": sorted({r["recognized_project_id"] for r in leaves}),
                "candidate_project_states": sorted({r["recognized_project_state"] for r in leaves})})
        candidate_total = sum(Decimal(str(r["split_amount"])) for r in leaves)
        if candidate_total != Decimal(str(entry["source_total"])):
            conflicts.append({"source_key": pair[0], "record_key": pair[1],
                "reason": "total_not_conserved", "source_total": entry["source_total"],
                "candidate_total": str(candidate_total)})
        if any("split_amount_mapping_unresolved" in (r["warning_flags"] or ()) for r in leaves):
            conflicts.append({"source_key": pair[0], "record_key": pair[1],
                "reason": "split_amount_mapping_unresolved"})
        outputs.append({"source_key": pair[0], "record_key": pair[1],
            "before": [projection_values(r) for r in old],
            "expected": [projection_values(r) for r in new]})
    if conflicts:
        error = MutationRejected(409, "automatic_projection_repair_conflict",
            "runtime output differs from reviewed source oracle; no repair admitted")
        error.details = conflicts
        rejected_pairs = {(r["source_key"], r["record_key"]) for r in conflicts}
        error.safe_source_records = [{"source_key": p[0], "record_key": p[1]} for p in pairs if p not in rejected_pairs]
        error.observed_outputs = outputs
        raise error
    write_projects = sorted({e["expected_project_id"] for e in selected if e["expected_project_id"]})
    expanded = await _expand_scope(cur, projects=write_projects, records=pairs,
        candidate_write=True, expand_ledgers=True)
    return {"scope": scope, "outputs": outputs,
        "algorithm_hashes": algorithm_hashes(),
        "policy_sha256": (globals().get("_READONLY_POLICY_SHA256")
            or hashlib.sha256(Path(__file__).read_bytes()).hexdigest()),
        "authority_sha256": digest({"projects": projects, "vendors": vendors, "contracts": contracts,
                                    "effective_sources": effective}),
        "engine_sha256": hashlib.sha256(Path(split_engine.__file__).read_bytes()).hexdigest(),
        "projector_sha256": hashlib.sha256(Path(projection.__file__).read_bytes()).hexdigest(),
        "write_project_ids": write_projects,
        "comparison_project_ids": sorted(set(expanded.project_ids) - set(write_projects))}


async def commit_repair(cur, manifest):
    """Enqueue existing domain jobs under exact scope; never modify any input."""
    from psycopg.types.json import Jsonb

    from business_api.dependency_scopes import (
        acquire_scope,
        projection_scope,
        validate_projection_scope,
    )
    from business_api.file_imports import _queue_jobs
    from business_api.impact import ImpactGraph

    key = "automatic-code-display-repair:" + digest(manifest)
    await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
    await cur.execute("select user_id,payload,authoritative_result from business_mutations where idempotency_key=%s", (key,))
    existing = await cur.fetchone()
    if existing is not None:
        if existing["user_id"] != "system:controlled-maintenance" or existing["payload"] != manifest:
            reject("idempotency receipt conflict")
        result = dict(existing["authoritative_result"])
        await cur.execute("select job_id,job_type,status,output_revision from business_compute_jobs "
            "where operation_id=%s order by job_type,job_id", (result["operation_id"],))
        return {**result, "replayed": True, "completion_verified": False,
                "observed_job_states": [dict(r) for r in await cur.fetchall()]}
    request = request_scope(manifest)
    job = {"job_type": "rebuild_split_rows", "project_ids": manifest["write_project_ids"], "request_scope": request}
    scope = await projection_scope(cur, job)
    guard = await acquire_scope(cur, scope)
    if await projection_scope(cur, job) != scope:
        reject("project dependency scope changed while acquiring locks")
    if await read_preview(cur, manifest["scope"]) != manifest:
        reject("reviewed runtime preview drifted")
    audit_id, operation_id, diagnostics_id = (uuid.uuid4().hex for _ in range(3))
    impact = ImpactGraph().resolve("update", "split_row")
    await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
        entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,payload,impact)
        values(%s,%s,%s,'system:controlled-maintenance',%s,%s,'repair_automatic_code_display',
            'split_row',%s,0,0,%s,%s)""", (audit_id, operation_id, diagnostics_id, key, key,
            digest(manifest["scope"]), Jsonb(manifest), Jsonb(impact.model_dump())))
    request["automatic_code_display_repair"] = {"audit_id": audit_id, "manifest_sha256": digest(manifest)}
    jobs = await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=operation_id,
        diagnostics_id=diagnostics_id, source_detail="controlled automatic code/display projection repair",
        rows_imported=0, rows_skipped=0, project_ids=manifest["write_project_ids"], request_scope=request)
    await validate_projection_scope(cur, guard)
    result = {"audit_id": audit_id, "operation_id": operation_id, "diagnostics_id": diagnostics_id,
        "idempotency_key": key, "manifest_sha256": digest(manifest),
        "queued_jobs": [job.model_dump(mode="json") for job in jobs],
        "status": "accepted_for_processing", "completion_verified": False}
    await cur.execute("update business_mutations set authoritative_result=%s where audit_id=%s", (Jsonb(result), audit_id))
    return result


async def validate_worker_repair(cur, job, *, after=False):
    """Called before and after the existing FLOW builder, under its scope guard."""
    from business_api.dependency_scopes import validate_projection_scope

    binding = (job.get("request_scope") or {}).get("automatic_code_display_repair")
    if binding is None:
        return
    guard = job.get("_dependency_guard")
    if guard is None:
        reject("controlled rebuild requires existing projection scope guard")
    await validate_projection_scope(cur, guard)
    await cur.execute("select user_id,payload,operation_id from business_mutations where audit_id=%s", (binding["audit_id"],))
    audit = await cur.fetchone()
    if (not audit or audit["user_id"] != "system:controlled-maintenance"
            or audit["operation_id"] != job.get("operation_id")
            or digest(audit["payload"]) != binding["manifest_sha256"]):
        reject("worker audit binding invalid")
    manifest = audit["payload"]
    expected_request = request_scope(manifest)
    if any((job.get("request_scope") or {}).get(k) != v for k, v in expected_request.items()):
        reject("worker record/project scope differs from reviewed manifest")
    if not after:
        if await read_preview(cur, manifest["scope"]) != manifest:
            reject("queued repair inputs or authority drifted")
        return
    for output in manifest["outputs"]:
        await cur.execute("""select * from business_flow_projection_leaf_rows
            where org_id='local' and source_key=%s and record_key=%s order by sort_order,row_id""",
            (output["source_key"], output["record_key"]))
        actual = [projection_values(dict(r)) for r in await cur.fetchall()]
        if sorted(actual, key=lambda x: x["row_id"]) != sorted(output["expected"], key=lambda x: x["row_id"]):
            reject("worker produced unexpected projection; transaction must roll back")
    await validate_projection_scope(cur, guard)

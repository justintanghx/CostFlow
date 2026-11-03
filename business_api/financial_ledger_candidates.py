"""Authorized candidate reads in one existing PostgreSQL snapshot transaction."""

import json
from dataclasses import asdict

from costflow.services.financial_ledger import RULE_VERSION, identifier, ledger_group_content_hash
from costflow.services.financial_ledger_candidates import candidate_hash, candidate_request

from .financial_ledger_accounting import (
    _accounting_capacity,
    _accounting_cpu,
    _flow_comparison_context,
    _json,
    _lines,
    _load_flow_comparison_inputs,
)
from .repository import MutationRejected


async def read_candidate_inputs(cur, request, user, *, retained_scope=None):
    """No writes/locks/publications; also usable inside guarded accounting."""
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .authority_jobs import SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader

    project = str(request.get("project_id") or "").strip()
    unrestricted = str(user.role).strip() in {"super_admin", "admin"}
    # Only the internal annotation refresh supplies its persisted read boundary.
    # A bounded system reader must not acquire new projects via an admin role.
    allow_unassigned = unrestricted or bool(retained_scope and retained_scope.get("allow_unassigned"))
    if user.org_id != "local" or not project or project == "__org__":
        raise MutationRejected(403, "ledger_scope_denied", "an authorized project is required")
    if not unrestricted and project not in user.project_ids:
        raise MutationRejected(403, "project_access_denied", "project access is unavailable")
    lines = (*await _accounting_cpu(_lines, request.get("lines")),
             *await _accounting_cpu(_lines, request.get("previous_lines") or []),
             *await _accounting_cpu(_lines, candidate_request(request).get("adjusted_lines") or []))
    await cur.execute("select project_id from cloud_project_master where org_id=%s and coalesce(is_deleted,0)=0 "
                      "and (%s or project_id=any(%s::text[])) order by project_id",
                      (user.org_id, unrestricted, list(user.project_ids)))
    visible = tuple(row["project_id"] for row in await cur.fetchall())
    if project not in visible:
        raise MutationRejected(403, "project_access_denied", "project access is unavailable")
    await cur.execute(SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL)
    if not (await cur.fetchone())["enabled"]:
        raise MutationRejected(503, "ledger_candidates_unavailable", "source input version migration is required")
    # Absence cannot be claimed while an incoming source has no current
    # projection. This is only an existence check, never an unscoped body read.
    # Unknown project assignments fail closed until normal workers resolve them.
    await cur.execute("""select exists(select 1 from source_transactions source
        left join business_source_fingerprint_rows fingerprint on fingerprint.org_id=source.org_id
          and fingerprint.source_key=source.source_key and fingerprint.record_key=source.record_key
        where source.org_id=%s and (
          (coalesce(source.is_deleted,0)=0 and (fingerprint.row_fingerprint is null or fingerprint.input_binding is distinct from
            source.fingerprint_input_version::text || '/' || fingerprint.row_fingerprint
            or (not exists(
            select 1 from business_flow_projection_leaf_rows leaf where leaf.org_id=source.org_id
              and leaf.source_key=source.source_key and leaf.record_key=source.record_key
              and leaf.source_batch_id is not distinct from source.source_batch_id)
            and not exists(select 1 from business_compute_jobs job
              join business_flow_projection_outputs output on output.output_revision=job.output_revision
              cross join lateral jsonb_array_elements(case
                when jsonb_typeof(job.output_detail->'empty_source_records')='array'
                then job.output_detail->'empty_source_records' else '[]'::jsonb end) proof
              join split_rows tombstone on tombstone.org_id=source.org_id
                and tombstone.record_key=source.record_key and coalesce(tombstone.is_deleted,0)=1
              left join business_revisions structure on
                structure.entity_key='split_structure:'||source.org_id||':'||tombstone.record_id::text
              where job.job_type='rebuild_split_rows' and job.status in ('succeeded','done')
                and job.cancel_requested_at is null and job.output_revision>0
                and proof->>'version'='1' and proof->>'org_id'=source.org_id
                and proof->>'source_key'=source.source_key and proof->>'record_key'=source.record_key
                and proof->>'source_revision'=source.revision::text
                and proof->>'source_batch_id' is not distinct from source.source_batch_id
                and proof->>'source_fingerprint'=fingerprint.row_fingerprint
                and proof->>'structure_revision'=coalesce(structure.revision,0)::text))))
          or (coalesce(source.is_deleted,0)<>0 and exists(
            select 1 from business_flow_projection_leaf_rows leaf where leaf.org_id=source.org_id
              and leaf.source_key=source.source_key and leaf.record_key=source.record_key and leaf.is_leaf)))) as pending""",
        (user.org_id,))
    if (await cur.fetchone())["pending"]:
        raise MutationRejected(409, "ledger_projection_pending", "source projections are updating")
    numbers = tuple(sorted({identifier(line.flow_no) for line in lines if identifier(line.flow_no) and not line.is_ramp}))
    amounts = tuple(sorted({line.cost for line in lines if line.is_ramp}))
    rows, vendors = await _load_flow_comparison_inputs(cur, org_id=user.org_id,
        candidate_scope=(project, (*visible, "") if allow_unassigned else visible, numbers, amounts))
    # Published zero-leaf sources have no candidate body. Include their exact
    # identities in the existing independent empty-source proof, within scope.
    await cur.execute("""select distinct source.source_key,source.record_key
        from source_transactions source join split_rows deleted on deleted.org_id=source.org_id
          and deleted.record_key=source.record_key and coalesce(deleted.is_deleted,0)=1
        where source.org_id=%s and coalesce(source.is_deleted,0)=0
          and deleted.recognized_project_id=any(%s::text[]) and (
            deleted.recognized_project_id=%s or btrim(coalesce(source.request_no,''))=any(%s::text[])
            or (%s and source.source_key='ramp'))
          and not exists(select 1 from business_flow_projection_leaf_rows leaf where leaf.org_id=source.org_id
            and leaf.source_key=source.source_key and leaf.record_key=source.record_key and leaf.is_leaf)
        order by source.source_key,source.record_key limit %s""",
        (user.org_id, [*visible, ""] if allow_unassigned else list(visible), project, list(numbers), bool(amounts), _ANALYSIS_INPUT_ROW_LIMIT + 1))
    empty_records = {(row["source_key"], row["record_key"]) for row in await cur.fetchall()}
    records = tuple(sorted({(row["source_key"], row["record_key"]) for row in rows} | empty_records))
    if len(records) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise MutationRejected(409, "ledger_projection_pending", "candidate source proof exceeds input capacity")
    coverage = await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", org_id=user.org_id, query_runner=fetchall,
            query_runner_trust_jsonb=True).project_input_coverage(
                project_ids=(project,), source_records=records, ledger_project_ids=(project,)))
    if not coverage["complete"]:
        raise MutationRejected(409, "ledger_projection_pending", "source projections are updating")
    await cur.execute("""select source.source_key,source.record_key,source.revision,source.source_batch_id,
        fingerprint.input_binding from unnest(%s::text[],%s::text[]) selected(source_key,record_key)
        join source_transactions source on source.org_id=%s and source.source_key=selected.source_key
          and source.record_key=selected.record_key
        join business_source_fingerprint_rows fingerprint on fingerprint.org_id=source.org_id
          and fingerprint.source_key=source.source_key and fingerprint.record_key=source.record_key
        order by source.source_key,source.record_key""",
        ([key[0] for key in records], [key[1] for key in records], user.org_id))
    versions = [dict(row) for row in await cur.fetchall()]
    if len(versions) != len(records):
        raise MutationRejected(409, "ledger_projection_pending", "candidate source versions are incomplete")
    empty_proofs = {}
    if empty_records:
        from .empty_flow_coverage import proven_empty_sources

        empty_proofs = await _build_with_transaction_reader(cur, lambda fetchall:
            proven_empty_sources(fetchall, org_id=user.org_id, source_records=tuple(sorted(empty_records))))
    await cur.execute("select revision,ledger_lines from business_financial_ledgers where org_id=%s and project_id=%s",
                      (user.org_id, project))
    ledger = dict(await cur.fetchone() or {})
    return rows, vendors, {
        "schema": "ledger_candidates.v1", "rule_version": RULE_VERSION, "complete": True,
        "decision_protocols": ["ledger_decisions.v1"],
        "payment_edit_protocols": [1],
        "scope": {"org_id": user.org_id, "user_id": user.user_id,
                  "project_id": project, "visible_project_ids": list(visible), "allow_unassigned": allow_unassigned, "role": user.role},
        "request_hash": candidate_hash(candidate_request(request)),
        "input_hash": candidate_hash({"sources": versions, "empty_proofs": [empty_proofs[key] for key in sorted(empty_proofs)]}),
        "source_versions": versions,
        "ledger_revision": int(ledger.get("revision") or 0),
        "ledger_line_revisions": {line["line_id"]: candidate_hash(line) for line in ledger.get("ledger_lines", [])},
        "read_scope": {"project_id": project, "requested_flow_numbers": list(numbers),
                       "requested_ramp_amounts": [str(value) for value in amounts],
                       "returned_leaf_count": len(rows), "source_record_count": len(records),
                       "local_leaf_count": sum(row["recognized_project_id"] == project for row in rows),
                       "projection_absence_check": "organization_exists_only"},
        "coverage": coverage,
    }


def build_candidates(inputs):
    rows, vendors, result = inputs
    # Only the authorized selected rows supply source-recipient aliases.
    _, groups, aliases = _flow_comparison_context(rows, vendors)
    result = json.loads(_json({**result, "rows": rows,
        "groups": [{**asdict(group), "amount": str(group.amount)} for group in groups],
        "aliases": aliases, "flow_content_hash": ledger_group_content_hash(groups)}))
    result["content_hash"] = candidate_hash(result["rows"])
    result["candidate_revision"] = candidate_hash(result)
    return result


async def load_candidates(repository, request, user):
    with _accounting_capacity():
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set transaction isolation level repeatable read read only")
                from .hot_read_snapshot import protect_hot_snapshot_async
                await protect_hot_snapshot_async(cur)
                inputs = await read_candidate_inputs(cur, request, user)
        result = await _accounting_cpu(build_candidates, inputs)
    if request.get("candidate_revision") and request["candidate_revision"] != result["candidate_revision"]:
        raise MutationRejected(409, "ledger_candidates_changed", "ledger candidates changed; reopen and review")
    return result

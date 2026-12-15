"""Revision-fenced, changed-only Cost Code projection refresh jobs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .flow_leaf_projection import stage_cost_code_projection_candidates
from .job_control import checkpoint_job
from .project_grouping import project_group_sql

COST_CODE_SCAN_JOB_TYPE = "scan_cost_code_projection_changes"
# A candidate frozen before hourly trades and invoice subjects were
# interpreted cannot be reused for a new dictionary scan.
COST_CODE_RULES_VERSION = "split-engine-v3-item-scopes"
FLOW_AUTHORITY_LOCK_KEY = "costflow:flow-projection-authority"
PROJECT_ROLLUP_JOB_TYPE = "recalculate_project_rollups"


async def ensure_bundled_cost_codes(repository):
    """Install on first start, or correct the unchanged previous standard once.

    Use the ordinary dictionary mutation and its projection jobs. Never replace
    an edited directory, re-enable a deleted row, or import on every API page.
    """
    from dataclasses import asdict

    from costflow.cost_code import bundled_cost_codes

    from .file_imports import _parsed, apply_business_file_import
    from .impact import ImpactGraph
    from .models import UserContext
    from .secure_file_imports import ImportRevisionConflictError

    rows = [asdict(entry) for entry in bundled_cost_codes().ordered]
    signature = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    operation = "bundled-cost-dictionary-" + signature[:24]

    class ChangedDirectory(Exception):
        pass

    async def eligible_rows(cur):
        await cur.execute("""select code,description,desc_zh,scope_en,scope_zh,level,sort_index,source,is_deleted
            from cloud_cost_code_dict where org_id='local'""")
        current = await cur.fetchall()
        if any(r["source"] not in ("import", "file_import", "manual") for r in current):
            return []
        # A few locally maintained codes can coexist with bootstrap seeds.
        # Exclude them and tombstones from both the write set and the old
        # edition comparison. An independent file import remains authoritative.
        protected = {r["code"] for r in current if r["source"] == "manual" or r["is_deleted"]}
        selected = [r for r in rows if r["code"] not in protected]
        imported = {r["code"]: {k: r[k] for k in rows[0]} for r in current if r["source"] == "file_import"}
        if not imported:
            return selected
        previous = {r["code"]: dict(r) for r in rows}
        previous["07-46-0030"]["description"] = previous["07-46-0020"]["description"]
        return selected if ({k: v for k, v in imported.items() if k not in protected}
                            == {k: v for k, v in previous.items() if k not in protected}) else []

    async def validate(cur):
        if await eligible_rows(cur) != selected_rows:
            raise ChangedDirectory

    async def supersede_bootstrap(cur, result):
        # A new bundled edition schedules a complete publication in this
        # transaction. Old, independent per-project recovery requests would
        # each recalculate stale inputs before the upgrade could start.
        publications = [j for j in result["queued_jobs"] if j["job_type"] == PROJECT_ROLLUP_JOB_TYPE
                        and not j["project_ids"] and "source_records" not in j["request_scope"]
                        and j["request_scope"].get("scope_kind", "global") == "global"]
        if len(publications) != 1:
            return
        await cur.execute("""
            update business_compute_jobs j set status='cancelled', cancelled_at=now(), finished_at=now(),
                progress_stage='cancelled', progress_updated_at=now(), cancel_requested_at=now(),
                cancel_requested_by='system:projection-bootstrap',
                request_scope=j.request_scope || jsonb_build_object('superseded_by_job_id',%s::text)
            from business_mutations m
            where m.audit_id=j.audit_id and m.operation_id=j.operation_id
              and m.user_id='system:projection-bootstrap' and m.operation='bootstrap'
              and j.job_type='recalculate_project_rollups' and j.status in ('queued','failed')
              and j.cancel_requested_at is null and j.lease_token is null
              and j.request_scope @> '{"bootstrap":true,"scope_kind":"projects","scope_version":2}'::jsonb
              and not (j.request_scope ?| array['source_records','source_schedule_import'])
              and not exists (select 1 from business_compute_jobs sibling
                  where sibling.operation_id=j.operation_id and sibling.job_type<>j.job_type)
            """, (publications[0]["job_id"],))

    async with repository._pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("""select coalesce((select revision from business_revisions
            where entity_key='file_import:cost_code_dict'),0) as revision,
            exists(select 1 from business_mutations where idempotency_key=%s) as applied""", (operation,))
        state = await cur.fetchone()
        if state["applied"]:
            return None
        selected_rows = await eligible_rows(cur)
        if not selected_rows:
            return None
    try:
        # The bundled edition migrates the expense policy as well as its
        # dictionary. One full projection covers both. Later file imports
        # continue to use the changed-record scan.
        impact = ImpactGraph().resolve("import", "cost_code_dict").model_copy(update={
            "compute_jobs": ["rebuild_project_resolution", "rebuild_vendor_resolution",
                             "recalculate_contract_rollups", "recalculate_supplier_rollups",
                             PROJECT_ROLLUP_JOB_TYPE],
        })
        return await apply_business_file_import(
            repository, _parsed("cost_code_dict", "Explanation of Scope 12.10", selected_rows),
            user=UserContext(user_id="system:projection-bootstrap"),
            impact=impact,
            operation_id=operation, diagnostics_id=operation, idempotency_key=operation,
            base_revision=state["revision"], validate_in_transaction=validate,
            finalize_in_transaction=supersede_bootstrap,
        )
    except (ChangedDirectory, ImportRevisionConflictError):
        # A concurrent explicit import owns the newer dictionary.
        return None


@dataclass(frozen=True)
class CostCodeProjectionScanResult:
    output_revision: int
    scanned_records: int
    changed_records: int
    affected_project_ids: tuple[str, ...]
    candidate_revision: int
    candidate_hash: str
    master_revision: int
    master_hash: str
    rules_version: str
    superseded: bool = False


def dictionary_snapshot_from_rows(rows: list[dict[str, Any]]) -> dict[str, object]:
    """Return the canonical active dictionary identity plus monotonic row revision sum."""
    canonical_rows = [
        {
            "code": str(row.get("code") or "").strip(),
            "description": str(row.get("description") or "").strip(),
            "desc_zh": str(row.get("desc_zh") or "").strip(),
            "scope_en": str(row.get("scope_en") or "").strip(),
            "scope_zh": str(row.get("scope_zh") or "").strip(),
            "level": int(row.get("level") or 0),
            "sort_index": int(row.get("sort_index") or 0),
            "revision": int(row.get("revision") or 0),
            "is_deleted": int(row.get("is_deleted") or 0),
        }
        for row in rows
    ]
    canonical_rows.sort(key=lambda row: row["code"])
    payload = json.dumps(
        canonical_rows,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "revision": sum(int(row["revision"]) for row in canonical_rows),
        "content_hash": hashlib.sha256(payload).hexdigest(),
        "rules_version": COST_CODE_RULES_VERSION,
    }


async def cost_code_dictionary_snapshot(cur: Any) -> dict[str, object]:
    await cur.execute(
        """select code,description,desc_zh,scope_en,scope_zh,level,sort_index,
          revision,is_deleted
        from cloud_cost_code_dict
        where org_id='local'
        order by code"""
    )
    return dictionary_snapshot_from_rows([dict(row) for row in await cur.fetchall()])


async def flow_projection_authority_snapshot(cur: Any) -> dict[str, object]:
    """Bind project master and mapping inputs used by the same SplitEngine scan."""
    await cur.execute(
        """select 'master' as authority_type,project_id as authority_key,
          project_number,project_name,'' as project_id,'' as mapping_state,
          revision,is_deleted
        from cloud_project_master where org_id='local'
        union all
        select 'mapping' as authority_type,source_project_token as authority_key,
          '' as project_number,'' as project_name,project_id,mapping_state,
          revision,is_deleted
        from cloud_project_mapping where org_id='local'
        order by authority_type,authority_key"""
    )
    rows = [dict(row) for row in await cur.fetchall()]
    canonical = json.dumps(
        rows,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return {
        "revision": sum(int(row.get("revision") or 0) for row in rows),
        "content_hash": hashlib.sha256(canonical).hexdigest(),
    }


async def lock_cost_code_dictionary(cur: Any) -> None:
    """Serialize a short dictionary mutation with a scan's final publish boundary."""
    await cur.execute(
        "select pg_advisory_xact_lock(hashtext(%s)::bigint)",
        (FLOW_AUTHORITY_LOCK_KEY,),
    )


async def try_lock_cost_code_dictionary(cur: Any) -> bool:
    await cur.execute(
        "select pg_try_advisory_xact_lock(hashtext(%s)::bigint) as locked",
        (FLOW_AUTHORITY_LOCK_KEY,),
    )
    row = await cur.fetchone()
    return bool((row or {}).get("locked"))


async def scan_cost_code_projection_changes(
    cur: Any,
    job: dict[str, Any],
) -> CostCodeProjectionScanResult:
    """Scan one immutable dictionary candidate and publish only changed automatic records."""
    job_id = str(job.get("job_id") or "").strip()
    replay = await _replay_result(cur, job_id)
    if replay is not None:
        return replay
    candidate, master_candidate = _candidate_snapshot(job)
    await checkpoint_job(job, stage="cost_code_scan", current=0, total=3)
    scanned_records = await stage_cost_code_projection_candidates(cur, job=job)
    await checkpoint_job(job, stage="cost_code_scan", current=1, total=3)

    locked = await try_lock_cost_code_dictionary(cur)
    current_snapshot = await cost_code_dictionary_snapshot(cur)
    current_master = await flow_projection_authority_snapshot(cur)
    if not locked or current_snapshot != candidate or current_master != master_candidate:
        result = CostCodeProjectionScanResult(
            output_revision=await _current_flow_revision(cur),
            scanned_records=scanned_records,
            changed_records=0,
            affected_project_ids=(),
            candidate_revision=int(candidate["revision"]),
            candidate_hash=str(candidate["content_hash"]),
            master_revision=int(master_candidate["revision"]),
            master_hash=str(master_candidate["content_hash"]),
            rules_version=str(candidate["rules_version"]),
            superseded=True,
        )
        await _persist_scan_output(cur, job_id=job_id, result=result)
        return result

    if job.get("_cost_code_cell_merge"):
        guard = job.get("_dependency_guard")
        if guard is None or not guard.scope.global_write:
            raise RuntimeError("dictionary reprojection requires the global input write guard")
        changes = await _changed_records(cur, merged_cells=True)
    else:
        changes = await _changed_records(cur)
    if changes:
        changes = await _lock_current_changed_records(cur, changes)
    if not changes:
        result = CostCodeProjectionScanResult(
            output_revision=await _current_flow_revision(cur),
            scanned_records=scanned_records,
            changed_records=0,
            affected_project_ids=(),
            candidate_revision=int(candidate["revision"]),
            candidate_hash=str(candidate["content_hash"]),
            master_revision=int(master_candidate["revision"]),
            master_hash=str(master_candidate["content_hash"]),
            rules_version=str(candidate["rules_version"]),
        )
        await _persist_scan_output(cur, job_id=job_id, result=result)
        return result

    output_revision = await _next_flow_revision(cur)
    await _publish_changed_records(
        cur,
        job=job,
        changes=changes,
        output_revision=output_revision,
    )
    affected_project_ids = tuple(
        sorted(
            {
                str(project_id or "").strip()
                for change in changes
                for project_id in _json_list(change.get("project_ids"))
                if str(project_id or "").strip()
            }
        )
    )
    result = CostCodeProjectionScanResult(
        output_revision=output_revision,
        scanned_records=scanned_records,
        changed_records=len(changes),
        affected_project_ids=affected_project_ids,
        candidate_revision=int(candidate["revision"]),
        candidate_hash=str(candidate["content_hash"]),
        master_revision=int(master_candidate["revision"]),
        master_hash=str(master_candidate["content_hash"]),
        rules_version=str(candidate["rules_version"]),
    )
    await _persist_scan_output(cur, job_id=job_id, result=result)
    await checkpoint_job(job, stage="cost_code_scan", current=3, total=3)
    return result


def _candidate_snapshot(
    job: dict[str, Any],
) -> tuple[dict[str, object], dict[str, object]]:
    request_scope = job.get("request_scope")
    raw = request_scope.get("cost_code_dictionary") if isinstance(request_scope, dict) else None
    raw_master = (
        request_scope.get("flow_projection_authority")
        if isinstance(request_scope, dict)
        else None
    )
    if not isinstance(raw, dict) or not isinstance(raw_master, dict):
        raise RuntimeError("cost code scan requires a frozen dictionary candidate")
    candidate = {
        "revision": int(raw.get("revision") or 0),
        "content_hash": str(raw.get("content_hash") or "").strip(),
        "rules_version": str(raw.get("rules_version") or "").strip(),
    }
    if not candidate["content_hash"] or candidate["rules_version"] != COST_CODE_RULES_VERSION:
        raise RuntimeError("cost code scan dictionary candidate is incomplete")
    master_candidate = {
        "revision": int(raw_master.get("revision") or 0),
        "content_hash": str(raw_master.get("content_hash") or "").strip(),
    }
    if not master_candidate["content_hash"]:
        raise RuntimeError("cost code scan project authority candidate is incomplete")
    return candidate, master_candidate


async def _replay_result(cur: Any, job_id: str) -> CostCodeProjectionScanResult | None:
    await cur.execute(
        """select output_revision,scanned_records,changed_records,affected_project_ids,
          candidate_revision,candidate_hash,master_revision,master_hash,
          rules_version,superseded
        from business_cost_code_projection_scan_outputs where job_id=%s""",
        (job_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return CostCodeProjectionScanResult(
        output_revision=int(row.get("output_revision") or 0),
        scanned_records=int(row.get("scanned_records") or 0),
        changed_records=int(row.get("changed_records") or 0),
        affected_project_ids=tuple(str(item) for item in _json_list(row.get("affected_project_ids"))),
        candidate_revision=int(row.get("candidate_revision") or 0),
        candidate_hash=str(row.get("candidate_hash") or ""),
        master_revision=int(row.get("master_revision") or 0),
        master_hash=str(row.get("master_hash") or ""),
        rules_version=str(row.get("rules_version") or ""),
        superseded=bool(row.get("superseded")),
    )


async def _current_flow_revision(cur: Any) -> int:
    await cur.execute(
        "select revision from business_projection_revisions where projection_key='flow'"
    )
    row = await cur.fetchone()
    return int((row or {}).get("revision") or 0)


async def _next_flow_revision(cur: Any) -> int:
    await cur.execute(
        """insert into business_projection_revisions(projection_key,revision,updated_at)
        values('flow',0,now()) on conflict(projection_key) do nothing"""
    )
    await cur.execute(
        """select revision from business_projection_revisions
        where projection_key='flow' for update"""
    )
    row = await cur.fetchone()
    return int((row or {}).get("revision") or 0) + 1


async def _changed_records(cur: Any, *, merged_cells: bool = False) -> list[dict[str, Any]]:
    signature = """jsonb_agg(jsonb_build_array(
      row_id,parent_row_id,level,sort_order,is_leaf,project_name,cost_code,
      recognized_project_id,recognized_project_state,recognized_project_name,
      recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,
      split_amount,source_batch_id,contract_allocation,is_user_modified
    ) order by sort_order,row_id)"""
    await cur.execute(
        f"""with safe_scope as (
          select frozen.source_key,frozen.record_key
          from costflow_cost_code_source_snapshot frozen
          join source_transactions source using(source_key,record_key)
          where source.org_id='local' and coalesce(source.is_deleted,0)=0
            and source.revision=frozen.revision
        ), candidate as (
          select source_key,record_key,{signature} as signature,
            array_agg(distinct {project_group_sql("candidate_leaf")})
              filter(where {project_group_sql("candidate_leaf")} is not null) as project_ids
          from costflow_cost_code_projection_candidates candidate_leaf
          join safe_scope using(source_key,record_key)
          group by source_key,record_key
        ), current_rows as (
          select source_key,record_key,{signature} as signature,
            array_agg(distinct {project_group_sql()})
              filter(where {project_group_sql()} is not null) as project_ids
          from business_flow_projection_leaf_rows leaf
          join safe_scope using(source_key,record_key)
          where leaf.org_id='local' and ({'true' if merged_cells else 'false'} or (leaf.is_user_modified=false
            and not exists (
              select 1 from business_flow_projection_leaf_rows manual
              where manual.org_id=leaf.org_id and manual.source_key=leaf.source_key
                and manual.record_key=leaf.record_key and manual.is_user_modified=true
            )))
          group by leaf.source_key,leaf.record_key
        )
        select coalesce(candidate.source_key,current_rows.source_key) as source_key,
          coalesce(candidate.record_key,current_rows.record_key) as record_key,
          array(select distinct value from unnest(
            coalesce(candidate.project_ids,'{{}}'::text[]) ||
            coalesce(current_rows.project_ids,'{{}}'::text[])
          ) value where value != '' order by value) as project_ids
        from candidate full join current_rows using(source_key,record_key)
        where candidate.signature is distinct from current_rows.signature
        order by source_key,record_key"""
    )
    return [dict(row) for row in await cur.fetchall()]


async def _lock_current_changed_records(
    cur: Any,
    changes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Lock only changed source rows and discard candidates whose revision advanced."""
    source_keys = [str(row.get("source_key") or "").strip() for row in changes]
    record_keys = [str(row.get("record_key") or "").strip() for row in changes]
    await cur.execute(
        """create temporary table costflow_cost_code_changed_records(
          source_key text not null, record_key text not null,
          primary key(source_key,record_key)
        ) on commit drop"""
    )
    await cur.execute(
        """insert into costflow_cost_code_changed_records(source_key,record_key)
        select * from unnest(%s::text[],%s::text[])""",
        (source_keys, record_keys),
    )
    await cur.execute(
        """select source.source_key,source.record_key
        from source_transactions source
        join costflow_cost_code_changed_records changed using(source_key,record_key)
        join costflow_cost_code_source_snapshot frozen using(source_key,record_key)
        where source.org_id='local' and coalesce(source.is_deleted,0)=0
          and source.revision=frozen.revision
        for update of source"""
    )
    await cur.fetchall()
    await cur.execute(
        """delete from costflow_cost_code_changed_records changed
        where not exists (
          select 1 from source_transactions source
          join costflow_cost_code_source_snapshot frozen using(source_key,record_key)
          where source.source_key=changed.source_key
            and source.record_key=changed.record_key
            and source.org_id='local' and coalesce(source.is_deleted,0)=0
            and source.revision=frozen.revision
        )"""
    )
    await cur.execute(
        """select source_key,record_key
        from costflow_cost_code_changed_records
        order by source_key,record_key"""
    )
    safe_keys = {
        (str(row.get("source_key") or ""), str(row.get("record_key") or ""))
        for row in await cur.fetchall()
    }
    return [
        row
        for row in changes
        if (
            str(row.get("source_key") or "").strip(),
            str(row.get("record_key") or "").strip(),
        )
        in safe_keys
    ]


async def _publish_changed_records(
    cur: Any,
    *,
    job: dict[str, Any],
    changes: list[dict[str, Any]],
    output_revision: int,
) -> None:
    """Publish records already fenced in ``costflow_cost_code_changed_records``."""
    if not changes:
        raise ValueError("changed projection publish requires at least one record")
    # The dictionary changes leaf revisions without changing the source supplier.
    # Carry only a current match for the same locked source and policy. Stale
    # or missing matches remain visible to the normal vendor coverage checks.
    from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

    await cur.execute("""with prior as (
        select leaf.org_id,leaf.source_key,leaf.record_key,max(leaf.output_revision) as revision
        from business_flow_projection_leaf_rows leaf join costflow_cost_code_changed_records changed
          using(source_key,record_key) where leaf.org_id='local' and leaf.is_leaf
        group by leaf.org_id,leaf.source_key,leaf.record_key
      ) update business_vendor_resolution_rows vendor set flow_output_revision=%s,updated_at=now()
        from prior join source_transactions source using(org_id,source_key,record_key)
        where (vendor.org_id,vendor.source_key,vendor.record_key)=(prior.org_id,prior.source_key,prior.record_key)
          and vendor.flow_output_revision=prior.revision and vendor.source_batch_id=source.source_batch_id
          and coalesce(vendor.raw_payee,'')=coalesce(source.payee,'') and vendor.effective_match_key is not null
          and vendor.recognition_schema_version=%s and exists (
            select 1 from costflow_cost_code_projection_candidates candidate where candidate.is_leaf
              and (candidate.org_id,candidate.source_key,candidate.record_key)=(prior.org_id,prior.source_key,prior.record_key))""",
        (output_revision, VENDOR_RECOGNITION_SCHEMA_VERSION))
    await cur.execute(
        """delete from business_flow_projection_leaf_rows target
        using costflow_cost_code_changed_records changed
        where target.org_id='local'
          and target.source_key=changed.source_key
          and target.record_key=changed.record_key
          and (target.is_user_modified=false or %s)""", (bool(job.get("_cost_code_cell_merge")),)
    )
    await cur.execute(
        """insert into business_flow_projection_leaf_rows(
          org_id,source_key,record_key,record_id,row_id,parent_row_id,level,sort_order,is_leaf,
          project_name,cost_code,recognized_project_id,recognized_project_state,
          recognized_project_name,recognized_cost_code,recognized_cost_code_state,
          recognized_cost_code_desc,split_amount,split_basis,warning_flags,
          is_user_modified,source_batch_id,contract_allocation,
          output_revision,created_at,updated_at
        )
        select candidate.org_id,candidate.source_key,candidate.record_key,candidate.record_id,
          candidate.row_id,candidate.parent_row_id,candidate.level,candidate.sort_order,
          candidate.is_leaf,candidate.project_name,candidate.cost_code,
          candidate.recognized_project_id,candidate.recognized_project_state,
          candidate.recognized_project_name,candidate.recognized_cost_code,
          candidate.recognized_cost_code_state,candidate.recognized_cost_code_desc,
          candidate.split_amount,candidate.split_basis,candidate.warning_flags,
          candidate.is_user_modified,candidate.source_batch_id,candidate.contract_allocation,%s,now(),now()
        from costflow_cost_code_projection_candidates candidate
        join costflow_cost_code_changed_records changed using(source_key,record_key)""",
        (output_revision,),
    )
    await cur.execute(
        """update business_projection_revisions set revision=%s,updated_at=now()
        where projection_key='flow'""",
        (output_revision,),
    )
    await cur.execute(
        """select
          count(distinct (source_key,record_key)) as detail_rows,
          count(distinct (source_key,recognized_project_id))
            filter(where is_leaf=true) as rollup_rows,
          count(*) as leaf_rows
        from business_flow_projection_leaf_rows"""
    )
    counts = dict(await cur.fetchone() or {})
    await cur.execute(
        """insert into business_flow_projection_outputs(
          output_revision,source_key,source_batch_id,detail_rows,rollup_rows,leaf_rows,created_at
        ) values(%s,'cost_code_dictionary','',%s,%s,%s,now())""",
        (
            output_revision,
            int(counts.get("detail_rows") or 0),
            int(counts.get("rollup_rows") or 0),
            int(counts.get("leaf_rows") or 0),
        ),
    )
    project_ids = sorted(
        {
            str(project_id or "").strip()
            for change in changes
            for project_id in _json_list(change.get("project_ids"))
            if str(project_id or "").strip()
        }
    )
    if project_ids:
        from .deferred_project_publication import publication_request_scope

        if job.get("_cost_code_contract_inputs"):
            await cur.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,job_type,
                cache_scopes,project_ids,request_scope,source_detail,status)
                values(%s,%s,%s,%s,'recalculate_contract_rollups','["contract"]'::jsonb,%s::jsonb,%s::jsonb,
                       'cost-code allocation changes','queued') on conflict(job_id) do nothing""",
                (f"{job['job_id']}:contract-rollups", job.get("audit_id") or "", job.get("operation_id") or "",
                 job.get("diagnostics_id") or "", json.dumps(project_ids), json.dumps({"trigger_job_id":job["job_id"]})))
        child_job_id = f"{str(job.get('job_id') or '').strip()}:project-rollups"
        request_scope = json.dumps(
            publication_request_scope(PROJECT_ROLLUP_JOB_TYPE,
                                      {"trigger_job_id": str(job.get("job_id") or "").strip()}),
            separators=(",", ":"),
        )
        await cur.execute(
            """insert into business_compute_jobs(
              job_id,audit_id,operation_id,diagnostics_id,job_type,cache_scopes,
              project_ids,source_key,source_batch_id,request_scope,source_detail,
              rows_imported,rows_skipped,status
            ) select %s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,'','',%s::jsonb,%s,0,0,'queued'
            where not exists (
              select 1 from business_compute_jobs existing
              where existing.operation_id=%s and existing.job_type='recalculate_project_rollups'
                and existing.status in ('queued','leased','running')
                and ((existing.project_ids='[]'::jsonb and not (existing.request_scope ? 'source_records'))
                     or (existing.project_ids<>'[]'::jsonb and existing.project_ids @> %s::jsonb))
            )
            on conflict(job_id) do nothing""",
            (
                child_job_id,
                str(job.get("audit_id") or ""),
                str(job.get("operation_id") or ""),
                str(job.get("diagnostics_id") or ""),
                PROJECT_ROLLUP_JOB_TYPE,
                json.dumps(["project"], separators=(",", ":")),
                json.dumps(project_ids, separators=(",", ":")),
                request_scope,
                "cost-code projection changes",
                str(job.get("operation_id") or ""),
                json.dumps(project_ids, separators=(",", ":")),
            ),
        )


async def _persist_scan_output(
    cur: Any,
    *,
    job_id: str,
    result: CostCodeProjectionScanResult,
) -> None:
    await cur.execute(
        """insert into business_cost_code_projection_scan_outputs(
          job_id,output_revision,scanned_records,changed_records,affected_project_ids,
          candidate_revision,candidate_hash,master_revision,master_hash,
          rules_version,superseded,created_at
        ) values(%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,now())""",
        (
            job_id,
            result.output_revision,
            result.scanned_records,
            result.changed_records,
            json.dumps(list(result.affected_project_ids), separators=(",", ":")),
            result.candidate_revision,
            result.candidate_hash,
            result.master_revision,
            result.master_hash,
            result.rules_version,
            result.superseded,
        ),
    )


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list | tuple):
        return list(value)
    if isinstance(value, str) and value.strip():
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    return []

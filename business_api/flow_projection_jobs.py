"""Durable PostgreSQL worker for the source-flow projection vertical."""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .dependency_scopes import (
    ScopeGuard,
    lock_projection_scope,
    projection_write_projects,
    validate_projection_scope,
)
from .flow_leaf_projection import rebuild_flow_leaf_projection, source_record_scope
from .job_control import checkpoint_job
from .models import ComputeJobRunItem, ComputeJobRunResponse

FLOW_JOB_TYPE = "rebuild_split_rows"


@dataclass(frozen=True)
class FlowProjectionResult:
    output_revision: int
    detail_rows: int
    rollup_rows: int
    leaf_rows: int = 0
    empty_source_records: tuple[dict[str, Any], ...] = ()
    created_at: str = ""
    content_baselines: tuple = ()


async def claim_flow_job(
    cur: Any,
    *,
    worker_id: str,
    lease_seconds: int = 60,
) -> dict[str, Any] | None:
    """Atomically lease one ready or expired flow job using SKIP LOCKED."""
    lease_token = uuid.uuid4().hex
    await cur.execute(
        """
        with candidate as (
            select job_id
            from business_compute_jobs
            where job_type = %s
              and attempts < max_attempts
              and cancel_requested_at is null
              and (
                (status in ('queued','failed') and not_before <= now())
                or (status in ('leased','running') and lease_expires_at < now())
              )
            order by not_before, created_at, job_id
            for update skip locked
            limit 1
        )
        update business_compute_jobs job
        set status='leased', lease_owner=%s, lease_token=%s,
            lease_expires_at=now() + (%s * interval '1 second'),
            heartbeat_at=now(), attempts=job.attempts+1,
            started_at=coalesce(job.started_at, now()), finished_at=null,
            last_error=null
        from candidate
        where job.job_id=candidate.job_id
        returning job.*
        """,
        (FLOW_JOB_TYPE, worker_id, lease_token, max(1, int(lease_seconds))),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def rebuild_flow_projection(cur: Any, job: dict[str, Any], *, leaf_builder=None) -> FlowProjectionResult:
    """Persist recognized flow detail and project rollups in one transaction."""
    if (job.get("request_scope") or {}).get("single_pair_restore") is not None:
        from .single_pair_restore_runtime import single_pair_restore_builder_matches
        if not single_pair_restore_builder_matches(leaf_builder, job):
            raise ValueError("single_pair_restore_requires_pinned_leaf_builder")
    guard = await lock_projection_scope(cur, job)
    from .automatic_projection_repair import validate_worker_repair

    await validate_worker_repair(cur, job)
    exact_write_projects = projection_write_projects(job)
    source_key = str(job.get("source_key") or "").strip()
    source_records = source_record_scope(job)
    if (job.get("request_scope") or {}).get("project_name_refresh") is not None:
        if leaf_builder is not None:
            raise ValueError("project_name_refresh_builder_conflict")
        return await _refresh_project_names(cur, job, guard)
    financial_before = None
    await checkpoint_job(job, stage="flow_projection_prepare", current=0, total=3)
    if source_records == ():
        await cur.execute("select revision from business_projection_revisions where projection_key='flow'")
        current_revision = int((await cur.fetchone() or {}).get("revision") or 0)
        await cur.execute(
            """select detail_rows,rollup_rows,leaf_rows
            from business_flow_projection_outputs
            where output_revision=%s""",
            (current_revision,),
        )
        manifest = await cur.fetchone()
        if manifest is None:
            raise RuntimeError("empty flow scope requires the current persisted projection output")
        return FlowProjectionResult(
            output_revision=current_revision,
            detail_rows=int(manifest.get("detail_rows") or 0),
            rollup_rows=int(manifest.get("rollup_rows") or 0),
            leaf_rows=int(manifest.get("leaf_rows") or 0),
        )
    if isinstance(guard, ScopeGuard):
        from .flow_financial_changes import read_financial_leaf_baseline

        financial_before = await read_financial_leaf_baseline(cur, org_id=guard.scope.org_id,
            source_key=source_key, source_records=source_records)
    raw_job_project_ids = job.get("project_ids") or []
    if isinstance(raw_job_project_ids, str):
        try:
            raw_job_project_ids = json.loads(raw_job_project_ids)
        except json.JSONDecodeError:
            raw_job_project_ids = []
    affected_project_ids = {
        str(project_id or "").strip()
        for project_id in raw_job_project_ids
        if str(project_id or "").strip()
    } if isinstance(raw_job_project_ids, list) else set()
    if source_records is not None and exact_write_projects is None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            select distinct affected.recognized_project_id
            from business_flow_projection_leaf_rows affected
            join scoped on scoped.source_key=affected.source_key
              and scoped.record_key=affected.record_key
            where affected.is_leaf=true
              and coalesce(affected.recognized_project_id,'')<>''""",
            (source_keys, record_keys),
        )
        affected_project_ids.update(
            str(row.get("recognized_project_id") or "").strip()
            for row in await cur.fetchall()
            if str(row.get("recognized_project_id") or "").strip()
        )
    # An exclusive local gate already excludes every other FLOW publisher.
    # Reserve its existing transactional counter before COPY, so these rows do
    # not need a second full-table write. Scoped work must still compute before
    # taking that shared publication counter; its rows are bound only at the end.
    early_revision = (isinstance(guard, ScopeGuard) and guard.scope.global_write is True
                      and guard.scope.org_id == "local")
    output_revision = 0
    if early_revision:
        await validate_projection_scope(cur, guard)
        output_revision = await _next_flow_revision(cur)
    source_keys: list[str] = []
    record_keys: list[str] = []
    if source_records is not None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
    leaf_rows = await (leaf_builder or rebuild_flow_leaf_projection)(
        cur,
        source_key=source_key,
        output_revision=output_revision,
        job=job,
    )
    await validate_worker_repair(cur, job, after=True)
    if source_records is not None and exact_write_projects is None:
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            select distinct affected.recognized_project_id
            from business_flow_projection_leaf_rows affected
            join scoped on scoped.source_key=affected.source_key
              and scoped.record_key=affected.record_key
            where affected.is_leaf=true
              and coalesce(affected.recognized_project_id,'')<>''""",
            (source_keys, record_keys),
        )
        affected_project_ids.update(
            str(row.get("recognized_project_id") or "").strip()
            for row in await cur.fetchall()
            if str(row.get("recognized_project_id") or "").strip()
        )
        await cur.execute(
            """update business_compute_jobs
            set project_ids=%s::jsonb
            where operation_id=%s
              and status not in ('succeeded','cancelled','dead')
              and job_type in ('recalculate_supplier_rollups',
                               'recalculate_project_rollups')""",
            (
                json.dumps(sorted(affected_project_ids), separators=(",", ":")),
                str(job.get("operation_id") or ""),
            ),
        )
    await checkpoint_job(job, stage="flow_projection_rollup", current=2, total=3)
    await validate_projection_scope(cur, job["_dependency_guard"])
    if not early_revision:
        output_revision = await _next_flow_revision(cur)
        if source_records is not None:
            await cur.execute(
                """with scoped(source_key,record_key) as (select * from unnest(%s::text[],%s::text[]))
                update business_flow_projection_leaf_rows leaf set output_revision=%s
                from scoped where leaf.source_key=scoped.source_key and leaf.record_key=scoped.record_key
                  and leaf.output_revision=0""", (source_keys, record_keys, output_revision),
            )
        else:
            await cur.execute(
                "update business_flow_projection_leaf_rows set output_revision=%s "
                "where output_revision=0 and (%s='' or source_key=%s)",
                (output_revision, source_key, source_key),
            )
    await cur.execute(
        """
        select
          count(distinct (source_key,record_key)) as detail_rows,
          count(distinct (source_key,recognized_project_id))
            filter(where is_leaf=true) as rollup_rows
        from business_flow_projection_leaf_rows
        where output_revision=%s
        """,
        (output_revision,),
    )
    counts = dict(await cur.fetchone() or {})
    detail_rows = int(counts.get("detail_rows") or 0)
    rollup_rows = int(counts.get("rollup_rows") or 0)
    await _publish_flow_output(cur, output_revision=output_revision, source_key=source_key,
        source_batch_id=str(job.get("source_batch_id") or ""), detail_rows=detail_rows,
        rollup_rows=rollup_rows, leaf_rows=leaf_rows)
    from .empty_flow_coverage import capture_empty_sources

    empty_sources = await capture_empty_sources(cur, job)
    if financial_before is not None:
        from .flow_financial_changes import publish_financial_leaf_baseline

        difference = await publish_financial_leaf_baseline(cur, org_id=guard.scope.org_id,
            source_key=source_key, source_records=source_records, before=financial_before)
        # This input delta is not yet final vendor/contract output scope.
        job["_financial_leaf_input_difference"] = difference
    return FlowProjectionResult(output_revision, detail_rows, rollup_rows, leaf_rows, empty_sources)


async def _refresh_project_names(cur, job, guard) -> FlowProjectionResult:
    """Publish current UID labels without recognizing or editing source facts.

    This is not a source rebuild. Existing source-batch coverage, manual edits,
    fingerprints and pending input jobs remain authoritative for the original
    financial-readiness checks. No empty-source coverage is manufactured here.
    """
    if (not isinstance(guard, ScopeGuard) or not guard.scope.global_write
            or guard.scope.org_id != "local"
            or job.get("job_type") != "rebuild_project_resolution"
            or job.get("source_key") or job.get("source_batch_id")
            or job.get("project_ids") or source_record_scope(job) is not None
            or (job.get("request_scope") or {}).get("project_name_refresh") is not True
            or (job.get("source_detail") != "api_dependency_batch" and not str(job.get("source_detail") or "").startswith("lark-project-json:"))):
        raise ValueError("project_name_refresh_scope_invalid")
    # Request flags alone never authorize a different compute operation. Bind
    # this mode to the original directory publisher's persisted mutation.
    if job.get("source_detail") == "api_dependency_batch":
        await cur.execute(
            "select payload from business_mutations where operation_id=%s "
            "and audit_id=%s and entity_type='api_dependency_batch' "
            "and entity_id=%s and operation='import'",
            (str(job.get("operation_id") or ""),str(job.get("audit_id") or ""),
             str(job.get("operation_id") or "")))
    else:
        await cur.execute(
            "select payload from business_mutations where operation_id=%s "
            "and audit_id=%s and operation='import' "
            "and entity_type='project_master' and entity_id='project_master' and exists("
            "select 1 from file_import_runs run where run.org_id=%s "
            "and run.import_type='project_master' and run.status='succeeded' "
            "and run.parsed_state->>'source_kind'='project_directory_json' "
            "and run.result->>'audit_id'=business_mutations.audit_id "
            "and run.result->>'operation_id'=business_mutations.operation_id "
            "and run.result->'queued_jobs' @> %s::jsonb)",
            (str(job.get("operation_id") or ""),str(job.get("audit_id") or ""),
             guard.scope.org_id,json.dumps([{"job_id":str(job.get("job_id") or "")}])))
    saved = await cur.fetchone()
    payload = (saved or {}).get("payload") or {}
    if (not isinstance(payload, dict)
            or payload.get("changed_types") != ["project_master"]
            or payload.get("project_name_refresh") is not True):
        raise ValueError("project_name_refresh_origin_invalid")
    await lock_running_flow_job(cur, job)
    await validate_projection_scope(cur, guard)
    from .compute_projection_jobs import _coalesced_dependency_sql

    # A failed/exhausted manual or source rebuild is still an unconsumed
    # input. A new label generation must not make it look current. Unlike the
    # ordinary runnable-job predicate this includes terminal failures; only a
    # transaction-coalesced job with its original successful replacement is
    # known to have been consumed. Do not infer recovery from timestamps.
    await cur.execute(
        "select exists(select 1 from business_compute_jobs pending "
        "where pending.job_id<>%s and pending.job_type in "
        "('fingerprint_source_rows','rebuild_split_rows','rebuild_project_resolution') "
        "and pending.status not in ('succeeded','done') "
        "and exists(select 1 from business_mutations input_write "
        "where input_write.audit_id=pending.audit_id "
        "and input_write.operation_id=pending.operation_id "
        "and (input_write.entity_type in "
        "('source_rows','split_row','split_tree','cell_state','contract_row_override',"
        "'flow_amount_override','project_mapping','contract_vendor_resolution_override',"
        "'project_master') "
        "and not (input_write.entity_type='project_master' "
        "and input_write.payload->'changed_types'='[\"project_master\"]'::jsonb "
        "and input_write.payload->>'project_name_refresh'='true' "
        "and exists(select 1 from file_import_runs native_run "
        "where native_run.org_id='local' and native_run.import_type='project_master' "
        "and native_run.status='succeeded' "
        "and native_run.parsed_state->>'source_kind'='project_directory_json' "
        "and native_run.result->>'audit_id'=input_write.audit_id "
        "and native_run.result->>'operation_id'=input_write.operation_id "
        "and native_run.result->'queued_jobs' @> jsonb_build_array("
        "jsonb_build_object('job_id',pending.job_id)))) "
        "or (input_write.entity_type='api_dependency_batch' "
        "and input_write.payload->'changed_types' ? 'source_rows'))) "
        f"and not {_coalesced_dependency_sql(require_success=True, dependency_alias='pending')}) "
        "as unconsumed_inputs", (str(job.get("job_id") or ""),))
    pending = await cur.fetchone()
    if pending is None or pending.get("unconsumed_inputs") is not False:
        raise RuntimeError("project name refresh has unconsumed FLOW inputs")
    await cur.execute("select revision from business_projection_revisions where projection_key='flow'")
    previous = int((await cur.fetchone() or {}).get("revision") or 0)
    await cur.execute("select output_revision from business_flow_projection_outputs where output_revision=%s",
                      (previous,))
    if previous <= 0 or await cur.fetchone() is None:
        raise RuntimeError("project name refresh requires an existing FLOW output")
    output_revision = await _next_flow_revision(cur)
    # Keep every other column byte-for-byte: UID/state, source lineage, row
    # identity/topology, cost code, split amount and manual overrides. Missing
    # or deleted master IDs retain their previous label and attribution.
    await cur.execute(
        """update business_flow_projection_leaf_rows leaf
        set recognized_project_name=project.project_name
        from cloud_project_master project
        where leaf.org_id=%s and project.org_id=leaf.org_id
          and project.project_id=leaf.recognized_project_id
          and coalesce(project.is_deleted,0)=0
          and nullif(btrim(project.project_name),'') is not null
          and leaf.recognized_project_name is distinct from project.project_name""",
        (guard.scope.org_id,))
    await cur.execute(
        "update business_flow_projection_leaf_rows set output_revision=%s where org_id=%s",
        (output_revision, guard.scope.org_id))
    await cur.execute(
        """select count(*) as leaf_rows,
          count(distinct (source_key,record_key)) as detail_rows,
          count(distinct (source_key,recognized_project_id)) filter(where is_leaf=true) as rollup_rows
        from business_flow_projection_leaf_rows where org_id=%s""", (guard.scope.org_id,))
    counts = dict(await cur.fetchone() or {})
    result = FlowProjectionResult(output_revision, int(counts.get("detail_rows") or 0),
                                  int(counts.get("rollup_rows") or 0), int(counts.get("leaf_rows") or 0))
    await validate_projection_scope(cur, guard)
    await _publish_flow_output(cur, output_revision=output_revision, source_key="",
        source_batch_id="", detail_rows=result.detail_rows, rollup_rows=result.rollup_rows,
        leaf_rows=result.leaf_rows)
    return result


async def _publish_flow_output(cur, *, output_revision, source_key, source_batch_id,
                               detail_rows, rollup_rows, leaf_rows, return_created_at=False):
    """Publish the generation reserved by _next_flow_revision in this transaction."""
    await cur.execute(
        """insert into business_projection_revisions(projection_key,revision,updated_at)
        values('flow',%s,now()) on conflict(projection_key) do update
        set revision=excluded.revision, updated_at=excluded.updated_at""",
        (output_revision,),
    )
    await cur.execute(
        """insert into business_flow_projection_outputs(
        output_revision,source_key,source_batch_id,detail_rows,rollup_rows,leaf_rows,created_at)
        values(%s,%s,%s,%s,%s,%s,now())""" + (" returning created_at" if return_created_at else ""),
        (
            output_revision,
            source_key,
            source_batch_id,
            detail_rows,
            rollup_rows,
            leaf_rows,
        ),
    )

    if return_created_at:
        published = await cur.fetchone()
        if published is None or published.get("created_at") is None:
            raise ValueError("FLOW publication timestamp is missing")
        # Match the normal read-model datetime representation byte-for-byte.
        # A different separator represents the same instant but a different root.
        return published["created_at"].isoformat()
    return None


async def publish_scalar_flow_edit(cur, *, before, field, expected_manual_revision, guard, flow_reads=()):
    """Publish one typed leaf edit and its exact source-difference baselines.

    Financial versions and the outbox must be committed in this same caller
    transaction. No worker is queued and no sibling leaf is rebuilt.
    """
    from .financial_edit import write_projected_leaf_edit
    from .flow_financial_changes import (
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
        read_financial_leaf_baseline,
    )

    org_id = before["org_id"]
    records = ((before["source_key"], before["record_key"]),)
    held = getattr(cur.connection, "_costflow_dependency_scope", None)
    if (org_id != "local" or not isinstance(guard, ScopeGuard) or not held or not held[2]
            or guard.scope.org_id != org_id
            or not guard.scope.global_write and records[0] not in guard.scope.source_records):
        raise ValueError("scalar FLOW publication requires the deployment record write guard")
    await validate_projection_scope(cur, guard)
    baseline = await read_financial_leaf_baseline(cur, org_id=org_id, source_key="", source_records=records)
    if baseline.missing_leaf_count:
        raise ValueError("scalar FLOW publication requires complete financial leaf baselines")
    output_revision = await _next_flow_revision(cur)
    admitted = []
    if flow_reads:
        from .flow_content_publication import lock_flow_content_edit_baseline
        from .read_models import ReadModelUnavailable

        if field not in {"remark", "split_amount", "recognized_cost_code", "include_in_dynamic", "recognized_vendor_name", "attributed_contract"}:
            raise ValueError("FLOW scope publication requires a supported same-project scalar edit")
        for read, root in sorted(flow_reads, key=lambda item: item[0].scope.scope_hash):
            try:
                head = await lock_flow_content_edit_baseline(cur, read, expected_root=root, dependency_guard=guard)
            except ReadModelUnavailable:
                # A stale optional cache baseline never changes the authoritative
                # edit. It cannot produce an incrementally verified scope patch.
                continue
            admitted.append((read, root, head))
    after = await write_projected_leaf_edit(cur, before=before, field=field,
        expected_manual_revision=expected_manual_revision, output_revision=output_revision, guard=guard)
    inputs = await publish_financial_leaf_baseline(cur, org_id=org_id, source_key="",
        source_records=records, before=baseline)
    outputs = await publish_resolved_financial_leaf_outputs(cur, org_id=org_id,
        source_key="", source_records=records)
    if (set(inputs.changed_leaf_ids) | set(outputs.changed_leaf_ids)) - {before["row_id"]}:
        raise ValueError("scalar FLOW publication found a changed sibling baseline")
    await cur.execute("select source_batch_id from source_transactions "
        "where org_id=%s and source_key=%s and record_key=%s and coalesce(is_deleted,0)=0",
        (org_id, *records[0]))
    source = await cur.fetchone()
    if source is None:
        raise ValueError("scalar FLOW publication source is unavailable")
    # These counts describe the rows in this generation, as in the full writer.
    created_at = await _publish_flow_output(cur, output_revision=output_revision, source_key=records[0][0],
        source_batch_id=str(source["source_batch_id"] or ""), detail_rows=1, rollup_rows=1, leaf_rows=1, return_created_at=True)
    await validate_projection_scope(cur, guard)
    return after, FlowProjectionResult(output_revision, 1, 1, 1, created_at=created_at, content_baselines=tuple(admitted))


async def _next_flow_revision(cur: Any) -> int:
    """Reserve a revision with the existing row lock; publish it only at the end."""
    await cur.execute(
        """insert into business_projection_revisions(projection_key,revision,updated_at)
        values('flow',0,now()) on conflict(projection_key) do nothing"""
    )
    await cur.execute(
        """select revision from business_projection_revisions
        where projection_key='flow' for update"""
    )
    current = await cur.fetchone()
    return int((current or {}).get("revision") or 0) + 1


async def lock_running_flow_job(cur: Any, job: dict[str, Any]) -> dict[str, Any]:
    """Verify the live lease without blocking a concurrent cancellation update."""
    job_id = str(job.get("job_id") or "")
    lease_token = str(job.get("lease_token") or "")
    await cur.execute(
        """select job_id, job_type, status, lease_token, attempts, max_attempts,
                  source_key, source_batch_id
        from business_compute_jobs
        where job_id=%s and status='running' and lease_token=%s
          and cancel_requested_at is null""",
        (job_id, lease_token),
    )
    locked = await cur.fetchone()
    if locked is None:
        raise RuntimeError("flow job lease was lost before domain writes")
    return dict(locked)


async def complete_flow_job(
    cur: Any,
    job: dict[str, Any],
    result: FlowProjectionResult,
) -> None:
    if result.output_revision <= 0:
        raise RuntimeError("flow job cannot succeed without an output revision")
    await cur.execute(
        """select output_revision,leaf_rows from business_flow_projection_outputs
        where output_revision=%s""",
        (result.output_revision,),
    )
    manifest = await cur.fetchone()
    if manifest is None:
        raise RuntimeError("flow job cannot succeed without persisted projection output")
    if int(manifest.get("leaf_rows") or 0) != result.leaf_rows:
        raise RuntimeError("flow job cannot succeed with a partial leaf output manifest")
    await cur.execute(
        """
        update business_compute_jobs
        set status='succeeded', output_revision=%s,
            output_detail=jsonb_build_object(
              'detail_rows',%s,'rollup_rows',%s,'leaf_rows',%s,'empty_source_records',%s::jsonb
            ),
            finished_at=now(), lease_owner=null, lease_token=null,
            lease_expires_at=null, heartbeat_at=now(), last_error=null
        where job_id=%s and status='running' and lease_token=%s
          and cancel_requested_at is null
        """,
        (
            result.output_revision,
            result.detail_rows,
            result.rollup_rows,
            result.leaf_rows,
            json.dumps(result.empty_source_records),
            str(job.get("job_id") or ""),
            str(job.get("lease_token") or ""),
        ),
    )
    if cur.rowcount != 1:
        raise RuntimeError("flow job lease was lost before completion")


async def fail_flow_job(
    cur: Any,
    job: dict[str, Any],
    error: Exception,
    *,
    retry_delay_seconds: int = 5,
) -> str:
    attempts = int(job.get("attempts") or 0)
    max_attempts = max(1, int(job.get("max_attempts") or 3))
    status = "dead" if attempts >= max_attempts else "failed"
    await cur.execute(
        f"""
        update business_compute_jobs
        set status='{status}', last_error=%s, finished_at=now(),
            not_before=now() + (%s * interval '1 second'),
            lease_owner=null, lease_token=null, lease_expires_at=null,
            heartbeat_at=now()
        where job_id=%s and lease_token=%s and cancel_requested_at is null
        """,
        (
            str(error)[:1000],
            max(0, int(retry_delay_seconds)),
            str(job.get("job_id") or ""),
            str(job.get("lease_token") or ""),
        ),
    )
    if cur.rowcount != 1:
        raise RuntimeError("flow job lease was lost before failure could be recorded")
    return status


async def run_flow_projection_jobs(
    connection: Any,
    *,
    max_jobs: int = 50,
    worker_id: str = "",
    lease_seconds: int = 60,
    retry_delay_seconds: int = 5,
    projection: Callable[[Any, dict[str, Any]], Awaitable[FlowProjectionResult]] = rebuild_flow_projection,
) -> ComputeJobRunResponse:
    """Claim and execute flow jobs; domain failure rolls back before job failure persists."""
    bounded_limit = max(0, min(int(max_jobs), 200))
    clean_worker_id = str(worker_id or "").strip() or f"worker-{uuid.uuid4().hex}"
    items: list[ComputeJobRunItem] = []
    for _index in range(bounded_limit):
        async with connection.cursor() as cur:
            await _dead_letter_expired_jobs(cur)
            job = await claim_flow_job(
                cur,
                worker_id=clean_worker_id,
                lease_seconds=lease_seconds,
            )
        await connection.commit()
        if job is None:
            break
        try:
            async with connection.cursor() as cur:
                await cur.execute(
                    """update business_compute_jobs set status='running', heartbeat_at=now(),
                    lease_expires_at=now() + (%s * interval '1 second')
                    where job_id=%s and status='leased' and lease_token=%s
                      and cancel_requested_at is null returning job_id""",
                    (
                        max(1, int(lease_seconds)),
                        str(job.get("job_id") or ""),
                        str(job.get("lease_token") or ""),
                    ),
                )
                if await cur.fetchone() is None:
                    raise RuntimeError("flow job lease was lost before execution")
            await connection.commit()
            async with connection.cursor() as cur:
                await lock_running_flow_job(cur, job)
                result = await projection(cur, job)
                await complete_flow_job(cur, job, result)
            await connection.commit()
            items.append(
                ComputeJobRunItem(
                    job_id=str(job.get("job_id") or ""),
                    job_type=FLOW_JOB_TYPE,
                    status="succeeded",
                    detail=f"flow projection output revision {result.output_revision}",
                    output_revision=result.output_revision,
                )
            )
        except Exception as exc:
            await connection.rollback()
            async with connection.cursor() as cur:
                status = await fail_flow_job(
                    cur,
                    job,
                    exc,
                    retry_delay_seconds=retry_delay_seconds,
                )
            await connection.commit()
            items.append(
                ComputeJobRunItem(
                    job_id=str(job.get("job_id") or ""),
                    job_type=FLOW_JOB_TYPE,
                    status=status,
                    detail=str(exc)[:1000],
                )
            )
    return ComputeJobRunResponse(
        attempted=len(items),
        completed=sum(item.status == "succeeded" for item in items),
        failed=sum(item.status in {"failed", "dead"} for item in items),
        items=items,
    )


async def _dead_letter_expired_jobs(cur: Any) -> None:
    await cur.execute(
        """
        update business_compute_jobs
        set status='dead', finished_at=now(), last_error='lease expired after maximum attempts',
            lease_owner=null, lease_token=null, lease_expires_at=null
        where job_type=%s and status in ('leased','running')
          and cancel_requested_at is null
          and lease_expires_at < now() and attempts >= max_attempts
        """,
        (FLOW_JOB_TYPE,),
    )

"""Durable PostgreSQL worker for the source-flow projection vertical."""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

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


async def rebuild_flow_projection(cur: Any, job: dict[str, Any]) -> FlowProjectionResult:
    """Persist recognized flow detail and project rollups in one transaction."""
    source_key = str(job.get("source_key") or "").strip()
    source_records = source_record_scope(job)
    await checkpoint_job(job, stage="flow_projection_prepare", current=0, total=3)
    await cur.execute(
        """insert into business_projection_revisions(projection_key,revision,updated_at)
        values('flow',0,now()) on conflict(projection_key) do nothing"""
    )
    await cur.execute(
        """select revision from business_projection_revisions
        where projection_key='flow' for update"""
    )
    current = await cur.fetchone()
    current_revision = int((current or {}).get("revision") or 0)
    if source_records == ():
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
    if source_records is not None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            select distinct affected.recognized_project_id
            from (
              select projection.recognized_project_id
              from business_flow_projection_rows projection
              join scoped on scoped.source_key=projection.source_key
                and scoped.record_key=projection.record_key
              union all
              select leaf.recognized_project_id
              from business_flow_projection_leaf_rows leaf
              join scoped on scoped.source_key=leaf.source_key
                and scoped.record_key=leaf.record_key
              where leaf.is_leaf=true
            ) affected
            where coalesce(affected.recognized_project_id,'')<>''""",
            (source_keys, record_keys),
        )
        affected_project_ids.update(
            str(row.get("recognized_project_id") or "").strip()
            for row in await cur.fetchall()
            if str(row.get("recognized_project_id") or "").strip()
        )
    output_revision = current_revision + 1
    source_keys: list[str] = []
    record_keys: list[str] = []
    if source_records is not None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
        if source_records:
            await cur.execute(
                """with scoped(source_key,record_key) as (
                  select * from unnest(%s::text[], %s::text[])
                )
                delete from business_flow_projection_rows target
                using scoped
                where target.source_key=scoped.source_key
                  and target.record_key=scoped.record_key""",
                (source_keys, record_keys),
            )
    else:
        await cur.execute(
            """delete from business_flow_projection_rows
            where (%s='' or source_key=%s)""",
            (source_key, source_key),
        )
    if source_records is None or source_records:
        record_scope_cte = (
            """scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            ),"""
            if source_records is not None
            else ""
        )
        source_join = (
            """join scoped on scoped.source_key=source.source_key
             and scoped.record_key=source.record_key"""
            if source_records is not None
            else ""
        )
        source_predicate = (
            "coalesce(source.is_deleted,0)=0"
            if source_records is not None
            else "coalesce(source.is_deleted,0)=0 and (%s='' or source.source_key=%s)"
        )
        insert_params: tuple[Any, ...] = (
            (source_keys, record_keys, output_revision)
            if source_records is not None
            else (output_revision, source_key, source_key)
        )
        await cur.execute(
            f"""
        with {record_scope_cte}
        project_tokens as not materialized (
            select token, min(project_id) as project_id
            from (
                select lower(trim(project_name)) as token, project_id
                from cloud_project_master
                where org_id='local' and coalesce(is_deleted,0)=0
                union all
                select lower(trim(coalesce(nullif(project_number,''),project_id))) as token,
                       project_id
                from cloud_project_master
                where org_id='local' and coalesce(is_deleted,0)=0
            ) candidates
            group by token
        )
        insert into business_flow_projection_rows(
            org_id, source_key, record_key, recognized_project_id,
            recognized_cost_code, split_amount, source_batch_id,
            output_revision, raw_json, created_at, updated_at
        )
        select
            'local', source.source_key, source.record_key,
            coalesce(project.project_id, ''),
            coalesce(nullif(source.sw_cost_code,''), nullif(source.desc_cost_code,''), ''),
            case
              when replace(replace(coalesce(nullif(source.flow_split_amount,''),
                   nullif(source.sw_split_amount,''), nullif(source.amount,''), '0'), ',', ''), '$', '')
                   ~ '^-?[0-9]+([.][0-9]+)?$'
              then replace(replace(coalesce(nullif(source.flow_split_amount,''),
                   nullif(source.sw_split_amount,''), nullif(source.amount,''), '0'), ',', ''), '$', '')::numeric
              else 0::numeric
            end,
            source.source_batch_id, %s,
            jsonb_build_object(
                'desc_project', source.desc_project,
                'project_matched', project.project_id is not null,
                'source_row', source.source_row
            ),
            now(), now()
        from source_transactions source
        {source_join}
        left join project_tokens project
          on project.token=lower(trim(source.desc_project))
        where {source_predicate}
        """,
            insert_params,
        )
    rollup_source_keys = sorted(set(source_keys))
    if source_records is not None:
        if rollup_source_keys:
            await cur.execute(
                """delete from business_flow_projection_rollups
                where source_key=any(%s::text[])""",
                (rollup_source_keys,),
            )
    else:
        await cur.execute(
            """delete from business_flow_projection_rollups
            where (%s='' or source_key=%s)""",
            (source_key, source_key),
        )
    if source_records is None or rollup_source_keys:
        rollup_predicate = (
            "source_key=any(%s::text[])"
            if source_records is not None
            else "(%s='' or source_key=%s)"
        )
        rollup_params: tuple[Any, ...] = (
            (output_revision, rollup_source_keys)
            if source_records is not None
            else (output_revision, source_key, source_key)
        )
        await cur.execute(
            f"""
        insert into business_flow_projection_rollups(
            org_id, source_key, recognized_project_id, split_amount,
            row_count, output_revision, created_at, updated_at
        )
        select org_id, source_key, recognized_project_id, sum(split_amount),
               count(*), %s, now(), now()
        from business_flow_projection_rows
        where {rollup_predicate}
        group by org_id, source_key, recognized_project_id
        """,
            rollup_params,
        )
    leaf_rows = await rebuild_flow_leaf_projection(
        cur,
        source_key=source_key,
        output_revision=output_revision,
        job=job,
    )
    if source_records is not None:
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            select distinct affected.recognized_project_id
            from (
              select projection.recognized_project_id
              from business_flow_projection_rows projection
              join scoped on scoped.source_key=projection.source_key
                and scoped.record_key=projection.record_key
              union all
              select leaf.recognized_project_id
              from business_flow_projection_leaf_rows leaf
              join scoped on scoped.source_key=leaf.source_key
                and scoped.record_key=leaf.record_key
              where leaf.is_leaf=true
            ) affected
            where coalesce(affected.recognized_project_id,'')<>''""",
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
    await cur.execute(
        """
        select
          (select count(*) from business_flow_projection_rows where output_revision=%s) as detail_rows,
          (select count(*) from business_flow_projection_rollups where output_revision=%s) as rollup_rows
        """,
        (output_revision, output_revision),
    )
    counts = dict(await cur.fetchone() or {})
    detail_rows = int(counts.get("detail_rows") or 0)
    rollup_rows = int(counts.get("rollup_rows") or 0)
    await cur.execute(
        """insert into business_projection_revisions(projection_key,revision,updated_at)
        values('flow',%s,now()) on conflict(projection_key) do update
        set revision=excluded.revision, updated_at=excluded.updated_at""",
        (output_revision,),
    )
    await cur.execute(
        """insert into business_flow_projection_outputs(
        output_revision,source_key,source_batch_id,detail_rows,rollup_rows,leaf_rows,created_at)
        values(%s,%s,%s,%s,%s,%s,now())""",
        (
            output_revision,
            source_key,
            str(job.get("source_batch_id") or ""),
            detail_rows,
            rollup_rows,
            leaf_rows,
        ),
    )
    return FlowProjectionResult(output_revision, detail_rows, rollup_rows, leaf_rows)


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
              'detail_rows',%s,'rollup_rows',%s,'leaf_rows',%s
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

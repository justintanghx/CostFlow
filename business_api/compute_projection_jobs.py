"""Explicit persisted-output registry for production PostgreSQL compute jobs."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from .ai_analysis_jobs import (
    APPLY_AI_COST_ANALYSIS_JOB_TYPE,
    ApplyAiCostAnalysisResult,
    apply_ai_cost_analysis,
)
from .auth import ScheduledSfhActorRevoked
from .authority_jobs import (
    CONTRACT_ROLLUP_JOB_TYPE,
    REPORT_SNAPSHOT_JOB_TYPE,
    SOURCE_FINGERPRINT_JOB_TYPE,
    ContractRollupResult,
    ReportSnapshotResult,
    SourceFingerprintResult,
    capture_cost_report_snapshot,
    fingerprint_source_rows,
    recalculate_contract_rollups,
)
from .change_events import (
    ORG_SCOPE_KEY,
    canonical_content_hash,
    projection_completion_event_id,
    projection_completion_payload,
)
from .cost_code_projection_jobs import (
    COST_CODE_SCAN_JOB_TYPE,
    CostCodeProjectionScanResult,
    scan_cost_code_projection_changes,
)
from .deferred_project_publication import (
    DEFERRED_PUBLICATION_MODE,
    MATERIALIZE_PROJECT_FACTS_JOB,
    deferred_publication_enabled,
    publication_request_scope,
)
from .flow_projection_jobs import (
    FLOW_JOB_TYPE,
    PROJECT_IDENTITY_POLICY,
    FlowProjectionResult,
    fail_flow_job,
    lock_running_flow_job,
    rebuild_flow_projection,
)
from .job_control import (
    ComputeJobCancelled,
    JobRuntimeControl,
    bind_job_runtime_control,
    checkpoint_job,
    reset_job_runtime_control,
)
from .models import ComputeJobRunItem, ComputeJobRunResponse
from .project_analysis_outputs import SCHEMA_VERSION as PROJECT_ANALYSIS_SCHEMA_VERSION
from .project_analysis_outputs import (
    MaterializedProjectFactsResult,
    materialize_project_facts,
    rebuild_project_analysis,
)
from .project_publication_inputs import ProjectPublicationInputsChanged
from .project_rollup_jobs import (
    COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
    PROJECT_ROLLUP_JOB_TYPE,
    ProjectRollupResult,
)
from .runtime_query_jobs import RuntimeTransferResult, publish_runtime_query
from .runtime_query_transfers import RUNTIME_TRANSFER_JOB
from .vendor_supplier_jobs import (
    SUPPLIER_ROLLUP_JOB_TYPE,
    VENDOR_RECOGNITION_SCHEMA_VERSION,
    VENDOR_RESOLUTION_JOB_TYPE,
    SupplierRollupResult,
    VendorResolutionResult,
    rebuild_vendor_resolution,
    recalculate_supplier_rollups,
    vendor_supplier_replay,
)

PROJECT_RESOLUTION_JOB_TYPE = "rebuild_project_resolution"
ProjectionResult = (
    FlowProjectionResult
    | ProjectRollupResult
    | VendorResolutionResult
    | SupplierRollupResult
    | SourceFingerprintResult
    | ContractRollupResult
    | ReportSnapshotResult
    | ApplyAiCostAnalysisResult
    | CostCodeProjectionScanResult
    | RuntimeTransferResult
    | MaterializedProjectFactsResult
)
ProjectionHandler = Callable[[Any, dict[str, Any]], Awaitable[ProjectionResult]]

# Terminal evidence takes this advisory lock exclusively before it creates
# receipt jobs. Shipping workers take the transaction-scoped shared form while
# claiming, so the terminal can own exact targets without stopping a process.
TERMINAL_JOB_RECEIPT_LOCK = 0x4346_4A52
REQUIRED_PROJECTION_BOOTSTRAP_LOCK = 0x4346_4250

_COMPUTE_JOB_DEPENDENCY_ORDER = (
    SOURCE_FINGERPRINT_JOB_TYPE,
    FLOW_JOB_TYPE,
    PROJECT_RESOLUTION_JOB_TYPE,
    VENDOR_RESOLUTION_JOB_TYPE,
    CONTRACT_ROLLUP_JOB_TYPE,
    SUPPLIER_ROLLUP_JOB_TYPE,
    COST_CODE_SCAN_JOB_TYPE,
    PROJECT_ROLLUP_JOB_TYPE,
    MATERIALIZE_PROJECT_FACTS_JOB,
    REPORT_SNAPSHOT_JOB_TYPE,
    APPLY_AI_COST_ANALYSIS_JOB_TYPE,
    RUNTIME_TRANSFER_JOB,
)


def compute_job_dependency_rank(job_type: str) -> int:
    """Order verified exact receipt jobs by the same dependencies as claims.

    Unknown receipt types must fail closed, not acquire the SQL fallback rank.
    This is ordering only; callers must retain identity and live authorization.
    """
    return _COMPUTE_JOB_DEPENDENCY_ORDER.index(job_type)


def _compute_job_dependency_order_sql(column: str) -> str:
    return (
        f"case {column} "
        + " ".join(
            f"when '{job_type}' then {index}"
            for index, job_type in enumerate(_COMPUTE_JOB_DEPENDENCY_ORDER, start=1)
        )
        + " else 100 end"
    )


def _coalesced_dependency_sql(*, require_success: bool, dependency_alias: str = "dependency") -> str:
    """Only transaction-coalesced duplicates may follow their retained job."""
    terminal = "and retained.status in ('succeeded','done')" if require_success else ""
    return f"""(
      {dependency_alias}.status='cancelled'
      and {dependency_alias}.cancel_requested_at is null
      and exists (
        select 1 from business_compute_jobs retained
        where retained.job_id={dependency_alias}.request_scope->>'_coalesced_into_job_id'
          and retained.job_id<>{dependency_alias}.job_id
          and retained.operation_id={dependency_alias}.operation_id
          and retained.job_type={dependency_alias}.job_type
          and retained.source_key is not distinct from {dependency_alias}.source_key
          and retained.source_batch_id is not distinct from {dependency_alias}.source_batch_id
          {terminal}
      )
    )"""


def _compute_worker_concurrency() -> int:
    """The 4 GB deployment has one shared budget, independent of user count."""
    return max(1, min(2, int(os.environ.get("BUSINESS_COMPUTE_CONCURRENCY", "2"))))


def _split_compensation_ready_sql(alias: str) -> str:
    """Native consumers also await exact compensations in another operation."""
    if not alias.isidentifier():
        raise ValueError("job SQL alias must be an identifier")
    return f"""({alias}.job_type not in ('rebuild_vendor_resolution','recalculate_supplier_rollups',
        'recalculate_contract_rollups','recalculate_project_rollups') or not exists (
      select 1 from business_compute_jobs compensation
      join business_compute_jobs original
        on original.job_id=compensation.request_scope->'split_compensation'->>'compensates_job_id'
      where original.operation_id={alias}.operation_id and original.job_type='rebuild_split_rows'
        and compensation.job_type='rebuild_split_rows'
        and jsonb_typeof(compensation.request_scope->'split_compensation')='object'
        and (compensation.status<>'succeeded' or compensation.cancel_requested_at is not null
          or not exists(select 1 from business_flow_projection_outputs output
            where output.output_revision=compensation.output_revision
              and compensation.output_revision>0
              and output.source_key=compensation.source_key
              and output.source_batch_id=compensation.source_batch_id))
    ))"""


def _compute_job_live_owner_sql(alias: str) -> str:
    """A terminal dependency leaves audit work, not a runnable live owner."""
    return f"""(
      ({alias}.status in ('leased','running') and
        ({alias}.lease_expires_at is null or {alias}.lease_expires_at>clock_timestamp()))
      or ({alias}.status in ('queued','failed','leased','running')
        and {alias}.attempts<{alias}.max_attempts and {alias}.cancel_requested_at is null
        and not exists(select 1 from business_compute_jobs dependency
          where dependency.operation_id={alias}.operation_id
            and {_compute_job_dependency_order_sql('dependency.job_type')}
              < {_compute_job_dependency_order_sql(alias + '.job_type')}
            and (dependency.status in ('dead','cancelled') or
              (dependency.attempts>=dependency.max_attempts and
                (dependency.status in ('queued','failed') or
                  (dependency.status in ('leased','running') and dependency.lease_expires_at<=clock_timestamp()))))
            and not {_coalesced_dependency_sql(require_success=False)}))
    )"""


def _compute_job_global_scope_sql(alias: str) -> str:
    """Only legacy empty scopes imply global; v2 carries an explicit reason."""
    if not alias.isidentifier():
        raise ValueError("job SQL alias must be an identifier")
    return f"""(case when {alias}.request_scope->'scope_version'='2'::jsonb
      then {alias}.request_scope->>'scope_kind'='global'
      else {alias}.project_ids='[]'::jsonb end)"""


def _compute_job_scopes_overlap_sql(left: str, right: str) -> str:
    """Preserve old admission semantics and compare explicit v2 write sets."""
    # A complete Ramp form and a native approval page can both carry thousands
    # of exact (source_key, record_key) pairs. Intersect those sets once instead
    # of decompressing and walking the other JSON array for every single key.
    return f"""(
      {_compute_job_global_scope_sql(left)} or {_compute_job_global_scope_sql(right)}
      or exists(select 1 from jsonb_array_elements_text({left}.project_ids) project
                where {right}.project_ids ? project)
      or (case when jsonb_array_length(coalesce({right}.request_scope->'source_records','[]'::jsonb))=0
          then false
          when {left}.request_scope->'scope_version'='2'::jsonb
           and {right}.request_scope->'scope_version'='2'::jsonb
          then exists(
            select record->'source_key',record->'record_key'
              from jsonb_array_elements({left}.request_scope->'source_records') record
            intersect
            select record->'source_key',record->'record_key'
              from jsonb_array_elements({right}.request_scope->'source_records') record)
          else exists(select 1
                from jsonb_array_elements(coalesce({left}.request_scope->'source_records','[]'::jsonb)) record
                where coalesce({right}.request_scope->'source_records','[]'::jsonb) @> jsonb_build_array(record)) end)
    )"""


def _project_publication_inputs_ready_sql(publisher: str) -> str:
    """Whole-project facts need later operations' inputs in the same scope too."""
    return f"""({publisher}.job_type not in ('recalculate_project_rollups','materialize_project_facts') or not exists (
      select 1 from business_compute_jobs publication_input
      where publication_input.job_type in ('fingerprint_source_rows','rebuild_split_rows',
        'rebuild_project_resolution','rebuild_vendor_resolution','recalculate_supplier_rollups',
        'recalculate_contract_rollups','scan_cost_code_projection_changes','recalculate_project_rollups')
        and (publication_input.job_type<>'recalculate_project_rollups'
          or {publisher}.job_type='materialize_project_facts')
        and publication_input.cancel_requested_at is null
        and {_compute_job_live_owner_sql('publication_input')}
        and ({_compute_job_scopes_overlap_sql("publication_input", publisher)}
          -- A native page can introduce any project before its first split.
          -- Even disjoint record keys are no proof of disjoint financial
          -- scopes until then. Wait at admission and again before publishing.
          or (publication_input.project_ids='[]'::jsonb
            and publication_input.request_scope->>'scope_kind'='records'
            and jsonb_array_length(publication_input.request_scope->'source_records')>0
            and (({publisher}.request_scope->'bootstrap'='true'::jsonb
                  and jsonb_array_length({publisher}.project_ids)>1)
              or ({publisher}.request_scope->>'scope_kind'='records'
                  and (({publisher}.request_scope->'source_contract_followup_v1'='true'::jsonb
                        and publication_input.job_type in ('fingerprint_source_rows','rebuild_split_rows',
                                                           'rebuild_project_resolution'))
                    or (publication_input.job_type in ('fingerprint_source_rows','rebuild_split_rows',
                                                        'rebuild_project_resolution','rebuild_vendor_resolution')
                        and exists (select 1 from jsonb_array_elements({publisher}.request_scope->'source_records') src
                                    where src->>'source_key' in ('payment_lark','speed_lark'))))))))
    ))"""


async def _project_publication_inputs_ready(cur: Any, job: Mapping[str, Any]) -> bool:
    from psycopg.types.json import Jsonb

    from .dependency_scopes import ScopeGuard

    # The acquired dependency guard may have expanded the persisted project
    # scope through shared records/ledgers. Recheck that actual scope, not only
    # the row that was visible to the earlier admission transaction.
    guard = job.get("_dependency_guard")
    if isinstance(guard, ScopeGuard):
        financial_projects = (guard.scope.project_ids if guard.scope.write_project_ids is None
                              else guard.scope.write_project_ids)
        projects = [] if guard.scope.global_write else list(financial_projects)
    else:
        projects = job.get("project_ids") or []
    request_scope = dict(job.get("request_scope") or {})
    if isinstance(guard, ScopeGuard):
        request_scope["source_records"] = [
            {"source_key": source, "record_key": record} for source, record in guard.scope.source_records]
    await cur.execute(
        f"select {_project_publication_inputs_ready_sql('publisher')} as publication_inputs_ready "
        "from (select %s::text as job_type,%s::jsonb as project_ids,%s::jsonb as request_scope) publisher",
        (job["job_type"], Jsonb(projects), Jsonb(request_scope)),
    )
    return bool((await cur.fetchone())["publication_inputs_ready"])


async def _defer_project_publication(cur: Any, job: Mapping[str, Any]) -> bool:
    """Return only this owned, uncancelled input wait to its existing queue."""
    await cur.execute(
        "update business_compute_jobs set status='queued',attempts=attempts-1,"
        "started_at=case when attempts=1 then null else started_at end,finished_at=null,"
        "lease_owner=null,lease_token=null,lease_expires_at=null,last_error=null,"
        "heartbeat_at=clock_timestamp(),progress_stage='queued',progress_current=0,"
        "progress_total=4,progress_updated_at=clock_timestamp(), "
        "not_before=case when job_type in ('recalculate_contract_rollups','rebuild_vendor_resolution','recalculate_supplier_rollups') "
        "then clock_timestamp()+interval '5 seconds' "
        "else not_before end "
        "where job_id=%s and (job_type in ('recalculate_project_rollups','materialize_project_facts') "
        "or job_type='recalculate_supplier_rollups' or (job_type='rebuild_vendor_resolution' and request_scope ? 'source_records') "
        "or (job_type='recalculate_contract_rollups' and request_scope->>'source_contract_attribution_stage'='true' "
        "and request_scope->>'scope_kind'='records')) and status='running' "
        "and lease_token=%s and attempts=%s and attempts>0 and cancel_requested_at is null "
        "and lease_expires_at>clock_timestamp()",
        (str(job["job_id"]), str(job.get("lease_token") or ""), int(job.get("attempts") or 0)),
    )
    return cur.rowcount == 1


async def _run_deferred_publication_handler(cur, job, handler, *, require_authorized=None):
    """Keep costly RR preparation outside all domain locks, then seal freshly."""
    from .project_analysis_outputs import prepare_deferred_publication
    from .project_publication_inputs import lock_project_publication_snapshot

    # Only the optional replay SELECT precedes this branch. Running/lease
    # state is already committed and cancellation uses another connection.
    await cur.connection.rollback()
    job.pop("_dependency_guard", None)
    await cur.execute("set transaction isolation level repeatable read read only")
    prepared = await prepare_deferred_publication(cur, job)
    await cur.connection.rollback()
    job["_deferred_prepared"] = prepared
    await lock_project_publication_snapshot(cur, job, snapshot=prepared.snapshot)
    if not await _project_publication_inputs_ready(cur, job):
        raise ProjectPublicationInputsChanged("project publication awaits newly queued inputs")
    await lock_running_flow_job(cur, job)
    if require_authorized is not None:
        await require_authorized(cur, job)
    return await handler(cur, job)


def _projection_change_event_scopes(job: Mapping[str, Any]) -> tuple[str, ...]:
    cache_scopes = {
        str(scope or "").strip()
        for scope in _json_list_value(job.get("cache_scopes"))
        if str(scope or "").strip()
    }
    if cache_scopes.intersection({"global", "source", "vendor"}):
        return (ORG_SCOPE_KEY,)
    project_ids = tuple(
        dict.fromkeys(
            str(project_id or "").strip()
            for project_id in _json_list_value(job.get("project_ids"))
            if str(project_id or "").strip()
        )
    )
    return project_ids or (ORG_SCOPE_KEY,)


def _projection_event_replay_matches(
    row: Mapping[str, Any] | None,
    *,
    event_id: str,
    expected: Mapping[str, Any],
) -> bool:
    if not isinstance(row, Mapping):
        return False
    authoritative = row.get("authoritative_result")
    if isinstance(authoritative, str):
        try:
            authoritative = json.loads(authoritative or "{}")
        except (TypeError, ValueError):
            return False
    expected_actor_id = str(row.get("expected_actor_id") or "").strip()
    if not expected_actor_id:
        return False
    actual = {
        "org_id": str(row.get("org_id") or ""),
        "scope_key": str(row.get("scope_key") or ""),
        "audit_id": str(row.get("audit_id") or ""),
        "operation_id": str(row.get("operation_id") or ""),
        "diagnostics_id": str(row.get("diagnostics_id") or ""),
        "operation": str(row.get("operation") or ""),
        "entity_type": str(row.get("entity_type") or ""),
        "entity_id": str(row.get("entity_id") or ""),
        "field_key": str(row.get("field_key") or ""),
        "revision_scope": str(row.get("revision_scope") or ""),
        "revision": int(row.get("revision") or 0),
        "authoritative_result": authoritative,
        "content_hash": str(row.get("content_hash") or ""),
        "is_deleted": bool(row.get("is_deleted")),
    }
    return (
        str(row.get("event_id") or "") == event_id
        and actual == dict(expected)
        and str(row.get("actor_id") or "") == expected_actor_id
        and str(row.get("actor_display_name") or "") == expected_actor_id
    )


async def _append_projection_change_events(
    cur: Any,
    *,
    job: dict[str, Any],
    result: ProjectionResult,
) -> None:
    """Publish one atomic invalidation per affected authority scope."""

    job_type = str(job.get("job_type") or "").strip()
    if (
        job_type in {APPLY_AI_COST_ANALYSIS_JOB_TYPE, RUNTIME_TRANSFER_JOB}
        or result.output_revision <= 0
        or (isinstance(result, MaterializedProjectFactsResult) and result.superseded)
        or (
            isinstance(result, CostCodeProjectionScanResult)
            and result.changed_records == 0
        )
    ):
        # AI apply persists its own row-level events. A zero-revision scan did
        # not publish a new projection and therefore has nothing to invalidate.
        # A cost-code scan can also return an existing positive revision when it
        # is superseded or finds no changes; that is not a new publication.
        return

    from psycopg.types.json import Jsonb

    job_id = str(job.get("job_id") or "").strip()
    if not job_id:
        raise RuntimeError("projection change event requires a job id")
    authoritative = projection_completion_payload(
        job,
        output_revision=int(result.output_revision),
    )
    content_hash = canonical_content_hash(authoritative)
    original_audit_id = str(job.get("audit_id") or "").strip()
    operation_id = str(job.get("operation_id") or "").strip()
    diagnostics_id = str(job.get("diagnostics_id") or "").strip()
    for scope_key in _projection_change_event_scopes(job):
        event_id = projection_completion_event_id(
            job_id=job_id,
            output_revision=int(result.output_revision),
            scope_key=scope_key,
        )
        synthetic_audit_id = f"job:{job_id}:{scope_key}"
        expected = {
            "org_id": "local",
            "scope_key": scope_key,
            "audit_id": synthetic_audit_id,
            "operation_id": operation_id,
            "diagnostics_id": diagnostics_id,
            "operation": "projection_job_completed",
            "entity_type": "compute_job",
            "entity_id": job_id,
            "field_key": job_type,
            "revision_scope": "collection",
            "revision": int(result.output_revision),
            "authoritative_result": authoritative,
            "content_hash": content_hash,
            "is_deleted": False,
        }
        await cur.execute(
            """
            with actor as (
              select coalesce(max(user_id), 'system') as actor_id
              from business_mutations
              where audit_id=%s
            ),
            inserted as (
              insert into business_change_events(
                event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,
                operation,entity_type,entity_id,field_key,revision_scope,revision,
                actor_id,actor_display_name,authoritative_result,content_hash,is_deleted
              )
              select
                %s,'local',%s,%s,%s,%s,
                'projection_job_completed','compute_job',%s,%s,'collection',%s,
                actor.actor_id,actor.actor_id,%s,%s,false
              from actor
              on conflict(event_id) do nothing
              returning event_sequence
            )
            select event_sequence,
                   pg_notify(
                     'costflow_business_events',
                     event_sequence::text
                   ) as notified
            from inserted
            """,
            (
                original_audit_id,
                event_id,
                scope_key,
                synthetic_audit_id,
                operation_id,
                diagnostics_id,
                job_id,
                job_type,
                int(result.output_revision),
                Jsonb(authoritative),
                content_hash,
            ),
        )
        inserted = await cur.fetchone()
        if inserted is not None:
            continue
        await cur.execute(
            """
            select event_id,org_id,scope_key,audit_id,operation_id,
                   diagnostics_id,operation,entity_type,entity_id,field_key,
                   revision_scope,revision,actor_id,actor_display_name,
                   authoritative_result,content_hash,is_deleted,
                   (
                     select coalesce(max(user_id), 'system')
                     from business_mutations
                     where audit_id=%s
                   ) as expected_actor_id
            from business_change_events
            where event_id=%s
            """,
            (original_audit_id, event_id),
        )
        existing = await cur.fetchone()
        if not _projection_event_replay_matches(
            existing,
            event_id=event_id,
            expected=expected,
        ):
            raise RuntimeError("projection change event replay mismatch")


async def _monitor_compute_job_cancellation(
    control: JobRuntimeControl,
    job: dict[str, Any],
    observed: asyncio.Event,
    stop_requested: asyncio.Event,
) -> None:
    """Observe durable requests every 50 ms without coupling projection workers."""
    loop = asyncio.get_running_loop()
    next_observation = loop.time()
    while not observed.is_set() and not stop_requested.is_set():
        if await control.observe_cancellation(job):
            observed.set()
            return
        next_observation += 0.05
        remaining = next_observation - loop.time()
        if remaining <= 0:
            # One fresh observation is enough after a delayed query or CPU
            # stall; missed heartbeat ticks carry no additional cancellation.
            next_observation = loop.time()
            continue
        try:
            await asyncio.wait_for(stop_requested.wait(), timeout=remaining)
        except TimeoutError:
            pass


async def _stop_cancellation_monitor(
    task: asyncio.Task[None] | None,
    *,
    stop_requested: asyncio.Event,
    suppress_errors: bool = False,
) -> None:
    if task is None:
        return
    stop_requested.set()
    done, _pending = await asyncio.wait({task}, timeout=1.0)
    if task not in done:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return
        except Exception:
            if not suppress_errors:
                raise
        return
    try:
        await task
    except Exception:
        if not suppress_errors:
            raise

PERSISTED_OUTPUT_HANDLERS: dict[str, ProjectionHandler] = {
    MATERIALIZE_PROJECT_FACTS_JOB: materialize_project_facts,
    RUNTIME_TRANSFER_JOB: publish_runtime_query,
    SOURCE_FINGERPRINT_JOB_TYPE: fingerprint_source_rows,
    FLOW_JOB_TYPE: rebuild_flow_projection,
    PROJECT_RESOLUTION_JOB_TYPE: rebuild_flow_projection,
    VENDOR_RESOLUTION_JOB_TYPE: rebuild_vendor_resolution,
    PROJECT_ROLLUP_JOB_TYPE: rebuild_project_analysis,
    SUPPLIER_ROLLUP_JOB_TYPE: recalculate_supplier_rollups,
    CONTRACT_ROLLUP_JOB_TYPE: recalculate_contract_rollups,
    REPORT_SNAPSHOT_JOB_TYPE: capture_cost_report_snapshot,
    APPLY_AI_COST_ANALYSIS_JOB_TYPE: apply_ai_cost_analysis,
    COST_CODE_SCAN_JOB_TYPE: scan_cost_code_projection_changes,
}


def _projection_bootstrap_recheck_due(
    *,
    checked_since_work: bool,
    next_check: float,
    now: float | None = None,
) -> bool:
    """Keep deferred repairs reachable when another worker owns active work."""

    current = time.monotonic() if now is None else float(now)
    return not checked_since_work or current >= float(next_check)


# A contract correction publishes a FLOW revision without re-running project
# recognition. A scalar edit does the same for a single user-modified leaf.
# They may inherit only a proven, full policy run, never a scoped refresh or
# a different policy. Compare distinct revisions, not every fee to every job.
_STALE_PROJECT_POLICY_SQL = """
exists (
  with producers as materialized (
    select j.output_revision, j.output_detail->>'project_identity_policy'=%s as matches,
      j.job_type='rebuild_project_resolution' and j.source_key='' and j.source_batch_id=''
      and j.project_ids='[]'::jsonb and not (j.request_scope ? 'source_records') as full_run
    from business_compute_jobs j
    where j.status in ('succeeded','done') and j.cancel_requested_at is null
      and j.request_scope->'source_records' is distinct from '[]'::jsonb
      and (j.job_type in ('rebuild_split_rows','rebuild_project_resolution')
        or (j.job_type='scan_cost_code_projection_changes'
            and j.output_detail->>'superseded'='false'
            and j.output_detail->>'changed_records' ~ '^[1-9][0-9]*$'))
  ), baseline as (
    select max(p.output_revision) as revision from producers p
    join business_flow_projection_outputs o using(output_revision)
    where p.matches and p.full_run and o.source_key='' and o.source_batch_id=''
      and p.output_revision>coalesce((select max(output_revision) from producers where matches is not true),0)
  ), generations as (
    select l.output_revision, count(*)=1 and bool_and(l.is_user_modified) as scalar_edit,
      min(l.source_key) as source_key, min(l.source_batch_id) as source_batch_id
    from business_flow_projection_leaf_rows l
    where l.org_id='local' and l.is_leaf group by l.output_revision
  )
  select 1 from generations g
  where not exists (select 1 from producers p where p.output_revision=g.output_revision and p.matches)
    and not exists (
      select 1 from baseline b join business_flow_projection_outputs o on o.output_revision>b.revision
      where o.output_revision=g.output_revision and (
        (g.scalar_edit and o.detail_rows=1 and o.leaf_rows=1
           and g.source_key=o.source_key and g.source_batch_id=o.source_batch_id)
        or (o.source_key='' and o.source_batch_id='' and exists (
          select 1 from business_contract_rollup_outputs c
          join business_compute_jobs j on j.job_id=c.job_id and j.output_revision=c.output_revision
          where j.job_type='recalculate_contract_rollups' and j.status='succeeded' and j.cancel_requested_at is null
            and (j.output_detail#>>'{source_contract_attribution,flow_successor_revision}'=o.output_revision::text
              or (not (j.output_detail ? 'source_contract_attribution') and c.created_at=o.created_at
                  and c.xmin=o.xmin and c.xmin::text not in ('0','1','2')))
        ))
      )
    )
)
"""


async def _queue_invalidated_supplier_inputs(cur, records, input_versions, global_job_types, *,
                                             concurrent=False, standalone_splits=()):
    from .read_models import ReadModelUnavailable
    from .source_import_changes import supports_resolved_source_scope

    by_source = {}
    for row in records:
        by_source.setdefault(row["source_key"], []).append(row["record_key"])
    for source, keys in by_source.items():
        if not await supports_resolved_source_scope(cur, org_id="local", source_key=source, record_keys=keys):
            if standalone_splits:
                # Older fiscal baselines still need the normal global recovery.
                return None
            if concurrent:
                return ()
            raise ReadModelUnavailable("invalidated vendor inputs require current scoped financial baselines")
    if not records:
        return ()
    from .dependency_scopes import _expand_scope

    scope = await _expand_scope(cur, records=[(r["source_key"], r["record_key"]) for r in records],
                                expand_ledgers=True, ramp="ramp" in by_source)
    input_keys = {"global", *scope.keys}
    target_inputs = {"vendor_input_repair": records, "policy": VENDOR_RECOGNITION_SCHEMA_VERSION,
                     "inputs": [(k, v) for k, v in input_versions if k in input_keys]}
    if standalone_splits:
        # Distinct successful split requests can share an import manifest.
        # Rechecking the same split must still consume only one repair budget.
        target_inputs["standalone_splits"] = standalone_splits
    target = canonical_content_hash(target_inputs)
    return await _enqueue_projection_bootstrap(cur, repair_sources=[], global_job_types=global_job_types,
        project_ids=[], policy_upgrade=False, target=target, targets=[target], scoped=True,
        financial_targets={}, vendor_repair_scope={"scope_version": 2, "scope_kind": "records",
            "global_reason": None, "source_records": records, "write_project_ids": [],
            "comparison_project_ids": list(scope.project_ids), "financial_scope_pending": True,
            "vendor_input_repair": True})


async def _recover_unclaimed_supplier_inputs(cur):
    """A newly supplemented supplier can invalidate payees outside the importing page."""
    from .recovery_inputs import capture_recovery_inputs

    if not deferred_publication_enabled():
        return ()
    await cur.execute("""select exists(select 1 from business_vendor_resolution_rows
        where org_id='local' and recognition_schema_version='') as invalidated""")
    if not (await cur.fetchone())["invalidated"]:
        return ()
    # Serialize with the ordinary bootstrap and the dependency input snapshot.
    # Never steal another import's work or treat a policy migration as a name change.
    await cur.execute("select pg_try_advisory_xact_lock(%s) and "
                      "pg_try_advisory_xact_lock(hashtextextended('costflow-dependency:local:gate',0)) as acquired",
                      (REQUIRED_PROJECTION_BOOTSTRAP_LOCK,))
    if not (await cur.fetchone())["acquired"]:
        return ()
    await cur.execute(f"""with waiting as materialized (
        select j.request_scope, j.source_key from business_compute_jobs j
        where j.job_type='rebuild_vendor_resolution' and {_compute_job_live_owner_sql('j')}
      ), covered as materialized (
        select r->>'source_key' source_key,r->>'record_key' record_key from waiting
        cross join lateral jsonb_array_elements(request_scope->'source_records') r
      )
      select v.source_key,v.record_key from business_vendor_resolution_rows v
      join source_transactions s using(org_id,source_key,record_key)
      where v.org_id='local' and v.recognition_schema_version='' and coalesce(s.is_deleted,0)=0
        and v.source_batch_id is not distinct from s.source_batch_id
        and not exists(select 1 from waiting where coalesce(request_scope->'source_records','[]')='[]'
            and source_key in ('',v.source_key))
        and not exists(select 1 from covered c where (v.source_key,v.record_key)=(c.source_key,c.record_key))
        and exists(select 1 from business_vendor_resolution_rows where org_id='local' and recognition_schema_version=%s)
        and not exists(select 1 from business_vendor_resolution_rows where org_id='local'
            and recognition_schema_version not in ('',%s))
        and (select bool_and(l.source_batch_id is not distinct from s.source_batch_id)
                     and max(l.output_revision)=v.flow_output_revision
             from business_flow_projection_leaf_rows l
             where (l.org_id,l.source_key,l.record_key)=(v.org_id,v.source_key,v.record_key) and l.is_leaf)
      order by v.source_key,v.record_key""", (VENDOR_RECOGNITION_SCHEMA_VERSION, VENDOR_RECOGNITION_SCHEMA_VERSION))
    records = [dict(row) for row in await cur.fetchall()]
    if not records:
        return ()
    return await _queue_invalidated_supplier_inputs(cur, records, await capture_recovery_inputs(cur),
        [VENDOR_RESOLUTION_JOB_TYPE, SUPPLIER_ROLLUP_JOB_TYPE, PROJECT_ROLLUP_JOB_TYPE], concurrent=True)


async def ensure_required_projection_bootstrap_jobs(cur: Any) -> tuple[str, ...]:
    """Queue a complete repair chain for missing or inconsistent projections.

    Existing databases can predate one or more derived outputs, or contain a
    manifest whose row/batch identity no longer matches its persisted rows.
    The worker repairs the same source and organization-wide coverage contract
    used by authoritative reads; it must not merely notice that *some* output
    row exists.  A transaction advisory lock plus active-job deferral keeps
    concurrent worker starts from producing competing repair chains.
    """
    from collections import Counter

    from psycopg.types.json import Jsonb

    from costflow.services.project_facts import SCHEMA_VERSION as PROJECT_FACTS_SCHEMA_VERSION
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

    from .dependency_scopes import candidate_directory_hash
    from .empty_flow_coverage import proven_empty_sources
    from .project_analysis_outputs import PROJECT_ANALYSIS_VIEWS, _build_with_transaction_reader
    from .recovery_inputs import capture_recovery_inputs, recovery_target
    from .supplier_retirement import ensure_supplier_retirement

    await ensure_supplier_retirement(cur)
    await cur.execute(
        "select pg_advisory_xact_lock(%s)",
        (REQUIRED_PROJECTION_BOOTSTRAP_LOCK,),
    )
    # Finish already-doomed historical jobs through the existing audit-preserving
    # transition before a successor captures terminal coverage (also for callers
    # that later drain only the newly returned target jobs).
    await _dead_letter_expired_compute_jobs(cur)
    input_versions = await capture_recovery_inputs(cur)
    directory_hash = await candidate_directory_hash(cur)
    # A current, successful publication may contain zero leaves after the
    # user deletes the last leaf. Reuse the reader's complete input proof;
    # a tombstone or a different source's proof cannot cover a missing row.
    empty_sources = await _build_with_transaction_reader(cur, lambda fetchall:
        proven_empty_sources(fetchall, org_id="local"))
    empty_counts = Counter(source_key for source_key, _record_key in empty_sources)
    await cur.execute(
        """
        with proven_empty as (
          select key as source_key,value::bigint as row_count
          from jsonb_each_text(%s::jsonb)
        ), source_state as (
          select manifest.source_key,manifest.source_batch_id,manifest.row_count,
            coalesce((select row_count from proven_empty empty
              where empty.source_key=manifest.source_key),0) as empty_source_count,
            (select count(*) from source_transactions source
             where source.org_id='local'
               and source.source_key=manifest.source_key
               and coalesce(source.is_deleted,0)=0) as active_row_count,
            (select count(*) from business_source_fingerprint_rows fingerprint
             where fingerprint.org_id='local'
               and fingerprint.source_key=manifest.source_key) as fingerprint_row_count,
            (select count(distinct flow.record_key)
             from business_flow_projection_leaf_rows flow
             where flow.org_id='local'
               and flow.source_key=manifest.source_key
               and flow.is_leaf=true) as flow_row_count,
            (select output.source_batch_id
             from business_source_fingerprint_outputs output
             where output.source_key=manifest.source_key
             order by output.created_at desc,output.output_revision desc limit 1)
               as fingerprint_batch_id,
            (select output.source_batch_id
             from business_flow_projection_outputs output
             where output.source_key=manifest.source_key
             order by output.created_at desc,output.output_revision desc limit 1)
               as flow_batch_id,
            (select count(*) from source_transactions source
             where source.org_id='local'
               and source.source_key=manifest.source_key
               and coalesce(source.is_deleted,0)=0
               and not exists (
                 select 1 from business_source_fingerprint_rows fingerprint
                 where fingerprint.org_id='local'
                   and fingerprint.source_key=source.source_key
                   and fingerprint.record_key=source.record_key
               )) as fingerprint_missing_count,
            (select count(*) from source_transactions source
             where source.org_id='local'
               and source.source_key=manifest.source_key
               and coalesce(source.is_deleted,0)=0
               and not exists (
                 select 1 from business_flow_projection_leaf_rows flow
                 where flow.org_id=source.org_id
                   and flow.source_key=source.source_key
                   and flow.record_key=source.record_key
                   and flow.is_leaf=true
               )) as flow_missing_count,
            (select count(distinct flow.record_key)
             from business_flow_projection_leaf_rows flow
             where flow.org_id='local'
               and flow.source_key=manifest.source_key
               and flow.is_leaf=true
               and not exists (
                 select 1 from source_transactions source
                 where source.org_id=flow.org_id
                   and source.source_key=flow.source_key
                   and source.record_key=flow.record_key
                   and coalesce(source.is_deleted,0)=0
               )) as flow_extra_count,
            (select count(distinct flow.record_key)
             from business_flow_projection_leaf_rows flow
             join source_transactions source
               on source.org_id=flow.org_id
              and source.source_key=flow.source_key
              and source.record_key=flow.record_key
              and coalesce(source.is_deleted,0)=0
             where flow.org_id='local'
               and flow.source_key=manifest.source_key
               and flow.is_leaf=true
               and flow.source_batch_id is distinct from source.source_batch_id
            ) as flow_stale_count
          from business_source_snapshot_manifests manifest
        )
        select source_key,source_batch_id,row_count
        from source_state state
        where (
             active_row_count<>row_count
          or fingerprint_row_count<>row_count
          or flow_row_count+empty_source_count<>row_count
          or fingerprint_batch_id is distinct from source_batch_id
          or flow_batch_id is distinct from source_batch_id
          or fingerprint_missing_count<>0
          or flow_missing_count<>empty_source_count
          or flow_extra_count<>0
          or flow_stale_count<>0
        )
        order by source_key
        """,
        (Jsonb(dict(empty_counts)),),
    )
    repair_sources = [dict(row) for row in await cur.fetchall()]
    foundational_types = (
        SOURCE_FINGERPRINT_JOB_TYPE,
        FLOW_JOB_TYPE,
        PROJECT_RESOLUTION_JOB_TYPE,
        VENDOR_RESOLUTION_JOB_TYPE,
        SUPPLIER_ROLLUP_JOB_TYPE,
        CONTRACT_ROLLUP_JOB_TYPE,
        PROJECT_ROLLUP_JOB_TYPE,
    )
    deferred = deferred_publication_enabled()
    from .project_grouping import cost_project_directory_sql

    unsealed_inputs_sql = ("""(select count(*) from cost_projects project
      left join business_project_financial_snapshot_read snapshot on snapshot.org_id=project.org_id
        and snapshot.project_id=project.project_id and snapshot.output_revision=revisions.project_revision
      where project.org_id='local' and coalesce(project.is_deleted,0)=0 and
        (snapshot.input_proof is null or snapshot.input_hash is null
         or snapshot.input_hash !~ '^[0-9a-f]{64}$'
         or coalesce(snapshot.input_proof->>'schema_version','') not in ('1','2')
         or snapshot.input_proof->>'org_id' is distinct from project.org_id
         or snapshot.input_proof->>'project_id' is distinct from project.project_id))""" if deferred else "0")
    await cur.execute(
        """
        with cost_projects as materialized (select * from __COST_PROJECT_DIRECTORY__ p where p.org_id='local'),
        revisions as (
          select
            coalesce(max(revision) filter (where projection_key='vendor_resolution'),0)
              as vendor_revision,
            coalesce(max(revision) filter (where projection_key='supplier_rollup'),0)
              as supplier_revision,
            coalesce(max(revision) filter (where projection_key='project_rollup'),0)
              as project_revision
          from business_projection_revisions
        ), coverage as (
          select
            %s::bigint as empty_source_count,
            (select count(*) from source_transactions source
             where source.org_id='local' and coalesce(source.is_deleted,0)=0)
              as active_source_count,
            (select count(distinct (leaf.source_key,leaf.record_key))
             from business_flow_projection_leaf_rows leaf
             join source_transactions source
               on source.org_id=leaf.org_id
              and source.source_key=leaf.source_key
              and source.record_key=leaf.record_key
              and coalesce(source.is_deleted,0)=0
             where leaf.org_id='local' and leaf.is_leaf=true) as active_leaf_count,
            (select count(*) from source_transactions source
             where source.org_id='local' and coalesce(source.is_deleted,0)=0
               and not exists (
                 select 1 from business_flow_projection_leaf_rows leaf
                 where leaf.org_id=source.org_id
                   and leaf.source_key=source.source_key
                   and leaf.record_key=source.record_key
                   and leaf.is_leaf=true
               )) as leaf_missing_count,
            (select count(distinct (leaf.source_key,leaf.record_key))
             from business_flow_projection_leaf_rows leaf
             where leaf.org_id='local' and leaf.is_leaf=true
               and not exists (
                 select 1 from source_transactions source
                 where source.org_id=leaf.org_id
                   and source.source_key=leaf.source_key
                   and source.record_key=leaf.record_key
                   and coalesce(source.is_deleted,0)=0
               )) as leaf_extra_count,
            (select count(distinct (leaf.source_key,leaf.record_key))
             from business_flow_projection_leaf_rows leaf
             join source_transactions source
               on source.org_id=leaf.org_id
              and source.source_key=leaf.source_key
              and source.record_key=leaf.record_key
              and coalesce(source.is_deleted,0)=0
             where leaf.org_id='local' and leaf.is_leaf=true
               and leaf.source_batch_id is distinct from source.source_batch_id)
              as leaf_stale_count,
            (select count(*) from business_vendor_resolution_rows
             where org_id='local') as vendor_row_count,
            (select count(distinct (resolution.source_key,resolution.record_key))
             from business_vendor_resolution_rows resolution
             join business_flow_projection_leaf_rows leaf
               on leaf.org_id=resolution.org_id
              and leaf.source_key=resolution.source_key
              and leaf.record_key=resolution.record_key
              and leaf.is_leaf=true
             join source_transactions source
               on source.source_key=leaf.source_key
              and source.record_key=leaf.record_key
              and coalesce(source.is_deleted,0)=0
             where resolution.org_id='local'
               and resolution.source_batch_id is not distinct from source.source_batch_id
               and resolution.flow_output_revision=leaf.output_revision
               and resolution.effective_match_key is not null
               and resolution.recognition_schema_version=%s) as current_vendor_count,
            (select count(*) from business_supplier_rollup_rows
             where org_id='local') as supplier_row_count,
            (select count(*) from business_project_financial_current_read
             where org_id='local') as project_row_count,
            (select count(*) from business_project_financial_current_read current_financial
             join cost_projects project using(org_id,project_id)
             where current_financial.org_id='local'
               and coalesce(current_financial.values->>'financial_by_cost_code_schema_version','')<>%s)
              as project_financial_schema_mismatch_count,
            __PROJECT_INPUTS_UNSEALED__ as project_inputs_unsealed_count,
            (select count(*) from business_project_analysis_heads head
             join cost_projects project using(org_id,project_id)
             where head.org_id='local' and coalesce(project.is_deleted,0)=0
               and head.manifest->>'candidate_inputs_hash' is distinct from %s)
              as candidate_directory_stale_count,
            (select count(*) from cost_projects project
             left join business_project_analysis_heads head
               on head.org_id=project.org_id and head.project_id=project.project_id
             where project.org_id='local' and coalesce(project.is_deleted,0)=0
               and (head.schema_version is distinct from %s
                 or head.manifest->'views' is distinct from %s::jsonb
                 or not exists (
                   select 1 from business_project_runtime_snapshots snapshot
                   where snapshot.org_id=head.org_id and snapshot.project_id=head.project_id
                     and snapshot.revision=head.revision and snapshot.view_key='project_facts'
                     and snapshot.contract_version=%s
                     and snapshot.content_hash=head.manifest#>>'{facts,content_hash}'
                     and snapshot.content_hash ~ '^[0-9a-f]{64}$'
                     and octet_length(snapshot.payload_gzip)>0
                     and snapshot.manifest->>'schema_version'=%s
                     and snapshot.manifest->>'projection_revision'=head.revision::text
                     and snapshot.manifest->>'state'='ready'
                     and snapshot.manifest->>'total_count' ~ '^(0|[1-9][0-9]*)$'
                     and snapshot.manifest->'total_count'=head.manifest#>'{facts,row_count}'
                 ))) as project_analysis_missing_count,
            (select count(*) from business_contract_rollup_rows
             where org_id='local') as contract_row_count,
            revisions.*,
            (select output_revision from business_vendor_resolution_outputs
             order by created_at desc,output_revision desc limit 1) as vendor_output_revision,
            (select row_count from business_vendor_resolution_outputs
             order by created_at desc,output_revision desc limit 1) as vendor_output_rows,
            (select output_revision from business_supplier_rollup_outputs
             order by created_at desc,output_revision desc limit 1) as supplier_output_revision,
            (select vendor_resolution_revision from business_supplier_rollup_outputs
             order by created_at desc,output_revision desc limit 1) as supplier_vendor_revision,
            (select row_count from business_supplier_rollup_outputs
             order by created_at desc,output_revision desc limit 1) as supplier_output_rows,
            (select output_revision from business_project_rollup_outputs
             order by created_at desc,output_revision desc limit 1) as project_output_revision,
            (select row_count from business_project_rollup_outputs
             order by created_at desc,output_revision desc limit 1) as project_output_rows,
            (select row_count from business_contract_rollup_outputs
             where project_ids='[]'::jsonb
             order by created_at desc,output_revision desc limit 1) as contract_output_rows
          from revisions
        )
        select candidate_directory_stale_count,
          vendor_output_revision is null as vendor_unpublished,
          active_leaf_count>0 and __STALE_PROJECT_POLICY__ as project_policy_stale,
          (project_analysis_missing_count>0
            and project_revision is not distinct from project_output_revision
            and project_row_count is not distinct from project_output_rows
            and project_financial_schema_mismatch_count=0) as project_bundle_integrity_only,
          exists(
            select 1 from business_compute_jobs job
            where job.job_type=any(%s::text[])
              and __LIVE_FOUNDATIONAL_OWNER__
          ) as foundational_job_active,
          active_source_count<>active_leaf_count+empty_source_count
            or leaf_missing_count<>empty_source_count
            or leaf_extra_count<>0
            or leaf_stale_count<>0
            or active_leaf_count<>vendor_row_count
            or active_leaf_count<>current_vendor_count
            or vendor_revision is distinct from vendor_output_revision
            or vendor_row_count is distinct from vendor_output_rows as vendor_missing,
          supplier_revision is distinct from supplier_output_revision
            or vendor_revision is distinct from supplier_vendor_revision
            or supplier_row_count is distinct from supplier_output_rows as supplier_missing,
          project_revision is distinct from project_output_revision
            or project_row_count is distinct from project_output_rows
            or project_financial_schema_mismatch_count<>0
            or (case when %s then project_inputs_unsealed_count else project_analysis_missing_count end)<>0
              as project_rollup_missing,
          contract_output_rows is null
            or contract_row_count is distinct from contract_output_rows as contract_rollup_missing
        from coverage
        """.replace("__COST_PROJECT_DIRECTORY__", cost_project_directory_sql())
            .replace("__PROJECT_INPUTS_UNSEALED__", unsealed_inputs_sql)
            .replace("__STALE_PROJECT_POLICY__", _STALE_PROJECT_POLICY_SQL)
            .replace("__LIVE_FOUNDATIONAL_OWNER__", _compute_job_live_owner_sql("job")),
        (
            len(empty_sources),
            VENDOR_RECOGNITION_SCHEMA_VERSION,
            COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
            directory_hash,
            PROJECT_ANALYSIS_SCHEMA_VERSION,
            json.dumps(sorted(PROJECT_ANALYSIS_VIEWS)),
            PRESENTATION_CONTRACT_VERSION,
            PROJECT_FACTS_SCHEMA_VERSION,
            PROJECT_IDENTITY_POLICY,
            list(foundational_types),
            deferred,
        ),
    )
    state = dict(await cur.fetchone() or {})
    if bool(state.get("foundational_job_active")):
        return await _recover_unclaimed_supplier_inputs(cur) if state.get("vendor_missing") else ()

    await cur.execute(f"""select /* cost_projects_for_recovery */ project_id from {cost_project_directory_sql()} project
        where org_id='local' order by project_id""")
    project_ids = [row["project_id"] for row in await cur.fetchall()]
    # A failed deletion may leave a historical project's current financial head.
    # Recover that exact tombstone through the normal bounded project target,
    # rather than rebuilding every remaining active project or editing history.
    await cur.execute("select head.project_id from business_project_financial_heads head "
                      "join cloud_project_master project using(org_id,project_id) "
                      "where head.org_id='local' and coalesce(project.is_deleted,0)<>0 "
                      "order by head.project_id")
    retired_projects = [row["project_id"] for row in await cur.fetchall()]
    repair_projects = list(retired_projects)
    global_financial_repair = False
    statuses = None
    # A policy upgrade already covers every financial target. Diagnose
    # individual publications only if we are not admitting that global chain.
    policy_target = None
    initial_policy = state.get("vendor_unpublished") and state.get("vendor_missing")
    if state.get("project_policy_stale") and not repair_sources and (not state.get("vendor_missing") or initial_policy):
        target = canonical_content_hash({"project_identity_policy": PROJECT_IDENTITY_POLICY})
        if not await _projection_recovery_target_retained(cur, target):
            policy_target = target
    if deferred and not policy_target:
        from .deferred_project_publication import read_project_input_statuses
        from .project_publication_inputs import global_financial_repair_required
        from .read_models import ReadModelUnavailable

        try:
            global_financial_repair, statuses = await _build_with_transaction_reader(cur, lambda fetchall: (
                global_financial_repair_required(fetchall, org_id="local"),
                read_project_input_statuses(fetchall, org_id="local", project_ids=project_ids,
                                            include_financial_values=False)))
            repair_projects = retired_projects + [project for project in project_ids
                               if statuses[project]["state"] in {"failed", "unsealed"}]
        except ReadModelUnavailable:
            # Invalid proof bytes cannot be admitted as ready. Preserve them
            # for audit and allow only the same bounded global recovery target.
            global_financial_repair = True
            repair_projects = project_ids

    global_job_types: list[str] = []
    if repair_sources or bool(state.get("vendor_missing")):
        global_job_types.extend(
            [VENDOR_RESOLUTION_JOB_TYPE, SUPPLIER_ROLLUP_JOB_TYPE, PROJECT_ROLLUP_JOB_TYPE]
        )
    elif bool(state.get("supplier_missing")):
        global_job_types.extend([SUPPLIER_ROLLUP_JOB_TYPE, PROJECT_ROLLUP_JOB_TYPE])
    elif bool(state.get("project_rollup_missing")) or global_financial_repair:
        global_job_types.append(PROJECT_ROLLUP_JOB_TYPE)
    if bool(state.get("contract_rollup_missing")):
        global_job_types.append(CONTRACT_ROLLUP_JOB_TYPE)
        # A global recovery budget must include its financial publication; a
        # contract-only partial chain cannot consume all project targets.
        if PROJECT_ROLLUP_JOB_TYPE not in global_job_types:
            global_job_types.append(PROJECT_ROLLUP_JOB_TYPE)
    candidate_only = (not deferred and bool(state.get("candidate_directory_stale_count"))
                      and not repair_sources and not global_job_types and not repair_projects)
    if not policy_target and not repair_sources and not global_job_types and not repair_projects and not candidate_only:
        return ()

    # Do the expensive diagnosis without blocking normal edits. Only admission
    # needs the existing input gate; never wait behind a writer or combine
    # targets from different input commits. On drift the next poll diagnoses
    # again, without consuming an identity or retry budget.
    await cur.execute("select pg_try_advisory_xact_lock(hashtextextended(%s,0)) as acquired",
                      ("costflow-dependency:local:gate",))
    if not (await cur.fetchone())["acquired"]:
        return ()
    if await capture_recovery_inputs(cur) != input_versions:
        return ()
    await cur.execute(f"select exists(select 1 from business_compute_jobs job "
                      f"where job.job_type=any(%s::text[]) and {_compute_job_live_owner_sql('job')}) "
                      "as foundational_job_active", (list(foundational_types),))
    if (await cur.fetchone())["foundational_job_active"]:
        return ()
    # An upstream lease may have failed while the unfenced diagnosis ran.
    # Settle its old children before the successor's target-only drain as well.
    await _dead_letter_expired_compute_jobs(cur)
    if policy_target:
        # If the very first vendor publication also needs an identity upgrade,
        # consume both repair budgets in one chain. Previously a second poll
        # rebuilt everything immediately after the initial publication.
        targets = [policy_target]
        if initial_policy:
            targets.append(await recovery_target(cur, input_versions=input_versions))
        return await _enqueue_projection_bootstrap(
            cur, repair_sources=[], global_job_types=[
                PROJECT_RESOLUTION_JOB_TYPE, VENDOR_RESOLUTION_JOB_TYPE, CONTRACT_ROLLUP_JOB_TYPE,
                SUPPLIER_ROLLUP_JOB_TYPE, PROJECT_ROLLUP_JOB_TYPE,
            ], project_ids=[], policy_upgrade=False, target=policy_target, targets=targets,
            scoped=False, financial_targets={}, empty_financial=True,
        )
    if deferred:
        try:
            statuses = await _build_with_transaction_reader(cur, lambda fetchall:
                read_project_input_statuses(fetchall, org_id="local", project_ids=project_ids,
                                            include_financial_values=False))
            repair_projects = retired_projects + [project for project in project_ids
                               if statuses[project]["state"] in {"failed", "unsealed"}]
        except ReadModelUnavailable:
            statuses = None  # An invalid proof cannot authorize carrying prior values forward.
    if repair_projects and global_job_types and PROJECT_ROLLUP_JOB_TYPE not in global_job_types:
        global_job_types.append(PROJECT_ROLLUP_JOB_TYPE)

    if candidate_only:
        # A changed picker directory does not invalidate every project's amounts.
        # Reuse the existing global publication gate and current financial map;
        # refresh candidate packets once, with no per-project financial jobs.
        target = await recovery_target(cur, input_versions=input_versions)
        return await _enqueue_projection_bootstrap(cur, repair_sources=[],
            global_job_types=[PROJECT_ROLLUP_JOB_TYPE], project_ids=[], policy_upgrade=False,
            target=target, targets=[target], scoped=False, financial_targets={},
            empty_financial=True, candidate_only=True)

    policy_upgrade = False
    if not repair_sources and bool(state.get("vendor_missing")):
        await cur.execute("""with active as (
          select leaf.org_id,leaf.source_key,leaf.record_key,max(leaf.output_revision) as flow_revision,
                 source.source_batch_id
          from business_flow_projection_leaf_rows leaf join source_transactions source
            on source.org_id=leaf.org_id and source.source_key=leaf.source_key
           and source.record_key=leaf.record_key and coalesce(source.is_deleted,0)=0
          where leaf.org_id='local' and leaf.is_leaf
          group by leaf.org_id,leaf.source_key,leaf.record_key,source.source_batch_id)
        select count(*) as active_count,
          (select count(*) from business_vendor_resolution_rows where org_id='local') as retained_count,
          count(*) filter(where resolution.source_batch_id is not distinct from active.source_batch_id
            and resolution.flow_output_revision=active.flow_revision
            and resolution.effective_match_key is not null) as input_current_count,
          count(*) filter(where resolution.recognition_schema_version is distinct from %s) as old_policy_count,
          count(*) filter(where resolution.recognition_schema_version='') as invalidated_count
        from active left join business_vendor_resolution_rows resolution
          using(org_id,source_key,record_key)""", (VENDOR_RECOGNITION_SCHEMA_VERSION,))
        policy = await cur.fetchone()
        # An explicit whole-source split can refresh the leaves without
        # changing the import manifest. Its old supplier revision cannot be
        # reused. Admit the proven records through the normal scoped repair,
        # keeping the global recovery receipt and its retry budget intact.
        if (policy and deferred and not state.get("contract_rollup_missing") and not policy["old_policy_count"]
                and policy["active_count"] == policy["retained_count"] > policy["input_current_count"]):
            await cur.execute("""with active as (
              select l.org_id,l.source_key,l.record_key,max(l.output_revision) as revision
              from business_flow_projection_leaf_rows l where l.org_id='local' and l.is_leaf
              group by l.org_id,l.source_key,l.record_key
            )
            select a.source_key,a.record_key,a.revision from active a
            join business_vendor_resolution_rows v using(org_id,source_key,record_key)
            join source_transactions s using(org_id,source_key,record_key)
            where coalesce(s.is_deleted,0)=0 and v.flow_output_revision<a.revision and v.recognition_schema_version=%s
              and v.source_batch_id is not distinct from s.source_batch_id
              and exists (
                select 1 from business_compute_jobs j
                join business_flow_projection_outputs o using(source_key,source_batch_id,output_revision)
                join business_source_snapshot_manifests m using(source_key,source_batch_id)
                join business_mutations r using(audit_id,operation_id)
                where j.job_type='rebuild_split_rows' and j.status='succeeded' and j.cancel_requested_at is null
                  and j.source_key=a.source_key and j.output_revision=a.revision and j.source_batch_id<>''
                  and j.project_ids='[]'::jsonb and not (j.request_scope ? 'source_records')
                  and r.operation='start' and r.entity_type='compute_job' and o.detail_rows=m.row_count
              ) order by a.source_key,a.record_key""",
                              (VENDOR_RECOGNITION_SCHEMA_VERSION,))
            stale = await cur.fetchall()
            if len(stale) == policy["active_count"] - policy["input_current_count"]:
                splits = sorted({(r["source_key"], r["revision"]) for r in stale})
                records = [{"source_key": r["source_key"], "record_key": r["record_key"]} for r in stale]
                admitted = await _queue_invalidated_supplier_inputs(
                    cur, records, input_versions, global_job_types, standalone_splits=splits)
                if admitted is not None:
                    return admitted
        policy_upgrade = bool(policy and policy["active_count"] > 0
            and policy["active_count"] == policy["retained_count"] == policy["input_current_count"]
            and policy["old_policy_count"] > 0)

        # An empty version is the supplier directory's invalidation marker.
        # It needs record-level resolution against the same policy. A real old
        # policy still uses the separately audited, reversible upgrade.
        if (deferred and policy_upgrade and policy["old_policy_count"] == policy["invalidated_count"] < policy["active_count"]
                and not state.get("contract_rollup_missing")):
            await cur.execute("""select source_key,record_key from business_vendor_resolution_rows
                where org_id='local' and recognition_schema_version='' order by source_key,record_key""")
            return await _queue_invalidated_supplier_inputs(
                cur, [dict(row) for row in await cur.fetchall()], input_versions, global_job_types)

        # A full invalidation (e.g. a supplier retirement), or the same
        # operation outside deferred mode, is not a previous deployed policy.
        if policy_upgrade and policy["old_policy_count"] == policy["invalidated_count"]:
            policy_upgrade = False

        if (policy and policy["old_policy_count"] and CONTRACT_ROLLUP_JOB_TYPE not in global_job_types):
            # The contract table can have the right count even when the
            # suppliers used for its deductions have changed.
            await cur.execute("select 1 from cloud_contract_ledger where org_id='local' "
                              "and coalesce(is_deleted,0)=0 limit 1")
            if await cur.fetchone():
                global_job_types.insert(global_job_types.index(PROJECT_ROLLUP_JOB_TYPE), CONTRACT_ROLLUP_JOB_TYPE)

    if (deferred and repair_projects and not repair_sources and not state.get("vendor_missing")
            and not state.get("supplier_missing") and not state.get("contract_rollup_missing")
            and statuses is not None):
        from .vendor_repair_publication import publication_recovery_scopes
        original = "projection-bootstrap-" + await recovery_target(cur, input_versions=input_versions)
        plan = await publication_recovery_scopes(cur, original, statuses)
        if plan and plan[1]:
            recovery, scopes = plan
            return await _enqueue_projection_bootstrap(cur, repair_sources=[], global_job_types=[
                    VENDOR_RESOLUTION_JOB_TYPE, SUPPLIER_ROLLUP_JOB_TYPE, PROJECT_ROLLUP_JOB_TYPE],
                project_ids=[], policy_upgrade=False, target=recovery, targets=[recovery], scoped=True,
                financial_targets={}, supplier_publication_scopes=scopes)

    if repair_sources or global_job_types:
        # The operation scope is global even after one upstream stage succeeds.
        # Retain its per-project targets too, so that progress cannot re-admit
        # the same failed target as a fresh scoped operation on the next poll.
        target = await recovery_target(cur, input_versions=input_versions)
        integrity_repair = (not deferred and bool(state.get("project_bundle_integrity_only"))
                            and not repair_sources and global_job_types == [PROJECT_ROLLUP_JOB_TYPE])
        if not integrity_repair and await _projection_recovery_target_retained(cur, target):
            return ()
        targets = [target]
        financial_targets = {}
        if PROJECT_ROLLUP_JOB_TYPE in global_job_types:
            for project in project_ids:
                project_target = await recovery_target(cur, project_id=project, input_versions=input_versions)
                if not await _projection_recovery_target_retained(cur, project_target, failed_only=True):
                    financial_targets[project] = project_target
                    targets.append(project_target)
            if not financial_targets and project_ids:
                global_job_types.remove(PROJECT_ROLLUP_JOB_TYPE)
        # Shared upstream work may have genuinely new inputs (for example p2),
        # but that does not grant unchanged p1 another financial attempt budget.
        # Keep global repair available; the financial child uses its explicit
        # eligible write set, while the publisher retains excluded old seals.
        if not repair_sources and not global_job_types:
            return ()
        # Finish the audited supplier-only upgrade before the next poll
        # rebuilds leaf identities. Keep the global financial fence when
        # every project is eligible, preserving each target's retry budget.
        if (policy_upgrade and state.get("project_policy_stale") and financial_targets
                and len(financial_targets) == len(project_ids)):
            return await _enqueue_projection_bootstrap(cur, repair_sources=[],
                global_job_types=global_job_types, project_ids=[], policy_upgrade=True,
                target=target, targets=targets, scoped=False, financial_targets={},
                empty_financial=True, integrity_repair=integrity_repair)
        return await _enqueue_projection_bootstrap(cur, repair_sources=repair_sources,
            global_job_types=global_job_types, project_ids=project_ids, policy_upgrade=policy_upgrade,
            target=target, targets=targets, scoped=False, financial_targets=financial_targets,
            empty_financial=not project_ids and PROJECT_ROLLUP_JOB_TYPE in global_job_types,
            integrity_repair=integrity_repair)
    queued = []
    for project in repair_projects:
        target = await recovery_target(cur, project_id=project, input_versions=input_versions)
        queued.extend(await _enqueue_projection_bootstrap(cur, repair_sources=[],
            global_job_types=[PROJECT_ROLLUP_JOB_TYPE], project_ids=[project], policy_upgrade=False,
            target=target, targets=[target], scoped=True, financial_targets={project: target}))
    return tuple(dict.fromkeys(queued))


async def _projection_recovery_target_retained(cur, target, *, failed_only=False):
    from psycopg.types.json import Jsonb

    # A successful project may need a new seal after genuinely new shared
    # upstream work. An unsuccessful attempt for the same project input target
    # stays spent, even if an older attempt had succeeded. Missing old per-job
    # metadata retains the prior all-project financial job's completion rule.
    failed = (f""" and not exists(select 1 from business_compute_jobs publication
        where publication.audit_id=business_mutations.audit_id
          and publication.job_type='recalculate_project_rollups'
          and (publication.status in ('succeeded','done') or
               ({_coalesced_dependency_sql(require_success=True, dependency_alias="publication")}
                and exists(select 1 from business_compute_jobs combined
                  where combined.job_id=publication.request_scope->>'_coalesced_into_job_id'
                    and combined.audit_id=publication.audit_id
                    and combined.project_ids @> publication.project_ids)))
          and (publication.request_scope->>'recovery_target'=%s
            or publication.request_scope->>'recovery_target' is null))""" if failed_only else "")
    await cur.execute("select audit_id from business_mutations where entity_type='compute_projection' "
                      "and operation='bootstrap' and payload->'recovery_targets' @> %s::jsonb" + failed + " limit 1",
                      (Jsonb([target]), *((target,) if failed_only else ())))
    return bool(await cur.fetchone())


async def _coalesce_source_recovery_projects(cur, *, operation_id=None):
    """Use one financial calculation for unclaimed siblings of a global repair.

    Keep the original recovery receipts and budgets. Never extend a lease,
    merge separate imports or include an already attempted or retired project.
    Called under the bootstrap mutex before the worker starts claiming jobs.
    """
    from psycopg.types.json import Jsonb

    from .project_grouping import cost_project_directory_sql

    if not deferred_publication_enabled():
        return
    await cur.execute("""select j.job_id,j.operation_id,j.project_ids,j.request_scope
        from business_compute_jobs j join business_mutations m using (audit_id,operation_id)
        where m.user_id='system:projection-bootstrap' and m.operation='bootstrap'
          and m.entity_type='compute_projection' and (%s::text is null or j.operation_id=%s)
          and (jsonb_array_length(m.payload->'repair_sources')>0 or (
              m.payload->'repair_sources'='[]'::jsonb
              and m.payload->'required_outputs' in (
                  '["recalculate_project_rollups"]'::jsonb,
                  '["rebuild_vendor_resolution","recalculate_supplier_rollups","recalculate_project_rollups"]'::jsonb)
              and jsonb_array_length(m.payload->'recovery_targets')>2
              and m.payload->'recovery_targets' ? substr(j.operation_id,length('projection-bootstrap-')+1)
              and j.operation_id <> 'projection-bootstrap-' || (j.request_scope->>'recovery_target')
          ) or (
              m.payload->'repair_sources'='[]'::jsonb
              and m.payload->'required_outputs'='["recalculate_contract_rollups","recalculate_project_rollups"]'::jsonb
              and exists (select 1 from business_compute_jobs ledger
                where ledger.audit_id=j.audit_id and ledger.operation_id=j.operation_id
                  and ledger.job_type='recalculate_contract_rollups'
                  and ledger.request_scope->'bootstrap'='true'::jsonb
                  and ledger.source_key='' and ledger.source_batch_id=''
                  and ledger.cancel_requested_at is null
                  and ledger.status in ('queued','running','leased','succeeded','done'))))
          and j.job_type='recalculate_project_rollups' and j.status='queued' and j.attempts=0
          and j.started_at is null and j.lease_token is null and j.cancel_requested_at is null
          and j.not_before<=now() and j.source_key='' and j.source_batch_id=''
          and jsonb_array_length(j.project_ids)=1
          and m.payload->'recovery_targets' ? (j.request_scope->>'recovery_target')
          and j.idempotency_key=j.operation_id||':'||j.job_type||':'||(j.request_scope->>'recovery_target')
        order by j.operation_id,j.job_id for update of j skip locked""", (operation_id, operation_id))
    batches = {}
    for row in await cur.fetchall():
        scope = row["request_scope"]
        if scope != {
            "bootstrap": True, "required_output": PROJECT_ROLLUP_JOB_TYPE,
            "scope_version": 2, "scope_kind": "projects", "publication_mode": DEFERRED_PUBLICATION_MODE,
            "comparison_project_ids": row["project_ids"], "write_project_ids": row["project_ids"],
            "recovery_target": scope["recovery_target"],
        }:
            continue
        batches.setdefault(row["operation_id"], []).append(row)
    if not any(len(batch) > 1 for batch in batches.values()):
        return
    await cur.execute(f"select project_id from {cost_project_directory_sql()} p where org_id='local'")
    live = {row["project_id"] for row in await cur.fetchall()}
    for batch in batches.values():
        ready = [row for row in batch if row["project_ids"][0] in live]
        projects = sorted({row["project_ids"][0] for row in ready})
        if len(projects) < 2 or len(projects) != len(ready):
            continue
        retained, *siblings = ready
        scope = dict(retained["request_scope"], comparison_project_ids=projects, write_project_ids=projects)
        await cur.execute("""update business_compute_jobs set project_ids=%s, request_scope=%s
            where job_id=%s and status='queued' and attempts=0""",
            (Jsonb(projects), Jsonb(scope), retained["job_id"]))
        if cur.rowcount != 1:
            raise RuntimeError("source recovery job changed during coalescing")
        await cur.execute("""update business_compute_jobs set status='cancelled',cancelled_at=now(),
            finished_at=now(),progress_stage='cancelled',progress_updated_at=now(),
            request_scope=request_scope || jsonb_build_object('_coalesced_into_job_id',%s::text)
            where job_id=any(%s) and status='queued' and attempts=0""",
            (retained["job_id"], [row["job_id"] for row in siblings]))
        if cur.rowcount != len(siblings):
            raise RuntimeError("source recovery cohort changed during coalescing")


async def _enqueue_projection_bootstrap(cur, *, repair_sources, global_job_types, project_ids,
                                        policy_upgrade, target, targets, scoped, financial_targets,
                                        empty_financial=False, candidate_only=False, integrity_repair=False,
                                        vendor_repair_scope=None, supplier_publication_scopes=None):
    from psycopg.types.json import Jsonb

    # Admission and all job inserts remain in the caller's existing transaction
    # and bootstrap advisory mutex. A retained dead/cancelled/succeeded audit
    # consumes this target's budget; never create a fresh UUID to bypass it.
    integrity_repair_of = None
    if await _projection_recovery_target_retained(cur, target):
        if not integrity_repair:
            return ()
        # Only a completely successful original publication can grant this
        # separate, single integrity-repair budget. Failed/cancelled/unknown
        # work keeps its original budget; damaged bytes never rotate identity.
        await cur.execute("""select exists(select 1 from business_mutations mutation
            where mutation.entity_type='compute_projection' and mutation.operation='bootstrap'
              and mutation.idempotency_key=%s
              and exists(select 1 from business_compute_jobs job where job.audit_id=mutation.audit_id)
              and not exists(select 1 from business_compute_jobs job where job.audit_id=mutation.audit_id
                and job.status not in ('succeeded','done'))) as original_succeeded""",
            (f"projection-bootstrap-{target}",))
        if not (await cur.fetchone())["original_succeeded"]:
            return ()
        integrity_repair_of = target
        target = canonical_content_hash({"schema": "project_output_integrity.v1", "input_target": target})
        if await _projection_recovery_target_retained(cur, target):
            return ()
        targets = [target, *(item for item in targets if item != integrity_repair_of)]
    operation_id = f"projection-bootstrap-{target}"
    audit_id = uuid.uuid4().hex
    diagnostics_id = uuid.uuid4().hex
    await cur.execute(
        """
        insert into business_mutations(
          audit_id,operation_id,diagnostics_id,user_id,entity_key,
          client_mutation_id,actor_session_id,idempotency_key,operation,
          entity_type,entity_id,base_revision,revision,guard_revisions,
          payload,impact,authoritative_result,expected_revision,
          revision_scope,field_key
        ) values (%s,%s,%s,'system:projection-bootstrap',%s,%s,'',%s,
                  'bootstrap','compute_projection',%s,0,0,'{}'::jsonb,
                  %s,%s,%s,0,'collection','')
        on conflict(idempotency_key) where idempotency_key<>'' do nothing returning audit_id
        """,
        (
            audit_id,
            operation_id,
            diagnostics_id,
            f"projection-bootstrap:{operation_id}",
            operation_id,
            operation_id,
            operation_id,
            Jsonb(
                {
                    "repair_sources": [row["source_key"] for row in repair_sources],
                    "required_outputs": list(dict.fromkeys(global_job_types)),
                    "recovery_targets": sorted(set(targets)),
                    **({"integrity_repair_of": integrity_repair_of} if integrity_repair_of else {}),
                }
            ),
            Jsonb(
                {
                    "compute_jobs": [
                        *(
                            [SOURCE_FINGERPRINT_JOB_TYPE, FLOW_JOB_TYPE]
                            if repair_sources
                            else []
                        ),
                        *global_job_types,
                    ]
                }
            ),
            Jsonb({"status": "queued", "source_count": len(repair_sources)}),
        ),
    )
    if not await cur.fetchone():
        return ()
    if supplier_publication_scopes:
        from .file_imports import _queue_jobs
        from .impact import ImpactGraph
        from .vendor_repair_publication import queue_coverage_check
        base = ImpactGraph().resolve("upsert", "vendor_master")
        await queue_coverage_check(cur, audit_id=audit_id, operation_id=operation_id, diagnostics_id=diagnostics_id,
                                   predecessor=supplier_publication_scopes[0])
        impact = base.model_copy(update={"compute_jobs": [PROJECT_ROLLUP_JOB_TYPE]})
        for scope in supplier_publication_scopes:
            await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=operation_id, diagnostics_id=diagnostics_id,
                source_detail="recover financial publication after supplier resolution", rows_imported=0, rows_skipped=0,
                project_ids=scope["write_project_ids"], request_scope=scope)
        return tuple(global_job_types)
    if vendor_repair_scope:
        from .file_imports import _queue_jobs
        from .impact import ImpactGraph

        impact = ImpactGraph().resolve("upsert", "vendor_master").model_copy(update={"compute_jobs": global_job_types})
        jobs = await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=operation_id,
            diagnostics_id=diagnostics_id, source_detail="refresh invalidated supplier matches",
            rows_imported=0, rows_skipped=0, request_scope=vendor_repair_scope)
        return tuple(job.job_type for job in jobs)
    queued_types: list[str] = []
    for source in repair_sources:
        for job_type in (SOURCE_FINGERPRINT_JOB_TYPE, FLOW_JOB_TYPE):
            job_id = uuid.uuid4().hex
            source_key = str(source.get("source_key") or "").strip()
            source_batch_id = str(source.get("source_batch_id") or "").strip()
            row_count = int(source.get("row_count") or 0)
            await cur.execute(
                """
                insert into business_compute_jobs(
                  job_id,audit_id,operation_id,diagnostics_id,job_type,
                  cache_scopes,project_ids,source_key,source_batch_id,
                  source_detail,rows_imported,rows_skipped,status,idempotency_key,
                  request_scope,request_payload,client_job_id
                ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,'queued',%s,%s,%s,'')
                """,
                (
                    job_id,
                    audit_id,
                    operation_id,
                    diagnostics_id,
                    job_type,
                    Jsonb(["source", "project", "global"]),
                    Jsonb(project_ids),
                    source_key,
                    source_batch_id,
                    "missing or inconsistent source projection coverage",
                    row_count,
                    f"{operation_id}:{source_key}:{source_batch_id}:{job_type}",
                    Jsonb(publication_request_scope(job_type, {"source_key": source_key})),
                    Jsonb({"reason": "missing_required_source_projection"}),
                ),
            )
            queued_types.append(job_type)
    financial_work = financial_targets or ((None,) if empty_financial else ())
    work = [(job_type, project) for job_type in global_job_types
            for project in (financial_work if job_type == PROJECT_ROLLUP_JOB_TYPE else (None,))]
    for job_type, financial_project in work:
        job_id = uuid.uuid4().hex
        financial = job_type == PROJECT_ROLLUP_JOB_TYPE
        financial_project_ids = [financial_project] if financial_project is not None else []
        financial_target = (financial_targets[financial_project] if financial_project is not None
                            else target if financial else None)
        await cur.execute(
            """
            insert into business_compute_jobs(
              job_id,audit_id,operation_id,diagnostics_id,job_type,
              cache_scopes,project_ids,source_key,source_batch_id,
              source_detail,rows_imported,rows_skipped,status,idempotency_key,
              request_scope,request_payload,client_job_id
            ) values (%s,%s,%s,%s,%s,%s,%s,'','','',0,0,'queued',%s,%s,%s,'')
            """,
            (
                job_id,
                audit_id,
                operation_id,
                diagnostics_id,
                job_type,
                Jsonb(["project"] if scoped or financial_project is not None else ["global"]),
                # A policy upgrade changes the organization-wide resolver;
                # its dependent financial proof must retain the global fence.
                Jsonb(financial_project_ids if financial else
                      [] if policy_upgrade or job_type == CONTRACT_ROLLUP_JOB_TYPE else project_ids),
                f"{operation_id}:{job_type}" + (f":{financial_target}" if financial else ""),
                Jsonb(publication_request_scope(job_type, {"bootstrap": True, "required_output": job_type,
                    **({"recognition_policy_upgrade": True} if policy_upgrade and not financial else {}),
                    **({"scope_version": 2, "scope_kind": "global", "global_reason": "bootstrap",
                        "write_project_ids": [], "comparison_project_ids": [],
                        "candidate_change": True, "recovery_target": target}
                       if candidate_only and financial else {}),
                    **({"scope_version": 2, "scope_kind": "projects", "write_project_ids": financial_project_ids,
                        "comparison_project_ids": financial_project_ids,
                        "recovery_target": financial_target} if financial_project is not None else {})})),
                Jsonb({"reason": "missing_required_projection_output"}),
            ),
        )
        queued_types.append(job_type)
    return tuple(dict.fromkeys(queued_types))


async def claim_compute_job(
    cur: Any,
    *,
    worker_id: str,
    lease_seconds: int = 60,
    target_job_id: str = "",
    bypass_terminal_gate: bool = False,
    allow_scheduled_source: bool = False,
) -> dict[str, Any] | None:
    """Claim the next queued job of any type so unsupported work fails visibly."""
    # Claims commit before domain execution. A separate statement is required:
    # the candidate query must see the previous claimant's committed leases,
    # rather than a snapshot taken before a mutex embedded in that query.
    await cur.execute(
        "select pg_try_advisory_xact_lock(hashtextextended('costflow:compute-job-claim',0)) as acquired"
    )
    claim_lock = await cur.fetchone()
    clean_target = str(target_job_id or "").strip()
    if not claim_lock or not claim_lock.get("acquired"):
        if not (allow_scheduled_source and clean_target):
            return None
        # Two ordinary scanners can alternate ownership while both find no work.
        # Give the already-authorized exact publication a turn in PostgreSQL's
        # lock queue. The claim below still checks all leases and dependencies.
        from psycopg.errors import LockNotAvailable

        try:
            async with cur.connection.transaction():
                await cur.execute("select current_setting('lock_timeout') old_timeout, "
                                  "coalesce(nullif(setting::integer,0),30000) timeout_ms "
                                  "from pg_settings where name='lock_timeout'")
                settings = await cur.fetchone()
                await cur.execute("select set_config('lock_timeout',%s,true)",
                                  (f"{min(settings['timeout_ms'], 30000)}ms",))
                await cur.execute("select pg_advisory_xact_lock(hashtextextended('costflow:compute-job-claim',0))")
                await cur.execute("select set_config('lock_timeout',%s,true)", (settings["old_timeout"],))
        except LockNotAvailable:
            return None
    lease_token = uuid.uuid4().hex
    terminal_gate = (
        "true"
        if bypass_terminal_gate
        else f"pg_try_advisory_xact_lock_shared({TERMINAL_JOB_RECEIPT_LOCK})"
    )
    target_clause = "and candidate_job.job_id=%s" if clean_target else ""
    # Only the exact-run consumer supplies its live authorization callback.
    # A scheduler marker is restrictive; it never grants worker authority.
    scheduled_clause = ("true" if allow_scheduled_source and clean_target else
                        "not (candidate_job.request_scope ? 'source_schedule_import')")
    global_scheduled_clause = ("true" if allow_scheduled_source and clean_target else
                               "not (global_job.request_scope ? 'source_schedule_import')")
    params: tuple[Any, ...] = (
        *((clean_target,) if clean_target else ()),
        worker_id,
        lease_token,
        max(1, int(lease_seconds)),
    )
    await cur.execute(
        f"""
        with global_ready as materialized (
          select global_job.not_before,global_job.created_at,global_job.job_id
          from business_compute_jobs global_job
          where {_compute_job_global_scope_sql("global_job")}
            and {global_scheduled_clause}
            and {_split_compensation_ready_sql("global_job")}
            and global_job.job_type<>'publish_runtime_transfer'
            and {_project_publication_inputs_ready_sql("global_job")}
            and global_job.status in ('queued','failed')
            and global_job.attempts<global_job.max_attempts
            and global_job.cancel_requested_at is null and global_job.not_before<=now()
            and not exists (
              select 1 from business_compute_jobs dependency
              where dependency.operation_id=global_job.operation_id
                and {_compute_job_dependency_order_sql("dependency.job_type")}
                    < {_compute_job_dependency_order_sql("global_job.job_type")}
                and dependency.status not in ('succeeded','done')
                and not {_coalesced_dependency_sql(require_success=True)}
            )
        ), candidate as (
          select candidate_job.job_id
          from business_compute_jobs candidate_job
          where {terminal_gate}
            and {scheduled_clause}
            and {_split_compensation_ready_sql("candidate_job")}
            and (candidate_job.job_type not in ('recalculate_project_rollups','recalculate_supplier_rollups')
              or candidate_job.request_scope->'financial_scope_pending' is distinct from 'true'::jsonb)
            and candidate_job.attempts < candidate_job.max_attempts
            and candidate_job.cancel_requested_at is null
            and (select count(*) from business_compute_jobs occupied
                 where occupied.job_id<>candidate_job.job_id
                   and occupied.status in ('leased','running')
                   and (occupied.lease_expires_at is null or occupied.lease_expires_at>=now()))
                < {_compute_worker_concurrency()}
            and not exists (
              select 1 from business_compute_jobs active_job
              where active_job.job_id<>candidate_job.job_id
                and active_job.status in ('leased','running')
                and (active_job.lease_expires_at is null or active_job.lease_expires_at>=now())
                and {_compute_job_scopes_overlap_sql("active_job", "candidate_job")}
            )
            and not exists (
              select 1 from global_ready global_job
              where (global_job.not_before,global_job.created_at,global_job.job_id)
                    < (candidate_job.not_before,candidate_job.created_at,candidate_job.job_id)
            )
            and {_project_publication_inputs_ready_sql("candidate_job")}
            and (candidate_job.job_type<>'publish_runtime_transfer' or not exists (
              select 1 from business_compute_jobs inputs
              where inputs.job_type in ('fingerprint_source_rows','rebuild_split_rows','rebuild_project_resolution',
                'rebuild_vendor_resolution','recalculate_supplier_rollups','recalculate_contract_rollups',
                'scan_cost_code_projection_changes','recalculate_project_rollups')
                and inputs.status in ('queued','failed','leased','running')
                and {_compute_job_scopes_overlap_sql("inputs", "candidate_job")}))
            {target_clause}
            and (candidate_job.request_scope->>'recognition_runtime_policy' is null
              or candidate_job.request_scope->>'recognition_runtime_policy'='{VENDOR_RECOGNITION_SCHEMA_VERSION}')
            and (
              (
                candidate_job.status in ('queued','failed')
                and candidate_job.not_before <= now()
              )
              or (
                candidate_job.status in ('leased','running')
                and candidate_job.lease_expires_at < now()
              )
            )
            and not exists (
              select 1
              from business_compute_jobs dependency
              where dependency.operation_id=candidate_job.operation_id
                and {_compute_job_dependency_order_sql("dependency.job_type")}
                    < {_compute_job_dependency_order_sql("candidate_job.job_type")}
                and dependency.status not in ('succeeded','done')
                and not {_coalesced_dependency_sql(require_success=True)}
            )
          -- Newly imported rows with no project yet can invalidate even
          -- unrelated financial reads. Drain their inputs before retrying
          -- per-project recovery, retaining all scope and lease checks.
          order by (candidate_job.job_type='recalculate_project_rollups'
                    and candidate_job.operation_id like 'projection-bootstrap-%%'
                    and candidate_job.request_scope->>'scope_kind'='projects') is true,
                   candidate_job.not_before,candidate_job.created_at,
                   {_compute_job_dependency_order_sql("candidate_job.job_type")},
                   candidate_job.job_id
          for update skip locked
          limit 1
        )
        update business_compute_jobs job
        set status='leased',lease_owner=%s,lease_token=%s,
            lease_expires_at=clock_timestamp() + (%s * interval '1 second'),
            heartbeat_at=clock_timestamp(),attempts=job.attempts+1,
            started_at=coalesce(job.started_at,clock_timestamp()),finished_at=null,last_error=null
            ,progress_stage='leased',progress_current=1,progress_total=4,
            progress_updated_at=clock_timestamp()
        from candidate
        where job.job_id=candidate.job_id
        returning job.*
        """,
        params,
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def _validated_compute_job_target_order(
    cur: Any,
    *,
    target_job_ids: Sequence[str],
    bypass_terminal_gate: bool = False,
) -> tuple[str, ...]:
    """Return a claimable exact target set in persisted dependency order."""

    clean_targets = tuple(
        str(job_id or "").strip() for job_id in target_job_ids
    )
    if (
        not clean_targets
        or any(not job_id for job_id in clean_targets)
        or len(set(clean_targets)) != len(clean_targets)
        or len(clean_targets) > 200
    ):
        raise ValueError("target_job_ids must contain 1 to 200 unique job ids")
    terminal_gate = (
        "true"
        if bypass_terminal_gate
        else f"pg_try_advisory_xact_lock_shared({TERMINAL_JOB_RECEIPT_LOCK})"
    )
    await cur.execute(
        f"""
        with requested(job_id, ordinal) as (
          select value::text, ordinal
          from unnest(%s::text[]) with ordinality requested(value, ordinal)
        ),
        terminal_gate as (
          select {terminal_gate} as allowed
        )
        select requested.job_id,
               job.job_id is not null as job_exists,
               coalesce(
                 terminal_gate.allowed
                 and {_split_compensation_ready_sql("job")}
                 and job.attempts < job.max_attempts
                 and job.cancel_requested_at is null
                 and (
                   (
                     job.status in ('queued','failed')
                     and job.not_before <= now()
                   )
                   or (
                     job.status in ('leased','running')
                     and job.lease_expires_at < now()
                   )
                 ),
                 false
               ) as claimable
        from requested
        cross join terminal_gate
        left join business_compute_jobs job using(job_id)
        order by job.not_before,job.created_at,
                 {_compute_job_dependency_order_sql("job.job_type")},
                 requested.ordinal
        """,
        (list(clean_targets),),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    ordered = tuple(str(row.get("job_id") or "") for row in rows)
    if (
        len(rows) != len(clean_targets)
        or set(ordered) != set(clean_targets)
        or not all(
            bool(row.get("job_exists")) and bool(row.get("claimable"))
            for row in rows
        )
    ):
        return ()
    return ordered


async def validate_compute_job_target_set(
    cur: Any,
    *,
    target_job_ids: Sequence[str],
    bypass_terminal_gate: bool = False,
) -> bool:
    """Read-only preflight for a caller-owned exact job set."""

    ordered = await _validated_compute_job_target_order(
        cur,
        target_job_ids=target_job_ids,
        bypass_terminal_gate=bypass_terminal_gate,
    )
    return len(ordered) == len(tuple(target_job_ids))


async def complete_compute_job(
    cur: Any,
    job: dict[str, Any],
    result: ProjectionResult,
) -> None:
    """Require the handler's typed persisted output before reporting success."""
    job_type = str(job.get("job_type") or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    lease_token = str(job.get("lease_token") or "").strip()
    if result.output_revision <= 0 and not isinstance(result, CostCodeProjectionScanResult):
        raise RuntimeError("compute job cannot succeed without an output revision")

    if job_type == MATERIALIZE_PROJECT_FACTS_JOB:
        from .deferred_project_publication import read_project_input_status, target_for_status
        from .project_analysis_outputs import _build_with_transaction_reader, _validated_manifest

        scope = job.get("request_scope") or {}
        project = str(scope.get("project_id") or "")
        org_id = str(scope.get("org_id") or "local")
        if (not isinstance(result, MaterializedProjectFactsResult)
                or result.target_key != scope.get("target_key") or result.input_hash != scope.get("input_hash")):
            raise RuntimeError("project materialization output does not match the admitted target")
        if result.superseded:
            status = await _build_with_transaction_reader(cur, lambda fetchall:
                read_project_input_status(fetchall, org_id=org_id, project_id=project))
            if (status["state"] == "ready" and
                    target_for_status(org_id=org_id, project_id=project, status=status) == result.target_key):
                raise RuntimeError("current project fact target cannot complete as superseded")
        else:
            await cur.execute("select head.revision,head.manifest,snapshot.content_hash,snapshot.manifest as snapshot_manifest,"
                              "octet_length(snapshot.payload_gzip) as byte_count "
                              "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
                              "on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id "
                              "and snapshot.revision=head.revision and snapshot.content_hash=head.manifest#>>'{facts,content_hash}' and snapshot.view_key='project_facts' "
                              "where head.org_id=%s and head.project_id=%s", (org_id, project))
            row = await cur.fetchone()
            if row is None:
                raise RuntimeError("project materialization cannot succeed without its complete fact transfer")
            manifest = _validated_manifest(row["manifest"])
            if (int(row["revision"]) != result.output_revision or manifest.get("target_key") != result.target_key
                    or manifest.get("input_hash") != result.input_hash
                    or manifest["facts"]["content_hash"] != row["content_hash"]
                    or manifest["facts"]["row_count"] != result.row_count or not row["byte_count"]
                    or row["snapshot_manifest"].get("total_count") != result.row_count
                    or row["snapshot_manifest"].get("projection_revision") != str(result.output_revision)):
                raise RuntimeError("project materialization cannot succeed with a partial fact transfer")
        output_detail_sql = "jsonb_build_object('row_count',%s,'target_key',%s::text,'input_hash',%s::text,'superseded',%s::boolean)"
        output_params = (result.row_count, result.target_key, result.input_hash, result.superseded)
    elif job_type == RUNTIME_TRANSFER_JOB:
        await cur.execute("select generation,byte_count from business_runtime_query_transfers where job_id=%s", (job_id,))
        manifest = await cur.fetchone()
        if (not isinstance(result, RuntimeTransferResult) or manifest is None
                or int(manifest["generation"]) + 1 != result.output_revision
                or int(manifest["byte_count"]) != result.byte_count):
            raise RuntimeError("compute job cannot succeed without its persisted runtime transfer")
        output_detail_sql = "jsonb_build_object('byte_count',%s::bigint)"
        output_params = (result.byte_count,)
    elif job_type == COST_CODE_SCAN_JOB_TYPE:
        await cur.execute(
            """select output_revision,scanned_records,changed_records,
              affected_project_ids,candidate_revision,candidate_hash,
              master_revision,master_hash,
              rules_version,superseded
            from business_cost_code_projection_scan_outputs
            where job_id=%s""",
            (job_id,),
        )
        manifest = await cur.fetchone()
        if manifest is None or not isinstance(result, CostCodeProjectionScanResult):
            raise RuntimeError(
                "compute job cannot succeed without persisted cost code scan output"
            )
        if (
            int(manifest.get("output_revision") or 0) != result.output_revision
            or int(manifest.get("scanned_records") or 0) != result.scanned_records
            or int(manifest.get("changed_records") or 0) != result.changed_records
            or tuple(str(item) for item in _json_list_value(manifest.get("affected_project_ids")))
            != result.affected_project_ids
            or int(manifest.get("candidate_revision") or 0) != result.candidate_revision
            or str(manifest.get("candidate_hash") or "") != result.candidate_hash
            or bool(manifest.get("superseded")) != result.superseded
            or int(manifest.get("master_revision") or 0) != result.master_revision
            or str(manifest.get("master_hash") or "") != result.master_hash
            or str(manifest.get("rules_version") or "") != result.rules_version
        ):
            raise RuntimeError("compute job cannot succeed with partial cost code scan output")
        output_detail_sql = (
            "jsonb_build_object('scanned_records',%s::bigint,'changed_records',%s::bigint,"
            "'affected_project_ids',%s::jsonb,'candidate_revision',%s::bigint,"
            "'candidate_hash',%s::text,'master_revision',%s::bigint,'master_hash',%s::text,"
            "'rules_version',%s::text,'superseded',%s::boolean,'project_identity_policy',%s::text)"
        )
        output_params = (
            result.scanned_records,
            result.changed_records,
            json.dumps(list(result.affected_project_ids), separators=(",", ":")),
            result.candidate_revision,
            result.candidate_hash,
            result.master_revision,
            result.master_hash,
            result.rules_version,
            result.superseded,
            PROJECT_IDENTITY_POLICY,
        )
    elif job_type == APPLY_AI_COST_ANALYSIS_JOB_TYPE:
        await cur.execute(
            """select output_revision,row_count,analysis_revision,event_sequences
            from business_ai_analysis_apply_outputs
            where job_id=%s and output_revision=%s""",
            (job_id, result.output_revision),
        )
        manifest = await cur.fetchone()
        if manifest is None or not isinstance(result, ApplyAiCostAnalysisResult):
            raise RuntimeError(
                "compute job cannot succeed without persisted AI analysis apply output"
            )
        if (
            int(manifest.get("row_count") or 0) != result.row_count
            or int(manifest.get("analysis_revision") or 0) != result.analysis_revision
            or tuple(
                int(item)
                for item in _json_list_value(manifest.get("event_sequences"))
            )
            != result.event_sequences
        ):
            raise RuntimeError(
                "compute job cannot succeed with a partial AI analysis apply manifest"
            )
        output_detail_sql = (
            "jsonb_build_object('row_count',%s,'analysis_revision',%s,"
            "'event_sequences',%s::jsonb)"
        )
        output_params = (
            result.row_count,
            result.analysis_revision,
            json.dumps(list(result.event_sequences), separators=(",", ":")),
        )
    elif job_type == SOURCE_FINGERPRINT_JOB_TYPE:
        await cur.execute(
            """select output_revision,row_count
            from business_source_fingerprint_outputs
            where job_id=%s and output_revision=%s""",
            (job_id, result.output_revision),
        )
        manifest = await cur.fetchone()
        if manifest is None or int(manifest.get("row_count") or 0) != result.row_count:
            raise RuntimeError(
                "compute job cannot succeed without complete persisted source fingerprints"
            )
        output_detail_sql = "jsonb_build_object('row_count',%s)"
        output_params = (result.row_count,)
    elif job_type == CONTRACT_ROLLUP_JOB_TYPE:
        await cur.execute(
            """select output_revision,row_count
            from business_contract_rollup_outputs
            where job_id=%s and output_revision=%s""",
            (job_id, result.output_revision),
        )
        manifest = await cur.fetchone()
        if manifest is None or int(manifest.get("row_count") or 0) != result.row_count:
            raise RuntimeError(
                "compute job cannot succeed without complete persisted contract rollups"
            )
        output_detail_sql = "jsonb_build_object('row_count',%s)"
        output_params = (result.row_count,)
    elif job_type == REPORT_SNAPSHOT_JOB_TYPE:
        await cur.execute(
            """select output_revision,row_count
            from business_report_capture_outputs
            where job_id=%s and output_revision=%s""",
            (job_id, result.output_revision),
        )
        manifest = await cur.fetchone()
        if manifest is None or int(manifest.get("row_count") or 0) != result.row_count:
            raise RuntimeError(
                "compute job cannot succeed without complete persisted report snapshots"
            )
        output_detail_sql = "jsonb_build_object('row_count',%s)"
        output_params = (result.row_count,)
    elif job_type == VENDOR_RESOLUTION_JOB_TYPE:
        await cur.execute(
            """
            select output_revision,row_count,flow_output_revision
            from business_vendor_resolution_outputs
            where job_id=%s and output_revision=%s
            """,
            (job_id, result.output_revision),
        )
        manifest = await cur.fetchone()
        if manifest is None:
            raise RuntimeError(
                "compute job cannot succeed without persisted vendor resolution output"
            )
        if (
            int(manifest.get("row_count") or 0) != result.row_count
            or int(manifest.get("flow_output_revision") or 0)
            != result.flow_output_revision
        ):
            raise RuntimeError(
                "compute job cannot succeed with a partial vendor resolution manifest"
            )
        output_detail_sql = (
            "jsonb_build_object('row_count',%s,'flow_output_revision',%s)"
        )
        output_params = (result.row_count, result.flow_output_revision)
    elif job_type == SUPPLIER_ROLLUP_JOB_TYPE:
        await cur.execute(
            """
            select output_revision,row_count,vendor_resolution_revision,
                   leaf_output_revision
            from business_supplier_rollup_outputs
            where job_id=%s and output_revision=%s
            """,
            (job_id, result.output_revision),
        )
        manifest = await cur.fetchone()
        if manifest is None:
            raise RuntimeError(
                "compute job cannot succeed without persisted supplier rollup output"
            )
        if (
            int(manifest.get("row_count") or 0) != result.row_count
            or int(manifest.get("vendor_resolution_revision") or 0)
            != result.vendor_resolution_revision
            or int(manifest.get("leaf_output_revision") or 0)
            != result.leaf_output_revision
        ):
            raise RuntimeError(
                "compute job cannot succeed with a partial supplier rollup manifest"
            )
        output_detail_sql = (
            "jsonb_build_object('row_count',%s,'vendor_resolution_revision',%s,"
            "'leaf_output_revision',%s)"
        )
        output_params = (
            result.row_count,
            result.vendor_resolution_revision,
            result.leaf_output_revision,
        )
    elif job_type == PROJECT_ROLLUP_JOB_TYPE:
        await cur.execute(
            """
            select output_revision from business_project_rollup_outputs
            where job_id=%s and output_revision=%s
            """,
            (job_id, result.output_revision),
        )
        if await cur.fetchone() is None:
            raise RuntimeError("compute job cannot succeed without persisted project rollup output")
        output_detail_sql = "jsonb_build_object('row_count',%s)"
        output_params: tuple[Any, ...] = (result.row_count,)
    else:
        await cur.execute(
            """select output_revision,leaf_rows from business_flow_projection_outputs
            where output_revision=%s""",
            (result.output_revision,),
        )
        manifest = await cur.fetchone()
        if manifest is None:
            raise RuntimeError("compute job cannot succeed without persisted flow projection output")
        if int(manifest.get("leaf_rows") or 0) != result.leaf_rows:
            raise RuntimeError("compute job cannot succeed with a partial leaf output manifest")
        output_detail_sql = (
            "jsonb_build_object('detail_rows',%s,'rollup_rows',%s,'leaf_rows',%s,'empty_source_records',%s::jsonb,"
            "'project_identity_policy',%s::text)"
        )
        output_params = (result.detail_rows, result.rollup_rows, result.leaf_rows,
                         json.dumps(result.empty_source_records), PROJECT_IDENTITY_POLICY)

    from .source_flow_preparation import source_flow_dependency_step

    attribution_child = job.get("_source_contract_attribution_job_id")
    if job_type == VENDOR_RESOLUTION_JOB_TYPE and attribution_child:
        from psycopg.types.json import Jsonb

        output_detail_sql += " || %s::jsonb"
        output_params = (*output_params, Jsonb({"source_contract_attribution_job_id": attribution_child}))
    scope = job.get("request_scope") or {}
    successor = job.get("_automatic_allocation_flow_revision")
    if (job_type == CONTRACT_ROLLUP_JOB_TYPE
            and (scope.get("source_contract_attribution_stage") is True or successor)):
        from psycopg.types.json import Jsonb

        output_detail_sql += " || %s::jsonb"
        output_params = (*output_params, Jsonb({"source_contract_attribution": {
            "flow_successor_revision": successor}}))
    dependency_step = await source_flow_dependency_step(cur, job)
    if (job_type == VENDOR_RESOLUTION_JOB_TYPE and job.get("_resolved_financial_leaf_difference") is not None
            and (job.get("request_scope") or {}).get("work_counts_version") == 1):
        from psycopg.types.json import Jsonb

        # Do not lock this job's row in the handler: later checkpoints use a
        # separate progress connection and would wait on our own transaction.
        # Completion runs after checkpoints/cancellation monitoring have stopped.
        resolved_scope = {key: job["request_scope"][key] for key in ("write_project_ids", "comparison_project_ids",
            "financial_scope_pending", "work_counts_version", "financial_changed_leaf_rows")}
        await cur.execute("update business_compute_jobs set request_scope=request_scope || %s::jsonb "
            "where job_id=%s and status='running' and lease_token=%s and cancel_requested_at is null",
            (Jsonb(resolved_scope), job_id, lease_token))
        if cur.rowcount != 1:
            raise RuntimeError("compute job lease was lost before scope completion")
    if dependency_step is None and job.get("output_revision") == result.output_revision:
        previous_detail = job.get("output_detail") or {}
        if isinstance(previous_detail, Mapping):
            dependency_step = previous_detail.get("source_flow_dependency_step")
    if dependency_step is not None:
        from psycopg.types.json import Jsonb

        output_detail_sql += " || %s::jsonb"
        output_params = (*output_params, Jsonb({"source_flow_dependency_step": dependency_step}))
    if job.get("output_revision") == result.output_revision:
        previous_finalization = (job.get("output_detail") or {}).get("source_flow_finalization")
        if previous_finalization is not None:
            from psycopg.types.json import Jsonb

            output_detail_sql += " || %s::jsonb"
            output_params = (*output_params, Jsonb({"source_flow_finalization": previous_finalization}))
    await cur.execute(
        f"""
        update business_compute_jobs
        set status='succeeded',output_revision=%s,project_ids=%s::jsonb,
            request_scope=case when %s::boolean is null then request_scope else
              jsonb_set(request_scope,'{{dependency_global}}',to_jsonb(%s::boolean),true) end,
            output_detail={output_detail_sql},
            finished_at=clock_timestamp(),lease_owner=null,lease_token=null,
            lease_expires_at=null,heartbeat_at=clock_timestamp(),last_error=null,
            progress_stage='succeeded',progress_current=1,progress_total=1,
            progress_updated_at=clock_timestamp()
        where job_id=%s and status='running' and lease_token=%s
          and cancel_requested_at is null
        """,
        (
            result.output_revision,
            json.dumps(_json_list_value(job.get("project_ids")), separators=(",", ":")),
            getattr(getattr(job.get("_dependency_guard"), "scope", None), "global_write", None),
            getattr(getattr(job.get("_dependency_guard"), "scope", None), "global_write", None),
            *output_params, job_id, lease_token,
        ),
    )
    if cur.rowcount != 1:
        raise RuntimeError("compute job lease was lost before completion")
    await _append_projection_change_events(cur, job=job, result=result)


async def run_compute_projection_jobs(
    connection: Any,
    *,
    max_jobs: int = 50,
    worker_id: str = "",
    lease_seconds: int = 60,
    retry_delay_seconds: int = 5,
    handlers: Mapping[str, ProjectionHandler] | None = None,
    control: JobRuntimeControl | None = None,
    target_job_id: str = "",
    target_job_ids: Sequence[str] = (),
    bypass_terminal_gate: bool = False,
    authorize_job: Callable[[Any, Mapping[str, Any] | None], Awaitable[None]] | None = None,
    close_revoked_sfh_claim: Callable[[Any, Mapping[str, Any], ScheduledSfhActorRevoked], Awaitable[None]] | None = None,
) -> ComputeJobRunResponse:
    """Run persisted handlers; an exact-run caller may add, never replace, authority checks."""
    bounded_limit = max(0, min(int(max_jobs), 200))
    clean_worker_id = str(worker_id or "").strip() or f"worker-{uuid.uuid4().hex}"
    active_handlers = dict(PERSISTED_OUTPUT_HANDLERS if handlers is None else handlers)
    clean_target = str(target_job_id or "").strip()
    clean_targets = tuple(
        str(job_id or "").strip() for job_id in target_job_ids
    )
    if authorize_job is not None and (not callable(authorize_job) or not clean_targets):
        raise ValueError("compute authorization requires a callable and exact target_job_ids")

    if close_revoked_sfh_claim is not None and (
            not callable(close_revoked_sfh_claim) or authorize_job is None or len(clean_targets) != 1
            or handlers is not None
            or clean_worker_id != "original-file-sfh_contracts"):
        raise PermissionError("revoked SFH cleanup requires dedicated exact native ownership")

    async def require_authorized(cur, job):
        if (job is not None and "source_schedule_import" in (job.get("request_scope") or {})
                and authorize_job is None):
            raise PermissionError("scheduled source compute requires current exact-run authorization")
        # This is an additional caller-owned restriction, not a grant. Existing
        # claim, cancellation, dependency and output checks remain mandatory.
        if authorize_job is not None and await authorize_job(cur, job) is not None:
            raise PermissionError("compute authorization must raise on denial and return None")

    if clean_target and clean_targets:
        raise ValueError("target_job_id and target_job_ids are mutually exclusive")
    if clean_targets and (
        any(not job_id for job_id in clean_targets)
        or len(set(clean_targets)) != len(clean_targets)
        or len(clean_targets) > bounded_limit
    ):
        raise ValueError(
            "target_job_ids must be unique, non-empty and within max_jobs"
        )
    if clean_targets:
        try:
            async with connection.cursor() as cur:
                await require_authorized(cur, None)
                clean_targets = await _validated_compute_job_target_order(
                    cur,
                    target_job_ids=clean_targets,
                    bypass_terminal_gate=bypass_terminal_gate,
                )
            await connection.commit()
        except BaseException:
            await connection.rollback()
            raise
        if not clean_targets:
            return ComputeJobRunResponse()
    items: list[ComputeJobRunItem] = []
    loop_limit = len(clean_targets) if clean_targets else bounded_limit
    for index in range(loop_limit):
        try:
            async with connection.cursor() as cur:
                await require_authorized(cur, None)
                if clean_targets:
                    target_job_id = clean_targets[index]
                    await _dead_letter_expired_compute_jobs(
                        cur,
                        target_job_ids=(target_job_id,),
                    )
                    job = await claim_compute_job(
                        cur,
                        worker_id=clean_worker_id,
                        lease_seconds=lease_seconds,
                        target_job_id=target_job_id,
                        bypass_terminal_gate=bypass_terminal_gate,
                        allow_scheduled_source=close_revoked_sfh_claim is not None,
                    )
                else:
                    await _dead_letter_expired_compute_jobs(cur)
                    job = await claim_compute_job(
                        cur,
                        worker_id=clean_worker_id,
                        lease_seconds=lease_seconds,
                        target_job_id=clean_target,
                        bypass_terminal_gate=bypass_terminal_gate,
                    )
                if job is not None:
                    await require_authorized(cur, job)
            await connection.commit()
        except BaseException:
            # A rejected/foreign claim must not leave an attempt or lease behind.
            await connection.rollback()
            raise
        if job is None:
            if clean_targets:
                continue
            break
        job_id = str(job.get("job_id") or "")
        job_type = str(job.get("job_type") or "").strip()
        attempt_started = time.perf_counter()
        completed_before_attempt = len(items)
        deferred = False
        control_token = bind_job_runtime_control(control)
        cancel_observed = asyncio.Event()
        cancel_monitor_stop = asyncio.Event()
        cancel_monitor: asyncio.Task[None] | None = None
        cancel_wait_task: asyncio.Task[bool] | None = None
        try:
            async with connection.cursor() as cur:
                await cur.execute(
                    """
                    update business_compute_jobs set status='running',heartbeat_at=clock_timestamp(),
                      lease_expires_at=clock_timestamp() + (%s * interval '1 second'),
                      progress_stage='preparing',progress_current=1,progress_total=4,
                      progress_updated_at=clock_timestamp()
                    where job_id=%s and status='leased' and lease_token=%s
                      and cancel_requested_at is null
                    returning job_id
                    """,
                    (max(1, int(lease_seconds)), job_id, str(job.get("lease_token") or "")),
                )
                if await cur.fetchone() is None:
                    raise RuntimeError("compute job lease was lost before execution")
                await require_authorized(cur, job)
            await connection.commit()
            await checkpoint_job(job, stage="executing", current=1, total=4)
            if control is not None:
                cancel_monitor = asyncio.create_task(
                    _monitor_compute_job_cancellation(
                        control,
                        job,
                        cancel_observed,
                        cancel_monitor_stop,
                    )
                )
            async with connection.cursor() as cur:
                result = await vendor_supplier_replay(cur, job_id=job_id, job_type=job_type)
                if job_type == PROJECT_ROLLUP_JOB_TYPE:
                    # Recover a committed project output before acquiring any
                    # new write guard: replay is not another financial change.
                    await cur.execute("select output_revision,row_count from business_project_rollup_outputs where job_id=%s", (job_id,))
                    prior_project = await cur.fetchone()
                    if prior_project is not None:
                        result = ProjectRollupResult(output_revision=int(prior_project["output_revision"]),
                            row_count=int(prior_project["row_count"]))
                replayed_output = result is not None
                deferred_publication = (job_type == MATERIALIZE_PROJECT_FACTS_JOB or
                    (job_type == PROJECT_ROLLUP_JOB_TYPE and
                     (job.get("request_scope") or {}).get("publication_mode") == DEFERRED_PUBLICATION_MODE))
                if job_type != RUNTIME_TRANSFER_JOB and not replayed_output and not deferred_publication:
                    from .dependency_scopes import lock_projection_scope

                    await lock_projection_scope(cur, job)
                    if job_type in {PROJECT_ROLLUP_JOB_TYPE, MATERIALIZE_PROJECT_FACTS_JOB} and not await _project_publication_inputs_ready(cur, job):
                        raise ProjectPublicationInputsChanged("project publication awaits queued inputs")
                if not deferred_publication:
                    await lock_running_flow_job(cur, job)
                    await require_authorized(cur, job)
                from .split_compensation import validate_split_compensation

                await validate_split_compensation(cur, job)
                handler = active_handlers.get(job_type)
                if handler is None:
                    raise RuntimeError(f"no persisted-output handler for compute job type {job_type!r}")
                async def execute_handler(cur=cur, job=job, handler=handler, deferred_publication=deferred_publication):
                    if deferred_publication:
                        return await _run_deferred_publication_handler(
                            cur, job, handler, require_authorized=require_authorized)
                    return await handler(cur, job)

                if replayed_output:
                    pass  # The immutable output is checked again by complete_compute_job.
                elif control is None:
                    result = await execute_handler()
                else:
                    handler_task = asyncio.create_task(execute_handler())
                    cancel_wait_task = asyncio.create_task(cancel_observed.wait())
                    await asyncio.wait(
                        {handler_task, cancel_wait_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if cancel_observed.is_set():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except ComputeJobCancelled:
                            # A handler checkpoint may finish before the monitor
                            # wakes this worker. It is already safely cancelled,
                            # not a failure while draining task cancellation.
                            raise
                        except asyncio.CancelledError as exc:
                            raise ComputeJobCancelled(
                                "compute job cancellation observed"
                            ) from exc
                        except Exception as exc:
                            raise RuntimeError(
                                "compute handler cancellation cleanup failed"
                            ) from exc
                        raise ComputeJobCancelled("compute job cancellation observed")
                    result = handler_task.result()
                    cancel_wait_task.cancel()
                    try:
                        await cancel_wait_task
                    except asyncio.CancelledError:
                        pass
                    cancel_wait_task = None
                monitor_to_stop = cancel_monitor
                cancel_monitor = None
                await _stop_cancellation_monitor(
                    monitor_to_stop,
                    stop_requested=cancel_monitor_stop,
                )
                await checkpoint_job(job, stage="validating_output", current=3, total=4)
                if job_type != RUNTIME_TRANSFER_JOB and not replayed_output:
                    from .dependency_scopes import validate_projection_scope

                    await validate_projection_scope(cur, job["_dependency_guard"])
                await validate_split_compensation(cur, job, after_output=True)
                await complete_compute_job(cur, job, result)
                # Recheck after output/event writes while the original fences
                # are held. A revocation rolls back both domain data and success.
                await require_authorized(cur, job)
            await connection.commit()
            items.append(
                ComputeJobRunItem(
                    job_id=job_id,
                    job_type=job_type,
                    status="succeeded",
                    detail=f"persisted output revision {result.output_revision}",
                    output_revision=result.output_revision,
                )
            )
        except ProjectPublicationInputsChanged as input_change:
            # Both a new prerequisite and a changed RR vector are input waits.
            # Drain first, roll back every domain/token write, then refund only
            # the still-live owner's exact attempt through the existing fence.
            await connection.rollback()
            monitor_to_stop = cancel_monitor
            cancel_monitor = None
            await _stop_cancellation_monitor(monitor_to_stop, stop_requested=cancel_monitor_stop)
            async with connection.cursor() as defer_cur:
                deferred = await _defer_project_publication(defer_cur, job)
            if deferred:
                await connection.commit()
                continue
            await connection.rollback()
            async with connection.cursor() as defer_cur:
                await defer_cur.execute("select cancel_requested_at from business_compute_jobs "
                    "where job_id=%s and status='running' and lease_token=%s and lease_expires_at>clock_timestamp()",
                    (job_id, str(job.get("lease_token") or "")))
                current = await defer_cur.fetchone()
            await connection.rollback()
            if current and current["cancel_requested_at"] is not None and control is not None:
                await control.finalize_cancelled(job)
                items.append(ComputeJobRunItem(job_id=job_id, job_type=job_type, status="cancelled",
                                              detail="cancelled at a safe server boundary"))
                continue
            raise RuntimeError("project publication lease was lost before input deferral") from input_change
        except ComputeJobCancelled as exc:
            await connection.rollback()
            if control is None:
                raise RuntimeError("compute job cancellation requires durable runtime control") from exc
            await control.finalize_cancelled(job)
            items.append(
                ComputeJobRunItem(
                    job_id=job_id,
                    job_type=job_type,
                    status="cancelled",
                    detail="cancelled at a safe server boundary",
                )
            )
        except Exception as exc:
            await connection.rollback()
            if cancel_observed.is_set():
                raise RuntimeError(
                    "compute cancellation cleanup failed closed"
                ) from exc
            async def close_revoked(revocation, *, owned_job=job, monitor=cancel_monitor,
                                    stop_requested=cancel_monitor_stop):
                # The output transaction has already rolled back. The dedicated
                # owner can only retire its current claim, not publish any work.
                await _stop_cancellation_monitor(monitor, stop_requested=stop_requested)
                try:
                    async with connection.cursor() as cleanup_cur:
                        await cleanup_cur.execute("set local lock_timeout='250ms'")
                        await close_revoked_sfh_claim(cleanup_cur, owned_job, revocation)
                    await connection.commit()
                except BaseException:
                    await connection.rollback()
                    raise
                return "dead"

            if type(exc) is ScheduledSfhActorRevoked and close_revoked_sfh_claim is not None:
                status = await close_revoked(exc)
            elif authorize_job is not None:
                # Serialize identity validation and failure publication. A separate
                # progress connection while this row is locked would deadlock;
                # this exact-authority path needs only failed/last_error output.
                try:
                    async with connection.cursor() as failure_cur:
                        await failure_cur.execute(
                            "select job_id from business_compute_jobs where job_id=%s for update",
                            (job_id,),
                        )
                        if await failure_cur.fetchone() is None:
                            raise RuntimeError("authorized failure job disappeared")
                        await require_authorized(failure_cur, job)
                        status = await fail_flow_job(
                            failure_cur, job, exc, retry_delay_seconds=retry_delay_seconds,
                        )
                        await require_authorized(failure_cur, job)
                    await connection.commit()
                except ScheduledSfhActorRevoked as revocation:
                    await connection.rollback()
                    if close_revoked_sfh_claim is None:
                        raise
                    status = await close_revoked(revocation)
                except BaseException:
                    await connection.rollback()
                    raise
            else:
                if control is not None:
                    try:
                        await checkpoint_job(job, stage="failed", current=1, total=1)
                    except ComputeJobCancelled:
                        await control.finalize_cancelled(job)
                        items.append(
                            ComputeJobRunItem(
                                job_id=job_id,
                                job_type=job_type,
                                status="cancelled",
                                detail="cancelled at a safe server boundary",
                            )
                        )
                        continue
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
                    job_id=job_id,
                    job_type=job_type,
                    status=status,
                    detail=str(exc)[:1000],
                )
            )
        finally:
            try:
                if cancel_wait_task is not None:
                    cancel_wait_task.cancel()
                    try:
                        await cancel_wait_task
                    except asyncio.CancelledError:
                        pass
                await _stop_cancellation_monitor(
                    cancel_monitor,
                    stop_requested=cancel_monitor_stop,
                    suppress_errors=True,
                )
            finally:
                job.pop("_deferred_prepared", None)
                reset_job_runtime_control(control_token)
                # Transaction-start timestamps hide time spent inside a handler.
                # Measure each attempt without logging business data or identifiers.
                outcome = items[-1].status if len(items) > completed_before_attempt else ("deferred" if deferred else "interrupted")
                print(json.dumps({
                    "event": "compute_job_finished",
                    "job_type": job_type if job_type in PERSISTED_OUTPUT_HANDLERS else "unregistered",
                    "status": outcome,
                    "elapsed_ms": round((time.perf_counter() - attempt_started) * 1000, 3),
                }, separators=(",", ":")), flush=True)
    from .source_flow_publication import finish_ready_source_flows

    if authorize_job is None:
        await finish_ready_source_flows(connection, target_job_ids=clean_targets or ((clean_target,) if clean_target else ()))
    elif all(item.status == "succeeded" for item in items):
        # Finalization opens its own transactions. Nest them in one guarded
        # transaction so a late rejection also rolls back publication metadata.
        async with connection.transaction():
            async with connection.cursor() as cur:
                await require_authorized(cur, None)
                await finish_ready_source_flows(connection, target_job_ids=clean_targets)
                await require_authorized(cur, None)
    return ComputeJobRunResponse(
        attempted=len(items),
        completed=sum(item.status == "succeeded" for item in items),
        failed=sum(item.status in {"failed", "dead"} for item in items),
        items=items,
    )


async def _dead_letter_expired_compute_jobs(
    cur: Any,
    *,
    target_job_ids: Sequence[str] = (),
) -> None:
    from .job_control import finalize_expired_cancellations

    # A vanished owner cannot acknowledge a requested cancellation. Preserve
    # that terminal intent before propagating failure to its old dependents.
    await finalize_expired_cancellations(cur, target_job_ids=target_job_ids)
    clean_targets = tuple(
        str(job_id or "").strip() for job_id in target_job_ids
    )
    target_clause = "and job_id=any(%s::text[])" if clean_targets else ""
    params: tuple[Any, ...] = (list(clean_targets),) if clean_targets else ()
    await cur.execute(
        f"""
        update business_compute_jobs
        set status='dead',finished_at=clock_timestamp(),
            last_error=coalesce(nullif(last_error,''),'compute retry budget exhausted'),
            lease_owner=null,lease_token=null,lease_expires_at=null
        where cancel_requested_at is null and attempts >= max_attempts
          and (status in ('queued','failed') or
            (status in ('leased','running') and lease_expires_at <= clock_timestamp()))
          {target_clause}
        """,
        params,
    )
    await cur.execute(
        f"""
        update business_compute_jobs dependent
        set status='dead',finished_at=clock_timestamp(),
            last_error=coalesce(nullif(last_error,''),'upstream compute dependency did not succeed'),
            lease_owner=null,lease_token=null,lease_expires_at=null
        where (dependent.status in ('queued','failed') or
          (dependent.status in ('leased','running') and dependent.lease_expires_at<=clock_timestamp()))
          and dependent.cancel_requested_at is null
          {target_clause.replace("job_id", "dependent.job_id")}
          and exists (
            select 1
            from business_compute_jobs dependency
            where dependency.operation_id=dependent.operation_id
              and {_compute_job_dependency_order_sql("dependency.job_type")}
                  < {_compute_job_dependency_order_sql("dependent.job_type")}
              and dependency.status in ('dead','cancelled')
              and not {_coalesced_dependency_sql(require_success=False)}
          )
        """,
        params,
    )


def _json_list_value(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        parsed = json.loads(value or "[]")
        return list(parsed) if isinstance(parsed, list) else []
    return []


async def run_compute_projection_worker(
    dsn: str,
    *,
    max_jobs: int = 50,
    poll_interval_seconds: float = 0.25,
    lease_seconds: int = 60,
    retry_delay_seconds: int = 5,
    worker_id: str = "",
    stop_event: asyncio.Event | None = None,
) -> None:
    """Continuously drain the durable compute queue through the shipping lease path."""
    clean_dsn = str(dsn or "").strip()
    if not clean_dsn:
        raise ValueError("BUSINESS_DB_DSN is required")
    from .job_control import PostgresJobRuntimeControl
    from .postgres_pool import AsyncPostgresPool

    pool_max = max(2, int(os.environ.get("BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE", "8")))
    pool_timeout = max(
        0.1,
        float(os.environ.get("BUSINESS_API_POSTGRES_ASYNC_POOL_TIMEOUT_SECONDS", "5")),
    )
    pool = AsyncPostgresPool(
        clean_dsn,
        min_size=1,
        max_size=pool_max,
        timeout_seconds=pool_timeout,
        name="costflow-projection-worker",
    )
    stopping = stop_event or asyncio.Event()
    clean_worker_id = str(worker_id or "").strip() or f"projection-worker-{uuid.uuid4().hex}"
    control = PostgresJobRuntimeControl(pool, lease_seconds=lease_seconds)

    async def queue_required_bootstrap() -> tuple[str, ...]:
        connection = await pool.acquire()
        async with connection as conn:
            async with conn.cursor() as cur:
                queued = await ensure_required_projection_bootstrap_jobs(cur)
                await _coalesce_source_recovery_projects(cur)
            await conn.commit()
        return queued

    def publish_bootstrap(queued: tuple[str, ...]) -> None:
        if not queued:
            return
        print(
            json.dumps(
                {
                    "event": "required_projection_bootstrap_queued",
                    "worker_id": clean_worker_id,
                    "job_types": list(queued),
                },
                separators=(",", ":"),
            ),
            flush=True,
        )

    # The pool's lanes share one recovery check. Ordinary queue polling stays
    # live on the other lanes even during a large historical coverage read.
    checking_bootstrap = False
    bootstrap_checked_since_work = True
    next_bootstrap_check = 0.0

    async def check_bootstrap_once():
        nonlocal checking_bootstrap, bootstrap_checked_since_work, next_bootstrap_check
        checking_bootstrap = True
        # Set before awaiting so work completed concurrently is not lost.
        bootstrap_checked_since_work = True
        started = time.monotonic()
        try:
            return await queue_required_bootstrap()
        finally:
            finished = time.monotonic()
            next_bootstrap_check = finished + min(300.0, max(5.0, 4 * (finished - started)))
            checking_bootstrap = False

    async def drain_lane(index: int) -> None:
        nonlocal bootstrap_checked_since_work
        lane_worker_id = f"{clean_worker_id}:{index + 1}"
        while not stopping.is_set():
            connection = await pool.acquire()
            async with connection as conn:
                result = await run_compute_projection_jobs(
                    conn,
                    max_jobs=max_jobs,
                    worker_id=lane_worker_id,
                    lease_seconds=lease_seconds,
                    retry_delay_seconds=retry_delay_seconds,
                    control=control,
                )
            if result.attempted:
                bootstrap_checked_since_work = False
                if any(item.job_type == VENDOR_RESOLUTION_JOB_TYPE and item.status == "succeeded"
                       for item in result.items):
                    connection = await pool.acquire()
                    async with connection as conn, conn.cursor() as cur:
                        publish_bootstrap(await _recover_unclaimed_supplier_inputs(cur))
                        await conn.commit()
                print(
                    json.dumps(
                        {
                            "event": "compute_jobs_drained",
                            "worker_id": lane_worker_id,
                            "attempted": result.attempted,
                            "completed": result.completed,
                            "failed": result.failed,
                        },
                        separators=(",", ":"),
                    ),
                    flush=True,
                )
                continue
            if not checking_bootstrap and _projection_bootstrap_recheck_due(
                checked_since_work=bootstrap_checked_since_work,
                next_check=next_bootstrap_check,
            ):
                bootstrap_jobs = await check_bootstrap_once()
                if bootstrap_jobs:
                    publish_bootstrap(bootstrap_jobs)
                    continue
            try:
                await asyncio.wait_for(
                    stopping.wait(),
                    timeout=max(0.05, float(poll_interval_seconds)),
                )
            except TimeoutError:
                pass

    tasks: list[asyncio.Task[None]] = []
    try:
        from types import SimpleNamespace

        from .cost_code_projection_jobs import ensure_bundled_cost_codes

        await ensure_bundled_cost_codes(SimpleNamespace(_dsn=clean_dsn, _pool=pool))
        publish_bootstrap(await check_bootstrap_once())
        # Each execution needs a spare pooled connection for cancellation and
        # heartbeats; a configured pool of two therefore runs one lane.
        lane_count = min(_compute_worker_concurrency(), pool_max // 2)
        tasks = [asyncio.create_task(drain_lane(index)) for index in range(lane_count)]
        await asyncio.gather(*tasks)
    finally:
        stopping.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the CostFlow projection job executor")
    parser.add_argument("--loop", action="store_true", help="continuously drain queued jobs")
    parser.add_argument("--max-jobs", type=int, default=50)
    parser.add_argument("--poll-interval-seconds", type=float, default=0.25)
    parser.add_argument("--lease-seconds", type=int, default=60)
    parser.add_argument("--retry-delay-seconds", type=int, default=5)
    args = parser.parse_args(argv)
    if not args.loop:
        parser.error("--loop is required")

    stopping = asyncio.Event()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stopping.set)
            except (NotImplementedError, RuntimeError):
                pass
        await run_compute_projection_worker(
            os.environ.get("BUSINESS_DB_DSN", ""),
            max_jobs=args.max_jobs,
            poll_interval_seconds=args.poll_interval_seconds,
            lease_seconds=args.lease_seconds,
            retry_delay_seconds=args.retry_delay_seconds,
            stop_event=stopping,
        )

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

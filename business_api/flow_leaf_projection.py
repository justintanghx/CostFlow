"""Qt-free adapter from authoritative PostgreSQL rows to SplitEngine leaves."""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import multiprocessing
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any

from costflow.constants import (
    FLOW_PROJECTION_COPY_BUFFER_BYTES,
    FLOW_PROJECTION_LEAF_INSERT_BATCH_SIZE,
    FLOW_PROJECTION_MAX_SHARD_ROWS,
    FLOW_PROJECTION_PARALLEL_THRESHOLD,
    FLOW_PROJECTION_REUSED_SOURCE_KEYS,
    FLOW_PROJECTION_WORKER_LIMIT,
)
from costflow.cost_code import CostCodeEntry, CostCodeIndex, classify_level
from costflow.paths import (
    linux_cgroup_cpu_max_path,
    linux_cgroup_cpuset_effective_path,
)
from costflow.project_map import (
    Project,
    ProjectIndex,
    ProjectResolver,
    VendorResolver,
    recognize_split_project,
    retained_project_evidence,
)
from costflow.schema import Record, record_id_for_key, split_multi_token
from costflow.services.contract_index import ContractIndex, _dedup_ledger_contracts
from costflow.services.contract_matching import LedgerContract
from costflow.services.contract_source_records import source_contract_packet_from_raw
from costflow.services.project_directory_authority import (
    project_from_master_row as _project_from_row,
)
from costflow.services.project_directory_authority import project_source_alias_owners
from costflow.services.retained_recognition import apply_retained_recognition
from costflow.split_engine import SplitEngine, SplitRow

from .job_control import checkpoint_job

ORG_ID = "local"
# Project only the approved merchant evidence. FLOW and supplier jobs bind
# the same evidence without sending entire Ramp records to workers.
RAMP_SUPPLIER_EVIDENCE_SQL = """case when source.source_key='ramp' then jsonb_build_object(
    'form_key',source.source_form_key,
    'canonical_fields', jsonb_build_object(
        'user',source.raw_json::jsonb #>> '{canonical_fields,user}',
        'memo',source.raw_json::jsonb #>> '{canonical_fields,memo}',
        'line_memo',source.raw_json::jsonb #>> '{canonical_fields,line_memo}',
        'merchant_name',source.raw_json::jsonb #>> '{canonical_fields,merchant_name}',
        'ramp_category',source.raw_json::jsonb #>> '{canonical_fields,ramp_category}'),
    'raw_values', jsonb_build_object(
        'Header Memo',source.raw_json::jsonb #>> '{raw_values,Header Memo}',
        'Merchant Name',source.raw_json::jsonb #>> '{raw_values,Merchant Name}',
        'Intacct Vendor',source.raw_json::jsonb #>> '{raw_values,Intacct Vendor}',
        'Accounting Merchant',source.raw_json::jsonb #>> '{raw_values,Accounting Merchant}',
        'Intacct Vendor ID',source.raw_json::jsonb #>> '{raw_values,Intacct Vendor ID}'))
    end"""
LEAF_INSERT_BATCH_SIZE = FLOW_PROJECTION_LEAF_INSERT_BATCH_SIZE
COPY_BUFFER_BYTES = FLOW_PROJECTION_COPY_BUFFER_BYTES
PROJECTION_PARALLEL_THRESHOLD = FLOW_PROJECTION_PARALLEL_THRESHOLD
PROJECTION_WORKER_LIMIT = FLOW_PROJECTION_WORKER_LIMIT
PROJECTION_MAX_SHARD_ROWS = FLOW_PROJECTION_MAX_SHARD_ROWS
_PROJECTION_POOLS: tuple[ProcessPoolExecutor, ...] = ()
_PROJECTION_POOL_WORKERS = 0
_PROJECTION_POOL_AUTHORITY_KEY = ""
_PROJECTION_CANCEL_EVENT: Any = None
_PROJECTION_PROGRESS_VALUES: tuple[Any, ...] = ()
_PROJECTION_RUN_LOCK: asyncio.Lock | None = None
_PROJECTION_RUN_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
_PROJECTION_RUN_LOCK_GUARD = threading.Lock()
_PROJECTION_RUN_WAITERS = 0
_WORKER_ENGINE: SplitEngine | None = None
_WORKER_VENDOR_RESOLVER: VendorResolver | None = None
_WORKER_PROJECT_IDENTITIES: dict[str, dict[str, Any]] = {}
_WORKER_PROJECT_INDEX: ProjectIndex | None = None
_WORKER_CANCEL_EVENT: Any = None
_WORKER_PROGRESS_VALUE: Any = None


@dataclass(frozen=True)
class FlowLeafProjectionRow:
    org_id: str
    source_key: str
    record_key: str
    record_id: int
    row_id: str
    parent_row_id: str | None
    level: int
    sort_order: int
    is_leaf: bool
    project_name: str
    cost_code: str
    recognized_project_id: str
    recognized_project_state: str
    recognized_project_name: str
    recognized_cost_code: str
    recognized_cost_code_state: str
    recognized_cost_code_desc: str
    split_amount: float
    split_basis: str
    warning_flags: tuple[str, ...]
    is_user_modified: bool
    source_batch_id: str
    output_revision: int
    amount_origin: str = "legacy_unknown"
    attribution_locked: bool = False
    protected_fields: tuple[str, ...] = ()
    contract_allocation: dict[str, Any] = field(default_factory=dict)
    historical_contract_reset: bool = False
    automatic_contract_attribution: bool = False


@dataclass(frozen=True)
class ProjectionCopyBatch:
    """Compact worker result ready for one transactional PostgreSQL COPY."""

    row_count: int
    chunks: tuple[bytes, ...]


_PACKED_MANUAL_ROW_FIELDS = (
    "row_id",
    "record_id",
    "record_key",
    "parent_row_id",
    "level",
    "sort_order",
    "project_name",
    "cost_code",
    "split_amount",
    "recognized_project_id",
    "recognized_project_state",
    "recognized_project_name",
    "recognized_cost_code",
    "recognized_cost_code_state",
    "recognized_cost_code_desc",
    "split_basis",
    "warning_flags",
    "is_user_modified",
    "is_deleted",
    "leaf_overrides_json",
    "has_manual_contract_override",
    "contract_override_raw_json",
    "raw_json",
)
PackedManualProjectionRow = tuple[Any, ...]


async def rebuild_flow_leaf_projection(
    cur: Any,
    *,
    source_key: str,
    output_revision: int,
    job: dict[str, Any] | None = None,
) -> int:
    """Replace the scoped automatic SplitEngine tree in the caller's transaction."""
    source_records = source_record_scope(job or {})
    sources = await _source_rows(
        cur,
        source_key=source_key,
        source_records=source_records,
    )
    if source_records is not None:
        if not source_records:
            return 0
    if not sources:
        if source_records is not None:
            source_keys, record_keys = zip(*source_records, strict=True)
            await cur.execute(
                """with scoped(source_key,record_key) as (
                  select * from unnest(%s::text[], %s::text[])
                )
                delete from business_flow_projection_leaf_rows target
                using scoped
                where target.source_key=scoped.source_key
                  and target.record_key=scoped.record_key""",
                (list(source_keys), list(record_keys)),
            )
        else:
            await cur.execute(
                """delete from business_flow_projection_leaf_rows
                where (%s='' or source_key=%s)""",
                (source_key, source_key),
            )
        return 0
    return await _project_source_rows(cur, sources, source_key=source_key, source_records=source_records,
                                      output_revision=output_revision, job=job)


async def _project_source_rows(cur, sources, *, source_key, source_records, output_revision, job, staging=False):
    """Use the same allocation and cell merge for live projection and dictionary candidates."""
    target = {"table_name": "costflow_cost_code_projection_candidates"} if staging else {}
    from .contract_reset_plan import bind_reset_sources
    await bind_reset_sources(cur, job or {}, sources)
    manual_by_key, manual_by_record_id = await _manual_rows(
        cur,
        sources=sources,
        full_scope=source_records is None and not source_key,
    )
    runtime_job = job or {}
    total_sources = max(1, len(sources))
    project_rows = await _project_authority_rows(cur, include_original_names=True)
    from costflow.services.source_flow_details import source_project_captions

    declared = source_project_captions(sources, declared_only=True)
    project_rows.extend({"original_name": value, "door_evidence": value in declared}
                        for value in sorted(source_project_captions(sources)))
    _project_index, project_identities = _project_recognition_authority_from_rows(project_rows)
    cost_code_rows = await _cost_code_rows(cur)
    vendor_rows = await _vendor_authority_rows(cur)
    contract_rows = await _contract_authority_rows(cur)
    source_bound = any("_source_contract" in _json_dict(row.get("contract_raw_json")) for row in contract_rows)
    if source_bound:
        from .flow_contract_scope import expand_payment_scope, prepare_flow_scope
        scope_engine, scope_resolver = _projection_engine_from_rows(project_rows=project_rows,
            cost_code_rows=cost_code_rows,vendor_rows=vendor_rows,contract_rows=contract_rows)
        await _run_projection_thread(prepare_flow_scope, sources, manual_by_key, manual_by_record_id,
                                     scope_engine, scope_resolver)
        if source_records is not None or source_key:
            selected = {(s["source_key"],s["record_key"]) for s in sources}
            membership = [(s["source_key"],s["record_key"],row.project_id,detail.supplier_key,row.contract_id)
                          for s in sources for detail in s.get("_effective_scope_details", ())
                          for row in s.get("_scope_allocations", ())
                          if row.contract_id and row.source_item_id == detail.source_item_id]
            related = await expand_payment_scope(cur,tuple(sorted(selected)),membership)
            peers = tuple(key for key in related if key not in selected)
            if peers:
                other = await _source_rows(cur,source_key="",source_records=peers)
                by_key, by_id = await _manual_rows(cur,sources=other,full_scope=False)
                await _run_projection_thread(prepare_flow_scope, [*sources, *other], manual_by_key | by_key,
                                             manual_by_record_id | by_id, scope_engine, scope_resolver)
    manual_sources: list[tuple[int, dict[str, Any]]] = []
    manual_rows_by_index: dict[int, list[dict[str, Any]]] = {}
    automatic_sources: list[tuple[int, dict[str, Any]]] = []
    for index, source in enumerate(sources):
        uses_source_rules = _source_bound_rules(source, source_bound)
        if uses_source_rules:
            from costflow.integrations.source_flow_evidence import source_currency_blocking_reason

            # Evidence is checked against the untouched source, not a user's
            # editable amount/project. Missing evidence is not a currency veto.
            source["_source_currency_blocked"] = source_currency_blocking_reason(
                source.get("_original_source") or source
            )
            from costflow.integrations.original_form_input_status import bind_original_form_input
            from costflow.services.original_form_input_summary import TOTAL_CHANGED_REASONS
            bound = bind_original_form_input(source.get("_original_source") or source)
            source["_source_total_changed"] = next((reason for reason in bound.reasons
                                                    if reason in TOTAL_CHANGED_REASONS), "")
        record = _record_from_source(source)
        persisted = manual_by_key.get(record.record_key) or manual_by_record_id.get(
            record.record_id
        )
        if persisted and _reuse_persisted_tree(source, persisted, source_bound=uses_source_rules):
            manual_sources.append((index, source))
            manual_rows_by_index[index] = persisted
        else:
            automatic_sources.append((index, source))

    progress_state: dict[str, Any] = {
        "stage": "flow_leaf_projection",
        "current": 0,
        "total": total_sources,
    }
    projection_worker_count = max(
        _projection_worker_count(len(automatic_sources)),
        _projection_worker_count(len(manual_sources)),
    )
    copy_batch_queue: asyncio.Queue[ProjectionCopyBatch | None] | None = None
    if callable(getattr(cur, "copy", None)) and projection_worker_count > 1:
        copy_batch_queue = asyncio.Queue(maxsize=projection_worker_count * 2)

    async def project_batches() -> tuple[
        dict[int, list[FlowLeafProjectionRow]],
        tuple[ProjectionCopyBatch, ...],
        dict[int, list[FlowLeafProjectionRow]],
        tuple[ProjectionCopyBatch, ...],
    ]:
        automatic_projection_by_index, automatic_copy_batches = await _automatic_projection_batches(
            automatic_sources,
            project_rows=project_rows,
            cost_code_rows=cost_code_rows,
            vendor_rows=vendor_rows,
            contract_rows=contract_rows,
            project_identities=project_identities,
            output_revision=output_revision,
            sequential_engine=None,
            sequential_vendor_resolver=None,
            job=runtime_job,
            progress_current_offset=0,
            progress_total=total_sources,
            progress_state=progress_state,
            copy_batch_sink=(copy_batch_queue.put if copy_batch_queue is not None else None),
        )
        if copy_batch_queue is not None:
            for batch in automatic_copy_batches:
                await copy_batch_queue.put(batch)
            automatic_pending_rows = [
                row
                for index in range(len(sources))
                for row in automatic_projection_by_index.get(index, ())
            ]
            if automatic_pending_rows:
                await copy_batch_queue.put(_projection_copy_batch(automatic_pending_rows))

        manual_projection_by_index: dict[int, list[FlowLeafProjectionRow]] = {}
        manual_copy_batches: tuple[ProjectionCopyBatch, ...] = ()
        if manual_sources:
            automatic_manual_rows, manual_copy_batches = await _automatic_projection_batches(
                manual_sources,
                project_rows=project_rows,
                cost_code_rows=cost_code_rows,
                vendor_rows=vendor_rows,
                contract_rows=contract_rows,
                project_identities=project_identities,
                output_revision=output_revision,
                sequential_engine=None,
                sequential_vendor_resolver=None,
                manual_rows_by_index=manual_rows_by_index,
                job=runtime_job,
                progress_current_offset=len(automatic_sources),
                progress_total=total_sources,
                progress_state=progress_state,
                copy_batch_sink=(copy_batch_queue.put if copy_batch_queue is not None else None),
            )
            if automatic_manual_rows:
                for index, source in manual_sources:
                    record = _record_from_source(source)
                    manual_rows = _manual_projection_rows(
                        source,
                        record_id=record.record_id,
                        manual_rows=manual_rows_by_index[index],
                        output_revision=output_revision,
                    )
                    manual_projection_by_index[index] = _merge_manual_projection_rows(
                        automatic_manual_rows.get(index, []),
                        manual_rows,
                        deleted_row_ids=_deleted_manual_row_ids(manual_rows_by_index[index]),
                        automatic_amount_ids=_automatic_amount_ids(manual_rows_by_index[index]),
                        native_source=source,
                        scope_recomputed="_scope_allocations" in source,
                        source_bound=_source_bound_rules(source, source_bound),
                        expense_index=scope_engine.cost_code_index if source_bound else None,
                        project_index=_project_index,
                        original_project=(source.get("_original_source") or source).get("sw_project_addr", ""),
                        project_identities=project_identities,
                    )
                    manual_projection_by_index[index] = annotate_manual_source_amounts(
                        manual_projection_by_index[index], source.get("amount"))
        if copy_batch_queue is not None:
            for batch in manual_copy_batches:
                await copy_batch_queue.put(batch)
            manual_pending_rows = [
                row
                for index in range(len(sources))
                for row in manual_projection_by_index.get(index, ())
            ]
            if manual_pending_rows:
                await copy_batch_queue.put(_projection_copy_batch(manual_pending_rows))
            await copy_batch_queue.put(None)
        return (
            automatic_projection_by_index,
            automatic_copy_batches,
            manual_projection_by_index,
            manual_copy_batches,
        )

    projection_task = asyncio.create_task(project_batches())
    if staging:
        # The caller just created the empty transaction-local candidate table.
        delete_task = asyncio.get_running_loop().create_future()
        delete_task.set_result(None)
    elif source_records is not None:
        source_keys, record_keys = zip(*source_records, strict=True)
        delete_task = asyncio.create_task(
            cur.execute(
                """with scoped(source_key,record_key) as (
                  select * from unnest(%s::text[], %s::text[])
                )
                delete from business_flow_projection_leaf_rows target
                using scoped
                where target.source_key=scoped.source_key
                  and target.record_key=scoped.record_key""",
                (list(source_keys), list(record_keys)),
            )
        )
    else:
        delete_task = asyncio.create_task(
            cur.execute(
                """delete from business_flow_projection_leaf_rows
                where (%s='' or source_key=%s)""",
                (source_key, source_key),
            )
        )
    if copy_batch_queue is not None:
        persist_task: asyncio.Task[int] | None = None
        pipeline_tasks: set[asyncio.Task[Any]] = {projection_task, delete_task}
        try:
            while pipeline_tasks:
                completed, pipeline_tasks = await asyncio.wait(
                    pipeline_tasks,
                    timeout=0.15,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in completed:
                    if task.cancelled():
                        raise asyncio.CancelledError
                    if (error := task.exception()) is not None:
                        raise error
                if delete_task.done() and persist_task is None:
                    await delete_task
                    persist_task = asyncio.create_task(
                        _persist_leaf_rows(
                            cur,
                            [],
                            copy_batch_queue=copy_batch_queue,
                            **target,
                        )
                    )
                    pipeline_tasks.add(persist_task)
                if projection_task.done() and not delete_task.done():
                    await checkpoint_job(
                        runtime_job,
                        stage="flow_leaf_projection_delete",
                        current=int(progress_state["current"]),
                        total=total_sources,
                    )
                elif persist_task is not None and not persist_task.done() and projection_task.done():
                    await checkpoint_job(
                        runtime_job,
                        stage="flow_leaf_projection_persist",
                        current=int(progress_state["current"]),
                        total=total_sources,
                    )
        except BaseException as exc:
            cleanup_tasks = [projection_task, delete_task]
            if persist_task is not None:
                cleanup_tasks.append(persist_task)
            for task in cleanup_tasks:
                if not task.done():
                    task.cancel()
            cleanup_results = await asyncio.gather(*cleanup_tasks, return_exceptions=True)
            cleanup_error = next(
                (
                    result
                    for result in cleanup_results
                    if isinstance(result, BaseException)
                    and not isinstance(result, asyncio.CancelledError)
                    and result is not exc
                ),
                None,
            )
            if cleanup_error is not None:
                raise cleanup_error from exc
            raise
        if persist_task is None:
            raise RuntimeError("projection COPY did not start after scoped delete")
        await projection_task
        persisted = await persist_task
        await checkpoint_job(
            runtime_job,
            stage="flow_leaf_projection",
            current=total_sources,
            total=total_sources,
        )
        return persisted
    pipeline_tasks = {projection_task, delete_task}
    try:
        while pipeline_tasks:
            if projection_task.done() and not delete_task.done():
                await checkpoint_job(
                    runtime_job,
                    stage="flow_leaf_projection_delete",
                    current=int(progress_state["current"]),
                    total=total_sources,
                )
            completed, pipeline_tasks = await asyncio.wait(
                pipeline_tasks,
                timeout=0.15,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in completed:
                if task.cancelled():
                    raise asyncio.CancelledError
                if (error := task.exception()) is not None:
                    raise error
    except BaseException as exc:
        for task in pipeline_tasks:
            task.cancel()
        cleanup_results = await asyncio.gather(
            projection_task,
            delete_task,
            return_exceptions=True,
        )
        cleanup_error = next(
            (
                result
                for result in cleanup_results
                if isinstance(result, BaseException)
                and not isinstance(result, asyncio.CancelledError)
                and result is not exc
            ),
            None,
        )
        if cleanup_error is not None:
            raise cleanup_error from exc
        raise
    await delete_task
    (
        automatic_projection_by_index,
        automatic_copy_batches,
        manual_projection_by_index,
        manual_copy_batches,
    ) = await projection_task
    projection_rows_by_index = {
        **automatic_projection_by_index,
        **manual_projection_by_index,
    }
    pending_rows = [
        row for index in range(len(sources)) for row in projection_rows_by_index.get(index, ())
    ]
    persist_task = asyncio.create_task(
        _persist_leaf_rows(
            cur,
            pending_rows,
            copy_batches=automatic_copy_batches + manual_copy_batches,
            **target,
        )
    )
    try:
        while not persist_task.done():
            await checkpoint_job(
                runtime_job,
                stage="flow_leaf_projection_persist",
                current=total_sources,
                total=total_sources,
            )
            await asyncio.wait({persist_task}, timeout=0.15)
        persisted = await persist_task
    except BaseException as exc:
        persist_task.cancel()
        (cleanup_result,) = await asyncio.gather(persist_task, return_exceptions=True)
        if (
            isinstance(cleanup_result, BaseException)
            and not isinstance(cleanup_result, asyncio.CancelledError)
            and cleanup_result is not exc
        ):
            raise cleanup_result from exc
        raise
    await checkpoint_job(
        runtime_job,
        stage="flow_leaf_projection",
        current=total_sources,
        total=total_sources,
    )
    return persisted


async def stage_cost_code_projection_candidates(
    cur: Any,
    *,
    job: dict[str, Any],
) -> int:
    """Compute all automatic leaves into a disposable candidate table without publishing."""
    sources = await _source_rows(cur, source_key="")
    await cur.execute(
        """create temporary table costflow_cost_code_source_snapshot(
          source_key text not null,record_key text not null,revision bigint not null,
          primary key(source_key,record_key)
        ) on commit drop"""
    )
    if sources:
        await cur.execute(
            """insert into costflow_cost_code_source_snapshot(
              source_key,record_key,revision
            ) select * from unnest(%s::text[],%s::text[],%s::bigint[])""",
            (
                [_text(row.get("source_key")) for row in sources],
                [_text(row.get("record_key")) for row in sources],
                [_int(row.get("revision")) for row in sources],
            ),
        )
    await cur.execute(
        """create temporary table costflow_cost_code_projection_candidates
        on commit drop as
        select * from business_flow_projection_leaf_rows with no data"""
    )
    if not sources:
        return 0
    manual_by_key, manual_by_record_id = await _manual_rows(
        cur,
        sources=sources,
        manual_only=True,
        full_scope=True,
    )
    automatic_sources: list[tuple[int, dict[str, Any]]] = []
    for index, source in enumerate(sources):
        record = _record_from_source(source)
        if manual_by_key.get(record.record_key) or manual_by_record_id.get(record.record_id):
            continue
        automatic_sources.append((index, source))
    project_rows = await _project_authority_rows(cur, include_original_names=True)
    from costflow.services.source_flow_details import source_project_captions

    declared = source_project_captions(sources, declared_only=True)
    project_rows.extend({"original_name": value, "door_evidence": value in declared}
                        for value in sorted(source_project_captions(sources)))
    _project_index, project_identities = _project_recognition_authority_from_rows(project_rows)
    cost_code_rows = await _cost_code_rows(cur)
    vendor_rows = await _vendor_authority_rows(cur)
    contract_rows = await _contract_authority_rows(cur)
    source_contracts = any("_source_contract" in _json_dict(row.get("contract_raw_json")) for row in contract_rows)
    if source_contracts or any(_source_bound_rules(source) for source in sources):
        await _project_source_rows(cur, sources, source_key="", source_records=None, output_revision=0, job=job, staging=True)
        job["_cost_code_cell_merge"] = True
        job["_cost_code_contract_inputs"] = source_contracts
        return len(sources)
    projected, copy_batches = await _automatic_projection_batches(
        automatic_sources,
        project_rows=project_rows,
        cost_code_rows=cost_code_rows,
        vendor_rows=vendor_rows,
        contract_rows=contract_rows,
        project_identities=project_identities,
        output_revision=0,
        sequential_engine=None,
        sequential_vendor_resolver=None,
        job=job,
        progress_current_offset=0,
        progress_total=len(sources),
    )
    rows = [row for index in range(len(sources)) for row in projected.get(index, ())]
    await _persist_leaf_rows(
        cur,
        rows,
        copy_batches=copy_batches,
        table_name="costflow_cost_code_projection_candidates",
    )
    await checkpoint_job(
        job, stage="cost_code_scan_compute", current=len(sources), total=len(sources)
    )
    return len(sources)


async def _run_inline_projection_chunk(payload):
    return await _run_projection_thread(_project_automatic_chunk, payload)


async def _run_projection_thread(function, *args):
    """Keep DB/control tasks responsive and drain owned work before rollback."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


async def _automatic_projection_batches(
    sources: list[tuple[int, dict[str, Any]]],
    *,
    project_rows: list[dict[str, Any]],
    cost_code_rows: list[dict[str, Any]],
    vendor_rows: list[dict[str, Any]],
    contract_rows: list[dict[str, Any]],
    project_identities: dict[str, dict[str, Any]],
    output_revision: int,
    sequential_engine: SplitEngine | None,
    sequential_vendor_resolver: VendorResolver | None,
    manual_rows_by_index: dict[int, list[dict[str, Any]]] | None = None,
    job: dict[str, Any] | None = None,
    progress_current_offset: int = 0,
    progress_total: int | None = None,
    progress_state: dict[str, Any] | None = None,
    copy_batch_sink: Callable[[ProjectionCopyBatch], Awaitable[None]] | None = None,
) -> tuple[dict[int, list[FlowLeafProjectionRow]], tuple[ProjectionCopyBatch, ...]]:
    if not sources:
        return {}, ()
    worker_count = _projection_worker_count(len(sources))
    progress_denominator = max(
        1,
        int(progress_total or (progress_current_offset + len(sources))),
    )
    if worker_count == 1:
        if sequential_engine is None:
            sequential_engine, sequential_vendor_resolver = _projection_engine_from_rows(
                project_rows=project_rows,
                cost_code_rows=cost_code_rows,
                vendor_rows=vendor_rows,
                contract_rows=contract_rows,
            )
        if sequential_vendor_resolver is None:
            raise RuntimeError("projection vendor resolver is unavailable")
        if progress_state is not None:
            progress_state.update(
                stage="flow_leaf_projection",
                current=progress_current_offset,
                total=progress_denominator,
            )
        await checkpoint_job(
            job or {},
            stage="flow_leaf_projection",
            current=progress_current_offset,
            total=progress_denominator,
        )
        projected: dict[int, list[FlowLeafProjectionRow]] = {}
        completed_sources = 0
        for offset in range(0, len(sources), PROJECTION_MAX_SHARD_ROWS):
            chunk = sources[offset : offset + PROJECTION_MAX_SHARD_ROWS]
            projected.update(
                await _run_inline_projection_chunk(
                    (
                        chunk,
                        project_rows,
                        cost_code_rows,
                        vendor_rows,
                        contract_rows,
                        project_identities,
                        output_revision,
                        sequential_engine,
                        sequential_vendor_resolver,
                    )
                )
            )
            completed_sources += len(chunk)
            if progress_state is not None:
                progress_state.update(
                    stage="flow_leaf_projection",
                    current=progress_current_offset + completed_sources,
                    total=progress_denominator,
                )
            await checkpoint_job(
                job or {},
                stage="flow_leaf_projection",
                current=progress_current_offset + completed_sources,
                total=progress_denominator,
            )
        return projected, ()
    loop = asyncio.get_running_loop()
    worker = (
        _project_initialized_manual_copy_chunk
        if manual_rows_by_index is not None
        else _project_initialized_automatic_copy_chunk
    )
    if copy_batch_sink is None:
        shards = [
            ((lane_index, 0), lane)
            for lane_index, lane in enumerate(_balanced_chunks(sources, worker_count))
        ]
    else:
        shards = _projection_shards(sources, worker_count)
    shard_by_key = dict(shards)
    shard_order = [key for key, _shard in shards]
    progress_base_by_key: dict[tuple[int, int], int] = {}
    lane_progress: dict[int, int] = {}
    for key, shard in shards:
        lane_index, _part_index = key
        progress_base_by_key[key] = lane_progress.get(lane_index, 0)
        lane_progress[lane_index] = progress_base_by_key[key] + len(shard)
    futures: dict[asyncio.Future[Any], tuple[int, int]] = {}
    ready_batches: dict[tuple[int, int], ProjectionCopyBatch] = {}
    published_batches: list[ProjectionCopyBatch] = []
    pools: tuple[ProcessPoolExecutor, ...] | None = None
    async with _projection_run_guard():
        try:
            authority_key = _projection_authority_key(
                project_rows=project_rows,
                cost_code_rows=cost_code_rows,
                vendor_rows=vendor_rows,
                contract_rows=contract_rows,
                project_identities=project_identities,
            )
            pools = _get_projection_pools(
                worker_count,
                authority_key=authority_key,
                initializer_payload=(
                    project_rows,
                    cost_code_rows,
                    vendor_rows,
                    contract_rows,
                    project_identities,
                ),
            )
            _reset_projection_controls()

            def submit_shard(key: tuple[int, int]) -> None:
                lane_index, _part_index = key
                shard = shard_by_key[key]
                payload: tuple[Any, ...] = (shard, output_revision)
                if manual_rows_by_index is not None:
                    payload += (
                        {
                            source_index: _pack_manual_projection_rows(
                                manual_rows_by_index[source_index]
                            )
                            for source_index, _source in shard
                        },
                    )
                payload += (progress_base_by_key[key],)
                futures[
                    asyncio.wrap_future(
                        pools[lane_index].submit(worker, payload),
                        loop=loop,
                    )
                ] = key

            next_publish_index = 0
            next_submit_index = 0
            lookahead = max(worker_count, worker_count * 2)

            def fill_submission_window() -> None:
                nonlocal next_submit_index
                window_end = min(
                    len(shard_order),
                    next_publish_index + lookahead,
                )
                while next_submit_index < window_end:
                    submit_shard(shard_order[next_submit_index])
                    next_submit_index += 1

            fill_submission_window()
            if progress_state is not None:
                progress_state.update(
                    stage="flow_leaf_projection",
                    current=progress_current_offset,
                    total=progress_denominator,
                )
            await checkpoint_job(
                job or {},
                stage="flow_leaf_projection",
                current=progress_current_offset,
                total=progress_denominator,
            )
            published_sources = 0
            last_checkpoint_at = loop.time()
            while futures:
                completed, _pending = await asyncio.wait(
                    set(futures),
                    timeout=0.05,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for completed_future in sorted(completed, key=lambda item: futures[item]):
                    key = futures.pop(completed_future)
                    ready_batches[key] = completed_future.result()
                while (
                    next_publish_index < len(shard_order)
                    and shard_order[next_publish_index] in ready_batches
                ):
                    key = shard_order[next_publish_index]
                    batch = ready_batches.pop(key)
                    if copy_batch_sink is None:
                        published_batches.append(batch)
                    else:
                        await copy_batch_sink(batch)
                    next_publish_index += 1
                fill_submission_window()
                completed_sources = min(len(sources), _projection_progress())
                checkpoint_due = loop.time() - last_checkpoint_at >= 0.15
                if completed_sources > published_sources or checkpoint_due:
                    parallel_progress_ready = (
                        sum(_shared_value(progress) > 0 for progress in _PROJECTION_PROGRESS_VALUES)
                        >= 2
                    )
                    progress_stage = (
                        "flow_leaf_projection_parallel"
                        if parallel_progress_ready
                        else "flow_leaf_projection"
                    )
                    if progress_state is not None:
                        progress_state.update(
                            stage=progress_stage,
                            current=progress_current_offset + completed_sources,
                            total=progress_denominator,
                        )
                    await checkpoint_job(
                        job or {},
                        stage=progress_stage,
                        current=progress_current_offset + completed_sources,
                        total=progress_denominator,
                    )
                    published_sources = completed_sources
                    last_checkpoint_at = loop.time()
        except BaseException as exc:
            drain_deadline = loop.time() + 0.5
            _request_projection_cancel()
            if pools is None:
                raise
            active_work: set[asyncio.Future[Any]] = set(futures)
            if active_work:
                completed_work, pending_work = await asyncio.wait(
                    active_work,
                    timeout=max(0.0, drain_deadline - loop.time()),
                )
                if pending_work:
                    for future in pending_work:
                        future.cancel()
                    termination_error: BaseException | None = None
                    try:
                        _terminate_projection_pools(pools)
                    except BaseException as cleanup_exc:
                        termination_error = cleanup_exc
                    await asyncio.gather(*active_work, return_exceptions=True)
                    if termination_error is not None:
                        raise termination_error from exc
                    raise
                await asyncio.gather(*completed_work, return_exceptions=True)
            if not isinstance(exc, asyncio.CancelledError):
                _discard_projection_pools(pools)
            raise
    return {}, tuple(published_batches)


@asynccontextmanager
async def _projection_run_guard():
    global _PROJECTION_RUN_LOCK, _PROJECTION_RUN_LOCK_LOOP, _PROJECTION_RUN_WAITERS
    loop = asyncio.get_running_loop()
    with _PROJECTION_RUN_LOCK_GUARD:
        if _PROJECTION_RUN_LOCK_LOOP is None:
            _PROJECTION_RUN_LOCK = asyncio.Lock()
            _PROJECTION_RUN_LOCK_LOOP = loop
        elif _PROJECTION_RUN_LOCK_LOOP is not loop:
            raise RuntimeError("projection pools cannot be shared across event loops")
        lock = _PROJECTION_RUN_LOCK
        if lock is None:
            raise RuntimeError("projection run lock is unavailable")
        _PROJECTION_RUN_WAITERS += 1
    try:
        async with lock:
            yield
    finally:
        with _PROJECTION_RUN_LOCK_GUARD:
            _PROJECTION_RUN_WAITERS -= 1
            if _PROJECTION_RUN_WAITERS == 0:
                _PROJECTION_RUN_LOCK = None
                _PROJECTION_RUN_LOCK_LOOP = None


def _shared_value(shared: Any) -> int:
    lock_getter = getattr(shared, "get_lock", None)
    if callable(lock_getter):
        with lock_getter():
            return int(shared.value)
    return int(shared.value)


def _set_shared_value(shared: Any, value: int) -> None:
    lock_getter = getattr(shared, "get_lock", None)
    if callable(lock_getter):
        with lock_getter():
            shared.value = int(value)
        return
    shared.value = int(value)


def _reset_projection_controls() -> None:
    if _PROJECTION_CANCEL_EVENT is None:
        raise RuntimeError("projection cancellation control is unavailable")
    _PROJECTION_CANCEL_EVENT.clear()
    for progress in _PROJECTION_PROGRESS_VALUES:
        _set_shared_value(progress, 0)


def _request_projection_cancel() -> None:
    if _PROJECTION_CANCEL_EVENT is not None:
        _PROJECTION_CANCEL_EVENT.set()


def _projection_progress() -> int:
    return sum(_shared_value(progress) for progress in _PROJECTION_PROGRESS_VALUES)


def _projection_authority_key(
    *,
    project_rows: list[dict[str, Any]],
    cost_code_rows: list[dict[str, Any]],
    vendor_rows: list[dict[str, Any]],
    contract_rows: list[dict[str, Any]],
    project_identities: dict[str, dict[str, Any]],
) -> str:
    payload = (
        project_rows,
        cost_code_rows,
        vendor_rows,
        contract_rows,
        project_identities,
    )
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _get_projection_pools(
    worker_count: int,
    *,
    authority_key: str = "",
    initializer_payload: tuple[Any, ...] | None = None,
) -> tuple[ProcessPoolExecutor, ...]:
    global _PROJECTION_CANCEL_EVENT, _PROJECTION_POOLS
    global _PROJECTION_POOL_AUTHORITY_KEY, _PROJECTION_POOL_WORKERS
    global _PROJECTION_PROGRESS_VALUES
    if (
        _PROJECTION_POOLS
        and _PROJECTION_POOL_WORKERS == worker_count
        and _PROJECTION_POOL_AUTHORITY_KEY == authority_key
    ):
        return _PROJECTION_POOLS
    previous = _PROJECTION_POOLS
    context = multiprocessing.get_context("spawn")
    initializer = _initialize_projection_worker if initializer_payload is not None else None
    cancel_event = context.Event()
    progress_values = tuple(context.Value("q", 0) for _index in range(worker_count))
    created: list[ProcessPoolExecutor] = []
    try:
        for lane_index in range(worker_count):
            created.append(
                ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=context,
                    initializer=initializer,
                    initargs=(initializer_payload or ())
                    + (cancel_event, progress_values[lane_index]),
                )
            )
    except BaseException:
        _shutdown_projection_pools(tuple(created))
        raise
    _PROJECTION_POOLS = tuple(created)
    _PROJECTION_POOL_WORKERS = worker_count
    _PROJECTION_POOL_AUTHORITY_KEY = authority_key
    _PROJECTION_CANCEL_EVENT = cancel_event
    _PROJECTION_PROGRESS_VALUES = progress_values
    if previous:
        _shutdown_projection_pools(previous)
    return _PROJECTION_POOLS


def _shutdown_projection_pools(pools: tuple[ProcessPoolExecutor, ...]) -> None:
    for pool in pools:
        terminate = getattr(pool, "terminate_workers", None)
        if callable(terminate):
            terminate()
        else:
            pool.shutdown(wait=False, cancel_futures=True)


def _terminate_projection_pools(
    pools: tuple[ProcessPoolExecutor, ...],
    *,
    join_timeout: float = 0.5,
) -> None:
    global _PROJECTION_CANCEL_EVENT, _PROJECTION_POOLS
    global _PROJECTION_POOL_AUTHORITY_KEY, _PROJECTION_POOL_WORKERS
    global _PROJECTION_PROGRESS_VALUES
    processes: list[Any] = []
    seen_process_ids: set[int] = set()
    for pool in pools:
        pool_processes = getattr(pool, "_processes", None)
        if not isinstance(pool_processes, dict):
            continue
        for process in pool_processes.values():
            process_id = id(process)
            if process_id not in seen_process_ids:
                seen_process_ids.add(process_id)
                processes.append(process)
    for process in processes:
        if process.is_alive():
            process.terminate()
    deadline = time.monotonic() + join_timeout
    for process in processes:
        process.join(max(0.0, deadline - time.monotonic()))
    for process in processes:
        if process.is_alive():
            process.kill()
    deadline = time.monotonic() + join_timeout
    for process in processes:
        if process.is_alive():
            process.join(max(0.0, deadline - time.monotonic()))
    for pool in pools:
        pool.shutdown(wait=False, cancel_futures=True)
    alive = [str(process.pid) for process in processes if process.is_alive()]
    if alive:
        raise RuntimeError(
            "projection workers remained alive after hard termination: " + ",".join(alive)
        )
    if pools is _PROJECTION_POOLS:
        _PROJECTION_POOLS = ()
        _PROJECTION_POOL_WORKERS = 0
        _PROJECTION_POOL_AUTHORITY_KEY = ""
        _PROJECTION_CANCEL_EVENT = None
        _PROJECTION_PROGRESS_VALUES = ()


def _discard_projection_pools(
    pools: tuple[ProcessPoolExecutor, ...] | None = None,
) -> None:
    global _PROJECTION_CANCEL_EVENT, _PROJECTION_POOLS
    global _PROJECTION_POOL_AUTHORITY_KEY, _PROJECTION_POOL_WORKERS
    global _PROJECTION_PROGRESS_VALUES
    target = pools if pools is not None else _PROJECTION_POOLS
    if not target:
        return
    _shutdown_projection_pools(target)
    if target is _PROJECTION_POOLS:
        _PROJECTION_POOLS = ()
        _PROJECTION_POOL_WORKERS = 0
        _PROJECTION_POOL_AUTHORITY_KEY = ""
        _PROJECTION_CANCEL_EVENT = None
        _PROJECTION_PROGRESS_VALUES = ()


atexit.register(_discard_projection_pools)


def _initialize_projection_worker(
    project_rows: list[dict[str, Any]],
    cost_code_rows: list[dict[str, Any]],
    vendor_rows: list[dict[str, Any]],
    contract_rows: list[dict[str, Any]],
    project_identities: dict[str, dict[str, Any]],
    cancel_event: Any = None,
    progress_value: Any = None,
) -> None:
    global _WORKER_CANCEL_EVENT, _WORKER_ENGINE, _WORKER_PROGRESS_VALUE
    global _WORKER_PROJECT_IDENTITIES, _WORKER_PROJECT_INDEX, _WORKER_VENDOR_RESOLVER
    _WORKER_ENGINE, _WORKER_VENDOR_RESOLVER = _projection_engine_from_rows(
        project_rows=project_rows,
        cost_code_rows=cost_code_rows,
        vendor_rows=vendor_rows,
        contract_rows=contract_rows,
    )
    _WORKER_PROJECT_INDEX, _identities = _project_recognition_authority_from_rows(project_rows)
    _WORKER_PROJECT_IDENTITIES = project_identities
    _WORKER_CANCEL_EVENT = cancel_event
    _WORKER_PROGRESS_VALUE = progress_value


def _project_initialized_automatic_copy_chunk(
    payload: tuple[Any, ...],
) -> ProjectionCopyBatch:
    if _WORKER_ENGINE is None or _WORKER_VENDOR_RESOLVER is None:
        raise RuntimeError("projection worker authority is unavailable")
    sources, output_revision, *remainder = payload
    progress_base = _int(remainder[0]) if remainder else 0
    return _project_initialized_copy_lane(
        sources,
        output_revision=output_revision,
        manual_rows_by_index=None,
        progress_base=progress_base,
    )


def _project_initialized_manual_copy_chunk(
    payload: tuple[Any, ...],
) -> ProjectionCopyBatch:
    if _WORKER_ENGINE is None or _WORKER_VENDOR_RESOLVER is None:
        raise RuntimeError("projection worker authority is unavailable")
    sources, output_revision, manual_rows_by_index, *remainder = payload
    progress_base = _int(remainder[0]) if remainder else 0
    return _project_initialized_copy_lane(
        sources,
        output_revision=output_revision,
        manual_rows_by_index=manual_rows_by_index,
        progress_base=progress_base,
    )


def _project_initialized_copy_lane(
    sources: list[tuple[int, dict[str, Any]]],
    *,
    output_revision: int,
    manual_rows_by_index: dict[int, tuple[PackedManualProjectionRow, ...]] | None,
    progress_base: int = 0,
) -> ProjectionCopyBatch:
    row_count = 0
    chunks: list[bytes] = []
    buffer = bytearray()
    for offset, (source_index, source) in enumerate(sources):
        if offset % PROJECTION_MAX_SHARD_ROWS == 0:
            if _WORKER_CANCEL_EVENT is not None and _WORKER_CANCEL_EVENT.is_set():
                raise RuntimeError("projection worker cancelled")
        record = _record_from_source(source)
        _stamp_record_vendor(record, _WORKER_VENDOR_RESOLVER)
        if manual_rows_by_index is None:
            completed_rows = _automatic_projection_rows(
                source,
                _WORKER_ENGINE.auto_split(record),
                output_revision=output_revision,
                project_identities=_WORKER_PROJECT_IDENTITIES,
            )
        else:
            manual_rows = _manual_projection_rows(
                source,
                record_id=record.record_id,
                manual_rows=manual_rows_by_index[source_index],
                output_revision=output_revision,
            )
            if (_manual_tree_needs_automatic_overlay(record.record_id, manual_rows)
                    or _source_bound_rules(source, getattr(_WORKER_ENGINE.contract_index, "source_mode", False))):
                automatic_rows = _automatic_projection_rows(
                    source,
                    _WORKER_ENGINE.auto_split(record),
                    output_revision=output_revision,
                    project_identities=_WORKER_PROJECT_IDENTITIES,
                )
                completed_rows = _merge_manual_projection_rows(
                    automatic_rows,
                    manual_rows,
                    deleted_row_ids=_deleted_manual_row_ids(manual_rows_by_index[source_index]),
                    automatic_amount_ids=_automatic_amount_ids(manual_rows_by_index[source_index]),
                    native_source=source,
                    scope_recomputed="_scope_allocations" in source,
                    source_bound=_source_bound_rules(source, getattr(_WORKER_ENGINE.contract_index, "source_mode", False)),
                    project_index=_WORKER_PROJECT_INDEX,
                    expense_index=_WORKER_ENGINE.cost_code_index,
                    original_project=(source.get("_original_source") or source).get("sw_project_addr", ""),
                    project_identities=_WORKER_PROJECT_IDENTITIES,
                )
            else:
                completed_rows = manual_rows
        completed_rows = annotate_manual_source_amounts(completed_rows, source.get("amount"))
        if source.get("_retained_recognition"):
            completed_rows = apply_retained_recognition(
                source, completed_rows, cost_code_index=_WORKER_ENGINE.cost_code_index,
            )
        for row in completed_rows:
            encoded = _copy_line(row)
            if buffer and len(buffer) + len(encoded) > COPY_BUFFER_BYTES:
                chunks.append(bytes(buffer))
                buffer.clear()
            buffer.extend(encoded)
            row_count += 1
        completed_sources = offset + 1
        if _WORKER_PROGRESS_VALUE is not None and (
            completed_sources % PROJECTION_MAX_SHARD_ROWS == 0 or completed_sources == len(sources)
        ):
            _set_shared_value(
                _WORKER_PROGRESS_VALUE,
                progress_base + completed_sources,
            )
    if buffer:
        chunks.append(bytes(buffer))
    return ProjectionCopyBatch(row_count=row_count, chunks=tuple(chunks))


def _project_automatic_chunk(
    payload: tuple[
        list[tuple[int, dict[str, Any]]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, dict[str, Any]],
        int,
        SplitEngine | None,
        VendorResolver | None,
    ],
) -> list[tuple[int, list[FlowLeafProjectionRow]]]:
    (
        sources,
        project_rows,
        cost_code_rows,
        vendor_rows,
        contract_rows,
        project_identities,
        output_revision,
        engine,
        vendor_resolver,
    ) = payload
    if engine is None:
        engine, vendor_resolver = _projection_engine_from_rows(
            project_rows=project_rows,
            cost_code_rows=cost_code_rows,
            vendor_rows=vendor_rows,
            contract_rows=contract_rows,
        )
    if vendor_resolver is None:
        raise RuntimeError("projection vendor resolver is unavailable")
    projected: list[tuple[int, list[FlowLeafProjectionRow]]] = []
    for source_index, source in sources:
        record = _record_from_source(source)
        _stamp_record_vendor(record, vendor_resolver)
        split_rows = engine.auto_split(record)
        projection_rows = _automatic_projection_rows(
            source,
            split_rows,
            output_revision=output_revision,
            project_identities=project_identities,
        )
        projected.append(
            (
                source_index,
                apply_retained_recognition(
                    source,
                    projection_rows,
                    cost_code_index=engine.cost_code_index,
                ),
            )
        )
    return projected


def _project_automatic_copy_chunk(
    payload: tuple[
        list[tuple[int, dict[str, Any]]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, dict[str, Any]],
        int,
        SplitEngine | None,
        VendorResolver | None,
    ],
) -> ProjectionCopyBatch:
    """Compute one shard and return compact COPY bytes instead of row objects.

    Returning tens of thousands of dataclasses through multiprocessing pipes
    dominated the real 4-core rebuild.  Each worker now serializes its own
    completed shard to PostgreSQL text-COPY bytes.  The parent waits for every
    shard before opening COPY, so a failed/cancelled shard still publishes
    nothing and the caller transaction remains the authority boundary.
    """
    (
        sources,
        project_rows,
        cost_code_rows,
        vendor_rows,
        contract_rows,
        project_identities,
        output_revision,
        engine,
        vendor_resolver,
    ) = payload
    if engine is None:
        engine, vendor_resolver = _projection_engine_from_rows(
            project_rows=project_rows,
            cost_code_rows=cost_code_rows,
            vendor_rows=vendor_rows,
            contract_rows=contract_rows,
        )
    if vendor_resolver is None:
        raise RuntimeError("projection vendor resolver is unavailable")
    row_count = 0
    chunks: list[bytes] = []
    buffer = bytearray()
    for _source_index, source in sources:
        record = _record_from_source(source)
        _stamp_record_vendor(record, vendor_resolver)
        split_rows = engine.auto_split(record)
        rows = apply_retained_recognition(
            source,
            _automatic_projection_rows(
                source,
                split_rows,
                output_revision=output_revision,
                project_identities=project_identities,
            ),
            cost_code_index=engine.cost_code_index,
        )
        for row in rows:
            encoded = _copy_line(row)
            if buffer and len(buffer) + len(encoded) > COPY_BUFFER_BYTES:
                chunks.append(bytes(buffer))
                buffer.clear()
            buffer.extend(encoded)
            row_count += 1
    if buffer:
        chunks.append(bytes(buffer))
    return ProjectionCopyBatch(row_count=row_count, chunks=tuple(chunks))


def _project_manual_copy_chunk(
    payload: tuple[
        list[tuple[int, dict[str, Any]]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, dict[str, Any]],
        int,
        SplitEngine | None,
        VendorResolver | None,
        dict[int, tuple[PackedManualProjectionRow, ...]],
    ],
) -> ProjectionCopyBatch:
    """Compute and merge persisted trees inside workers before compact COPY IPC."""

    (
        sources,
        project_rows,
        cost_code_rows,
        vendor_rows,
        contract_rows,
        project_identities,
        output_revision,
        engine,
        vendor_resolver,
        manual_rows_by_index,
    ) = payload
    if engine is None:
        engine, vendor_resolver = _projection_engine_from_rows(
            project_rows=project_rows,
            cost_code_rows=cost_code_rows,
            vendor_rows=vendor_rows,
            contract_rows=contract_rows,
        )
    if vendor_resolver is None:
        raise RuntimeError("projection vendor resolver is unavailable")
    project_index, identities = _project_recognition_authority_from_rows(project_rows)
    row_count = 0
    chunks: list[bytes] = []
    buffer = bytearray()
    for source_index, source in sources:
        record = _record_from_source(source)
        manual_rows = _manual_projection_rows(
            source,
            record_id=record.record_id,
            manual_rows=manual_rows_by_index[source_index],
            output_revision=output_revision,
        )
        if (_manual_tree_needs_automatic_overlay(record.record_id, manual_rows)
                or _source_bound_rules(source, getattr(engine.contract_index, "source_mode", False))):
            _stamp_record_vendor(record, vendor_resolver)
            automatic_rows = _automatic_projection_rows(
                source,
                engine.auto_split(record),
                output_revision=output_revision,
                project_identities=project_identities,
            )
            completed_rows = _merge_manual_projection_rows(automatic_rows, manual_rows,
                deleted_row_ids=_deleted_manual_row_ids(manual_rows_by_index[source_index]),
                automatic_amount_ids=_automatic_amount_ids(manual_rows_by_index[source_index]),
                native_source=source,
                original_project=(source.get("_original_source") or source).get("sw_project_addr", ""),
                scope_recomputed="_scope_allocations" in source,
                source_bound=_source_bound_rules(source, getattr(engine.contract_index, "source_mode", False)),
                expense_index=engine.cost_code_index,
                project_index=project_index, project_identities=project_identities or identities)
        else:
            completed_rows = manual_rows
        completed_rows = annotate_manual_source_amounts(completed_rows, source.get("amount"))
        for row in completed_rows:
            encoded = _copy_line(row)
            if buffer and len(buffer) + len(encoded) > COPY_BUFFER_BYTES:
                chunks.append(bytes(buffer))
                buffer.clear()
            buffer.extend(encoded)
            row_count += 1
    if buffer:
        chunks.append(bytes(buffer))
    return ProjectionCopyBatch(row_count=row_count, chunks=tuple(chunks))


def _manual_tree_needs_automatic_overlay(
    record_id: int,
    manual_rows: list[FlowLeafProjectionRow],
) -> bool:
    """Return whether current automatic recognition can refresh a persisted tree.

    Historical user restructures can contain level-2 grouping rows.  Those rows
    are preserved by the merge; they must not prevent refresh of matching
    level-3 automatic siblings.
    """

    current_row_prefix = f"{record_id}-"
    return (bool(manual_rows) and all(row.level in {0, 1, 2, 3} for row in manual_rows)
            and any(row.row_id.startswith(current_row_prefix) for row in manual_rows))


def _pack_manual_projection_rows(
    rows: list[dict[str, Any]],
) -> tuple[PackedManualProjectionRow, ...]:
    """Remove repeated mapping keys before persisted trees cross process pipes."""
    return tuple(tuple(row.get(field) for field in _PACKED_MANUAL_ROW_FIELDS) for row in rows)


def _unpack_manual_projection_row(
    row: Mapping[str, Any] | PackedManualProjectionRow,
) -> Mapping[str, Any]:
    if isinstance(row, Mapping):
        return row
    if len(row) != len(_PACKED_MANUAL_ROW_FIELDS):
        raise RuntimeError("packed manual projection row is malformed")
    return dict(zip(_PACKED_MANUAL_ROW_FIELDS, row, strict=True))


def _projection_worker_count(source_count: int) -> int:
    # Project jobs already share a two-task CPU budget. Never multiply that
    # budget by creating four additional recognition processes per project.
    return 1


def _effective_cpu_count() -> int:
    limits = [max(1, int(os.cpu_count() or 1))]
    try:
        quota, period = linux_cgroup_cpu_max_path().read_text(encoding="ascii").split()[:2]
        if quota != "max":
            limits.append(max(1, int(quota) // max(1, int(period))))
    except (OSError, ValueError):
        pass
    try:
        limits.append(
            _cpuset_count(linux_cgroup_cpuset_effective_path().read_text(encoding="ascii"))
        )
    except OSError:
        pass
    return max(1, min(limits))


def _cpuset_count(value: str) -> int:
    total = 0
    for part in value.strip().split(","):
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            total += int(end) - int(start) + 1
        else:
            total += 1
    return max(1, total)


def _balanced_chunks(
    rows: list[tuple[int, dict[str, Any]]],
    count: int,
) -> list[list[tuple[int, dict[str, Any]]]]:
    return [rows[offset::count] for offset in range(count) if rows[offset::count]]


def _projection_shards(
    rows: list[tuple[int, dict[str, Any]]],
    worker_count: int,
) -> list[tuple[tuple[int, int], list[tuple[int, dict[str, Any]]]]]:
    """Split stable logical lanes into bounded tasks without changing COPY order."""

    lanes = _balanced_chunks(rows, worker_count)
    parts_by_lane: list[list[list[tuple[int, dict[str, Any]]]]] = []
    for lane in lanes:
        parts_by_lane.append(
            [
                lane[offset : offset + PROJECTION_MAX_SHARD_ROWS]
                for offset in range(0, len(lane), PROJECTION_MAX_SHARD_ROWS)
            ]
        )
    return [
        ((lane_index, part_index), parts[part_index])
        for part_index in range(max((len(parts) for parts in parts_by_lane), default=0))
        for lane_index, parts in enumerate(parts_by_lane)
        if part_index < len(parts)
    ]


async def _persist_leaf_rows(
    cur: Any,
    rows: list[FlowLeafProjectionRow],
    *,
    copy_batches: tuple[ProjectionCopyBatch, ...] = (),
    copy_batch_queue: asyncio.Queue[ProjectionCopyBatch | None] | None = None,
    table_name: str = "business_flow_projection_leaf_rows",
) -> int:
    copy_row_count = sum(batch.row_count for batch in copy_batches)
    if not rows and not copy_row_count and copy_batch_queue is None:
        return 0
    if callable(getattr(cur, "copy", None)):
        return await _copy_leaf_rows(
            cur,
            rows,
            copy_batches=copy_batches,
            copy_batch_queue=copy_batch_queue,
            table_name=table_name,
        )
    if copy_batches or copy_batch_queue is not None:
        raise RuntimeError("preformatted projection shards require PostgreSQL COPY")
    persisted = 0
    pending_rows = list(rows)
    while pending_rows:
        batch = pending_rows[:LEAF_INSERT_BATCH_SIZE]
        del pending_rows[:LEAF_INSERT_BATCH_SIZE]
        await _insert_leaf_rows(cur, batch, table_name=table_name)
        persisted += len(batch)
    return persisted


def source_record_scope(job: dict[str, Any]) -> tuple[tuple[str, str], ...] | None:
    """Return an exact persisted record scope, or ``None`` for legacy source scope."""
    request_scope = job.get("request_scope")
    if not isinstance(request_scope, dict) or "source_records" not in request_scope:
        return None
    raw_records = request_scope.get("source_records")
    if not isinstance(raw_records, list):
        raise RuntimeError("projection request_scope source_records must be a list")
    records: set[tuple[str, str]] = set()
    for raw in raw_records:
        if not isinstance(raw, dict):
            raise RuntimeError("projection request_scope source record must be an object")
        pair = (_text(raw.get("source_key")), _text(raw.get("record_key")))
        if not all(pair):
            raise RuntimeError("projection request_scope source record identity is incomplete")
        records.add(pair)
    return tuple(sorted(records))


async def _source_rows(
    cur: Any,
    *,
    source_key: str,
    source_records: tuple[tuple[str, str], ...] | None = None,
) -> list[dict[str, Any]]:
    # Preserve absent versus JSON-null evidence without copying the full raw row.
    # SQL NULL means a missing key; JSON null and restrictive capture-file inputs
    # must still reach the original-form binder rather than legacy recognition.
    # Keep the envelope as immutable text until each source is consumed, rather
    # than decoding and deep-copying every nested evidence packet for the batch.
    select_sql = """select source.source_key,source.record_key,source.source_batch_id,
          source.source_row,source.revision,
          flow_type,request_no,status,desc_project,has_attachment,url,
          attachment_count,desc_reason,desc_details,desc_cost_code,sw_cost_code,
          payer,payee,amount,flow_split_amount,sw_split_amount,d_door_numbers,
          fg_door_numbers,desc_project_addr,sw_project_addr,split_row_type,
          split_basis,remark,source_sheet,source_record_id,
          """ + RAMP_SUPPLIER_EVIDENCE_SQL + """ as ramp_source_evidence,
          case when source.source_key='ramp' then source.raw_json::jsonb #>> '{canonical,project}' end
              as ramp_project_observation,
          (select coalesce(jsonb_object_agg(input.key,input.value),'{}'::jsonb)
           from (values
             ('_original_form',coalesce(nullif(source.raw_json::text,''),'{}')::jsonb->'_original_form'),
             ('流程描述COST CODE',case when source.source_key='payment_lark' and nullif(source.sw_cost_code,'') is null
                   then coalesce(nullif(source.raw_json::text,''),'{}')::jsonb->'流程描述COST CODE' end),
             ('__payment_capture_new_only',coalesce(nullif(source.raw_json::text,''),'{}')::jsonb->'__payment_capture_new_only'),
             ('__payment_capture_file',coalesce(nullif(source.raw_json::text,''),'{}')::jsonb->'__payment_capture_file')
           ) as input(key,value)
           where input.value is not null)::text as raw_json
        from source_transactions source"""
    if source_records is not None:
        if not source_records:
            return []
        source_keys, record_keys = zip(*source_records, strict=True)
        await cur.execute(
            f"""with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            {select_sql}
            join scoped on scoped.source_key=source.source_key
             and scoped.record_key=source.record_key
            where coalesce(source.is_deleted,0)=0
            order by source.source_key,source.record_key""",
            (list(source_keys), list(record_keys)),
        )
    else:
        await cur.execute(
            f"""{select_sql}
            where coalesce(source.is_deleted,0)=0
              and (%s='' or source.source_key=%s)
            order by source.source_key,source.record_key""",
            (source_key, source_key),
        )
    from costflow.integrations.payment_original_source import REFUND_GROUP, missing_refund_projects
    from costflow.integrations.speed_original_source import missing_expense_code

    from .linked_supplier import enrich_sources

    sources = [dict(row) for row in await cur.fetchall()]
    for start in range(0, len(sources), 500):
        batch = sources[start:start + 500]
        candidates = []
        for source in batch:
            ramp = source.pop("ramp_source_evidence", None)
            ramp_project = source.pop("ramp_project_observation", None)
            if ramp:
                source["raw_json"] = {**_json_dict(source.get("raw_json")), **ramp}
            if ramp_project:
                source["raw_json"]["canonical"] = {"project": ramp_project}
            if source.get("source_key") not in {"speed_lark", "payment_lark"}:
                continue
            packet = _json_dict(source.get("raw_json")).get("_original_form")
            if isinstance(packet, dict) and packet.get("tenant_key"):
                candidates.append((source, {**source, "original_form": packet}))
        await enrich_sources(cur, ORG_ID, [row for _, row in candidates])
        refunds = {s["record_key"]: (s, r["original_form"]) for s, r in candidates
                   if s["source_key"] == "payment_lark" and any(
                       isinstance(item, dict) and not item.get("project")
                       and str(item.get("source_item_id")).startswith(REFUND_GROUP + ":")
                       for item in r["original_form"].get("native_details") or ())}
        if refunds:
            await cur.execute("""
                select applied_record_key, tenant_key, instance_code::text, approval_code::text, serial_number,
                       jsonb_path_query_array(
                           case when instance->>'form' is json array then (instance->>'form')::jsonb else '[]'::jsonb end,
                           '$[*] ? (@.id == $id)', jsonb_build_object('id',%s::text)) as controls
                from business_native_approval_instances where org_id=%s and applied_record_key=any(%s::text[])
                """, (REFUND_GROUP, ORG_ID, list(refunds)))
            for record in await cur.fetchall():
                source, packet = refunds[record["applied_record_key"]]
                if (source["request_no"] == record["serial_number"] and all(
                        packet.get(key) == record[key] for key in ("tenant_key", "instance_code", "approval_code"))):
                    source["observed_refund_projects"] = missing_refund_projects(packet, record["controls"])
        # A prior native packet can omit selectors, item projects and work
        # controls. Verify the complete schedule before filling any gaps.
        incomplete = {r["original_form"].get("instance_code"): (s, r["original_form"]) for s, r in candidates
                      if any(isinstance(item, dict) and (missing_expense_code(item.get("code"))
                             or str(item.get("project") or "").strip().casefold() in {"", "all project", "all projects"})
                             for item in r["original_form"].get("native_details") or ())}
        if incomplete:
            from costflow.integrations.native_approval_source import verified_detail_evidence

            await cur.execute("""select applied_record_key,tenant_key,instance_code::text,approval_code::text,
                    serial_number,instance from business_native_approval_instances
                    where org_id=%s and instance_code::text=any(%s::text[])
                    and processing_error is null""", (ORG_ID, list(incomplete)))
            for record in await cur.fetchall():
                source, packet = incomplete[record["instance_code"]]
                if (record["applied_record_key"] not in (None, source["record_key"])
                        or source["request_no"] != record["serial_number"] or any(
                        packet.get(key) != record[key] for key in ("tenant_key", "instance_code", "approval_code"))):
                    continue
                source["verified_native_items"] = verified_detail_evidence(packet, record["instance"])
        for source, row in candidates:
            for evidence_field in ("linked_supplier_name", "observed_payment_recipient"):
                if row.get(evidence_field):
                    source[evidence_field] = row[evidence_field]
    for source in sources:
        source["_original_source"] = deepcopy(source)
    sources = await _apply_source_overrides(
        cur,
        sources,
        full_scope=source_records is None and not source_key,
    )
    from .supplier_retirement import attach_retained_recognition

    return await attach_retained_recognition(cur, sources)


async def _apply_source_overrides(
    cur: Any,
    sources: list[dict[str, Any]],
    *,
    full_scope: bool = False,
) -> list[dict[str, Any]]:
    """Apply durable legacy cell edits before the shared SplitEngine boundary."""
    source_by_record_id = {
        record_id_for_key(_text(source.get("record_key"))): source for source in sources
    }
    record_ids = sorted(record_id for record_id in source_by_record_id if record_id > 0)
    if not record_ids:
        return sources
    if full_scope:
        await cur.execute(
            """select record_id,"column",value,is_user_modified from cell_state
            where org_id=%s and coalesce(is_deleted,0)=0""",
            (ORG_ID,),
        )
    else:
        await cur.execute(
            """select record_id,"column",value,is_user_modified from cell_state
            where org_id=%s and coalesce(is_deleted,0)=0 and record_id=any(%s)""",
            (ORG_ID, record_ids),
        )
    # CellState is an override layer, not permission authority. Historical
    # clients could write arbitrary source column names here, so applying every
    # physical column would silently replace Speed/Payment/Ramp facts before
    # recognition. Recognition edits have dedicated split-row/vendor
    # authorities. The only source-value exception is the explicit
    # administrator flow-amount override.
    editable_fields = frozenset({"amount"})
    for raw in await cur.fetchall():
        row = dict(raw)
        field = _text(row.get("column"))
        source = source_by_record_id.get(_int(row.get("record_id")))
        if (source is not None and field in {"recognized_vendor_id", "recognized_vendor_name"}
                and _int(row.get("is_user_modified")) == 1):
            source.setdefault("_manual_vendor_override", {})[field] = row.get("value")
        if source is not None and field == "include_in_dynamic":
            source["_include_in_dynamic_override"] = row.get("value")
        if source is not None and field in editable_fields:
            source[field] = row.get("value")
            if field == "amount":
                source["_amount_override_applied"] = True
                if _int(row.get("is_user_modified")) == 1:
                    source["_manual_source_amount"] = row.get("value")
    return sources


async def _manual_rows(
    cur: Any,
    *,
    sources: list[dict[str, Any]],
    manual_only: bool = False,
    full_scope: bool = False,
) -> tuple[dict[str, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
    from .split_edit_inputs import (
        automatic_materialization,
        retired_automatic_alias,
    )

    record_keys = [_text(row.get("record_key")) for row in sources if _text(row.get("record_key"))]
    record_ids = [record_id_for_key(key) for key in record_keys]
    active_rows: list[dict[str, Any]] | None = None
    if full_scope:
        await cur.execute(
            """select row_id,record_id,record_key,parent_row_id,level,sort_order,
              project_name,cost_code,split_amount,recognized_project_id,
              recognized_project_state,recognized_project_name,recognized_cost_code,
              recognized_cost_code_state,recognized_cost_code_desc,split_basis,warning_flags,
              is_user_modified,is_deleted,raw_json,leaf_overrides_json,
              exists(select 1 from cloud_contract_row_overrides assignment
                     where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
                       and coalesce(assignment.is_deleted,0)=0) as has_manual_contract_override,
              (select assignment.raw_json from cloud_contract_row_overrides assignment
               where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
                 and coalesce(assignment.is_deleted,0)=0) as contract_override_raw_json
            from split_rows selected
            where selected.org_id=%s
              and (record_key=any(%s) or record_id=any(%s))
            order by record_id,sort_order,row_id""",
            (ORG_ID, record_keys, record_ids),
        )
        active_rows = [dict(row) for row in await cur.fetchall()]
        record_key_scope = set(record_keys)
        record_id_scope = set(record_ids)
        changed_rows = [
            row
            for row in active_rows
            if (
                _text(row.get("record_key")) in record_key_scope
                or _int(row.get("record_id")) in record_id_scope
            )
            and (not manual_only or bool(_int(row.get("is_user_modified")))
                 or bool(_int(row.get("is_deleted"))) or row.get("has_manual_contract_override"))
        ]
    else:
        manual_predicate = """and (coalesce(is_user_modified,0)=1 or coalesce(is_deleted,0)=1
            or exists(select 1 from cloud_contract_row_overrides assignment
                      where assignment.org_id=split_rows.org_id and assignment.row_id=split_rows.row_id
                        and coalesce(assignment.is_deleted,0)=0))""" if manual_only else ""
        await cur.execute(
            f"""select distinct record_key,record_id
            from split_rows
            where org_id=%s
              {manual_predicate}
              and (record_key=any(%s) or record_id=any(%s))""",
            (ORG_ID, record_keys, record_ids),
        )
        changed_rows = [dict(row) for row in await cur.fetchall()]
    manual_record_keys = [
        _text(row.get("record_key")) for row in changed_rows if _text(row.get("record_key"))
    ]
    manual_record_ids = [
        _int(row.get("record_id")) for row in changed_rows if _int(row.get("record_id")) > 0
    ]
    if not manual_record_keys and not manual_record_ids:
        return {}, {}
    if active_rows is None:
        await cur.execute(
            """select row_id,record_id,record_key,parent_row_id,level,sort_order,
              project_name,cost_code,split_amount,recognized_project_id,
              recognized_project_state,recognized_project_name,recognized_cost_code,
              recognized_cost_code_state,recognized_cost_code_desc,split_basis,warning_flags,
              is_user_modified,is_deleted,raw_json,leaf_overrides_json,
              exists(select 1 from cloud_contract_row_overrides assignment
                     where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
                       and coalesce(assignment.is_deleted,0)=0) as has_manual_contract_override,
              (select assignment.raw_json from cloud_contract_row_overrides assignment
               where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
                 and coalesce(assignment.is_deleted,0)=0) as contract_override_raw_json
            from split_rows selected
            where selected.org_id=%s
              and (record_key=any(%s) or record_id=any(%s))
            order by record_id,sort_order,row_id""",
            (ORG_ID, manual_record_keys, manual_record_ids),
        )
        selected_rows = [dict(row) for row in await cur.fetchall()]
    else:
        manual_record_key_scope = set(manual_record_keys)
        manual_record_id_scope = set(manual_record_ids)
        selected_rows = [
            row
            for row in active_rows
            if (
                _text(row.get("record_key")) in manual_record_key_scope
                or _int(row.get("record_id")) in manual_record_id_scope
            )
        ]
    selected_rows = [row for row in selected_rows if not retired_automatic_alias(row)]
    by_key: dict[str, list[dict[str, Any]]] = {}
    by_record_id: dict[int, list[dict[str, Any]]] = {}
    source_key_by_record_id = {
        record_id_for_key(record_key): record_key for record_key in record_keys
    }
    # A protected group needs its complete persisted topology. New source-item
    # IDs may no longer match the old automatic siblings, so dropping them here
    # would discard money before the merge can preserve the user's tree. Their
    # automatic provenance remains intact; loading them does not make them manual.
    restructured_records = {_int(row.get("record_id")) for row in selected_rows
                            if not automatic_materialization(row)
                            or row.get("has_manual_contract_override")
                            or _json_dict(row.get("leaf_overrides_json")).keys() - {"__amount_origin_v1"}
                            or _json_dict(row.get("leaf_overrides_json")).get("__amount_origin_v1") == "manual"
                            or row.get("recognized_project_state") in {"user", "manual_override"}
                            or row.get("recognized_cost_code_state") == "user"}
    for row in selected_rows:
        if (automatic_materialization(row) and not row.get("has_manual_contract_override")
                and _int(row.get("record_id")) not in restructured_records):
            continue
        record_id = _int(row.get("record_id"))
        by_record_id.setdefault(record_id, []).append(row)
        source_record_key = source_key_by_record_id.get(record_id, "")
        if source_record_key:
            by_key.setdefault(source_record_key, []).append(row)
        elif record_key := _text(row.get("record_key")):
            by_key.setdefault(record_key, []).append(row)
    return by_key, by_record_id


def _reuse_persisted_tree(
    source: Mapping[str, Any],
    rows: list[dict[str, Any]],
    *,
    source_bound: bool = False,
) -> bool:
    """Retain manual inputs, never historic automatic splits in source mode."""
    if source_bound:
        from costflow.services.contract_manual_migration import manual_allocation_protection

        for row in rows:
            protection = manual_allocation_protection(
                {**row, "is_user_modified": bool(_int(row.get("is_user_modified")))},
                contract_override={} if row.get("has_manual_contract_override") else None,
            )
            if (_int(row.get("is_deleted")) or _int(row.get("is_user_modified"))
                    or protection.protected_fields or protection.amount_locked):
                return True
        return False

    if _text(source.get("source_key")) in FLOW_PROJECTION_REUSED_SOURCE_KEYS:
        return True
    return any(bool(_int(row.get("is_user_modified"))) or bool(_int(row.get("is_deleted"))) for row in rows)


async def _project_authority(
    cur: Any,
) -> tuple[ProjectIndex, dict[str, dict[str, Any]]]:
    return _project_authority_from_rows(await _project_authority_rows(cur))


async def _project_authority_rows(cur: Any, *, include_original_names=False) -> list[dict[str, Any]]:
    await cur.execute(
        """select m.project_id,m.project_number,m.project_name,m.raw_json,p.show_in_cost_summary,p.cost_owner
        from cloud_project_master m left join cloud_project_profile p
          on (p.org_id,p.project_id)=(m.org_id,m.project_id) and coalesce(p.is_deleted,0)=0
        where m.org_id=%s and coalesce(m.is_deleted,0)=0
        order by coalesce(nullif(m.project_number,''),m.project_id),m.project_name""",
        (ORG_ID,),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if include_original_names:
        # Carry a stable representative of each existing original-name scope
        # into the same input snapshot and serialized projection workers.
        # A budget-bound caption precedes a named contract, then a flow caption.
        await cur.execute(
            """select caption as original_name,min(priority) as original_priority,bool_or(priority=3) as door_evidence from (
                 select substring(project_id from 5) caption, 0 priority from cloud_project_budget_versions
                   where org_id=%(org)s and left(project_id,4)='raw:' and coalesce(is_deleted,0)=0
                 union all select substring(project_id from 5),1 from cloud_contract_ledger
                   where org_id=%(org)s and left(project_id,4)='raw:' and coalesce(is_deleted,0)=0
                 union all select substring(l.project_id from 5),1 from cloud_contract_ledger_lines l
                   join cloud_contract_ledger h on (l.org_id,l.contract_id)=(h.org_id,h.id)
                   where l.org_id=%(org)s and left(l.project_id,4)='raw:'
                     and coalesce(l.is_deleted,0)=0 and coalesce(h.is_deleted,0)=0
                 union all select distinct observed.caption,observed.priority from source_transactions s
                   cross join lateral (values (s.sw_project_addr,3),(s.desc_project,3),(s.desc_project_addr,4))
                     observed(caption,priority)
                   where s.org_id=%(org)s and coalesce(s.is_deleted,0)=0 and nullif(btrim(observed.caption),'') is not null
                 union all select distinct item->>'project',3 from source_transactions s
                   cross join lateral jsonb_array_elements(case when jsonb_typeof(s.raw_json::jsonb
                     ->'_original_form'->'native_details')='array' then s.raw_json::jsonb->'_original_form'->'native_details'
                     else '[]'::jsonb end) item
                   where s.org_id=%(org)s and coalesce(s.is_deleted,0)=0 and item->>'project' ~ '[0-9]'
                 union all select distinct proof.caption,3 from business_flow_projection_leaf_rows l
                   join source_transactions s using(org_id,source_key,record_key)
                   cross join lateral (select btrim(l.contract_allocation->'project_evidence'->>'extracted') caption) proof
                   where l.org_id=%(org)s and l.is_leaf and coalesce(s.is_deleted,0)=0
                     and proof.caption ~ '^[0-9]+ [^0-9]' and length(proof.caption)>5
                     and strpos(lower(s.desc_details),lower(proof.caption))>0
                 union all select distinct btrim(l.recognized_project_name),2 from business_flow_projection_leaf_rows l
                   where l.org_id=%(org)s and l.is_leaf and nullif(btrim(l.recognized_project_id),'') is null
                     and coalesce(l.recognized_project_state,'')<>'ignored' and nullif(btrim(l.recognized_project_name),'') is not null
                     and exists(select 1 from source_transactions s where (s.org_id,s.source_key,s.record_key)
                       =(l.org_id,l.source_key,l.record_key) and coalesce(s.is_deleted,0)=0)
            ) names where caption<>''
            group by caption order by min(priority),caption collate "C" """,
            {"org": ORG_ID},
        )
        from costflow.services.source_flow_details import project_field_captions

        for name in await cur.fetchall():
            if name["original_priority"] == 4:
                # The legacy VBA address column is derived from narrative, including invoice references.
                rows.extend({"original_name": caption, "original_priority": 3}
                            for caption in project_field_captions(name["original_name"], declared=False))
            else:
                rows.append(dict(name))
        from costflow.project_addresses import property_references
        from costflow.services.source_flow_details import resubmission_reference

        await cur.execute("""
            select source_key,record_key,request_no,status,amount,payee,sw_project_addr,desc_details
            from source_transactions where org_id=%s and coalesce(is_deleted,0)=0
              and sw_project_addr ~ '^[0-9]{2,5} [a-zA-Z]{4}' and nullif(payee,'') is not null
            """, (ORG_ID,))
        for witness in await cur.fetchall():
            if reference := resubmission_reference(witness):
                ref, caption = reference
                rows.append({"original_name": caption, "property_reference": ref,
                             "reference_record": (witness["source_key"], witness["record_key"])})

        await cur.execute(
            """select s.source_key,s.record_key,item->>'project' caption,item->>'work_description' work
               from source_transactions s cross join lateral jsonb_array_elements(case when
                 jsonb_typeof(s.raw_json::jsonb->'_original_form'->'native_details')='array'
                 then s.raw_json::jsonb->'_original_form'->'native_details' else '[]'::jsonb end) item
               where s.org_id=%s and coalesce(s.is_deleted,0)=0 and coalesce(s.raw_json::jsonb->'_original_form'->>'binding_invalidated_reason','')=''
                 and item->>'work_description' ~* '(bond|APN|policy|campus (RFP|RFI))'""",
            (ORG_ID,),
        )
        for witness in await cur.fetchall():
            if campus := re.search(r"\b(?:services (?:related to|for)|work on) (?:the )?"
                                   r"([a-z][\w /&'-]{3,65}? campus (?:RFI|RFP))\b", witness["work"], re.I):
                rows.append({"original_name": campus[1], "original_priority": 3})
            caption = _text(witness["caption"])
            for ref in sorted(property_references(witness["work"])):
                rows.append({"original_name": caption, "property_reference": ref,
                             "reference_record": (witness["source_key"], witness["record_key"])})
    return rows


def _project_authority_from_rows(
    rows: list[dict[str, Any]],
) -> tuple[ProjectIndex, dict[str, dict[str, Any]]]:
    projects = [_project_from_row(row) for row in rows]
    exact_candidates: dict[str, list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda item: _text(item.get("project_id"))):
        project_id = _text(row.get("project_id"))
        project_name = _text(row.get("project_name"))
        mapping = {
            "project_id": project_id,
            "project_name": project_name,
            "mapping_state": "confirmed",
        }
        token = project_name.casefold()
        if token:
            exact_candidates.setdefault(token, []).append(mapping)
    exact_projects = {
        token: candidates[0]
        for token, candidates in exact_candidates.items()
        if len(candidates) == 1
    }
    return ProjectIndex(projects), exact_projects


def _project_recognition_authority_from_rows(
    rows: list[dict[str, Any]],
) -> tuple[ProjectIndex, dict[str, dict[str, Any]]]:
    """Build the exact 2.1.27 name/address index without treating display numbers as identity."""
    original_names = [row["original_name"] for row in rows if "original_name" in row]
    source_projects = [_project_from_row(row) for row in rows if "original_name" not in row]
    stable_ids = [project.project_id for project in source_projects]
    if len(stable_ids) != len(set(stable_ids)):
        raise RuntimeError("duplicate project_id in project recognition authority")
    compatibility_ids = {
        project.project_id: f"__name_authority_{index:08d}"
        for index, project in enumerate(source_projects, start=1)
    }
    projects: list[Project] = []
    identities: dict[str, dict[str, Any]] = {}
    for project in source_projects:
        compatibility_id = compatibility_ids[project.project_id]
        projects.append(
            Project(
                project_id=compatibility_id,
                name=project.name,
                door_number=project.door_number,
                street_tokens=list(project.street_tokens),
                is_parent=project.is_parent,
                parent_id=compatibility_ids.get(project.parent_id),
                default_project_id=compatibility_ids.get(project.default_project_id, ""),
                project_number=project.project_number,
                participates_in_cost=project.participates_in_cost,
            )
        )
        identities[compatibility_id] = {
            "project_id": project.project_id,
            "project_name": project.name,
        }
    alias_owners = {alias: compatibility_ids[uid] for alias, uid in project_source_alias_owners(rows).items()}
    return ProjectIndex(projects, legacy_fuzzy_identity_labels=True, original_names=original_names,
                        door_evidence_names=(r["original_name"] for r in rows if r.get("door_evidence")),
                        original_scopes=(r["original_name"] for r in rows if r.get("original_priority", 3) < 2),
                        reference_captions=((r["property_reference"], r["original_name"]) for r in rows
                            if r.get("property_reference")),
                        source_aliases=alias_owners), identities


async def _project_index(cur: Any) -> ProjectIndex:
    project_index, _exact_projects = await _project_authority(cur)
    return project_index


async def _project_mappings(cur: Any) -> dict[str, dict[str, Any]]:
    await cur.execute(
        """select mapping.source_project_token,mapping.project_id,mapping.mapping_state,
          master.project_name
        from cloud_project_mapping mapping
        left join cloud_project_master master on master.org_id=mapping.org_id
          and master.project_id=mapping.project_id and coalesce(master.is_deleted,0)=0
        where mapping.org_id=%s and coalesce(mapping.is_deleted,0)=0""",
        (ORG_ID,),
    )
    return {
        _text(row.get("source_project_token")): dict(row)
        for item in await cur.fetchall()
        if (row := dict(item)) and _text(row.get("source_project_token"))
    }


async def _cost_code_index(cur: Any) -> CostCodeIndex:
    return _cost_code_index_from_rows(await _cost_code_rows(cur))


async def _cost_code_rows(cur: Any) -> list[dict[str, Any]]:
    await cur.execute(
        """select code,description,desc_zh,scope_en,scope_zh,level,sort_index,source,
                  (select max((payload->>'rows_imported')::integer) from business_mutations
                   where entity_type='cost_code_dict' and operation='import'
                     and payload->>'business_changed'='true'
                     and payload->>'rows_imported' ~ '^[0-9]{1,8}$') as imported_count
        from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0
        order by sort_index,code""",
        (ORG_ID,),
    )
    return [dict(row) for row in await cur.fetchall()]


async def _vendor_authority_rows(cur: Any) -> list[dict[str, Any]]:
    await cur.execute(
        """select vendor_id,vendor_number,vendor_name,recognition_aliases,is_supplemental
        from cloud_vendor_master
        where org_id=%s and coalesce(is_deleted,0)=0
        order by vendor_id""",
        (ORG_ID,),
    )
    return [dict(row) for row in await cur.fetchall()]




def contract_vendor_name_ambiguity_sql(org_column: str, name_sql: str) -> str:
    """Check the current directory before using a contract's name as an identity."""
    return f"""exists (
        select 1 from cloud_vendor_master named
        where named.org_id={org_column} and coalesce(named.is_deleted,0)=0
          and lower(btrim(named.vendor_name))=lower(btrim({name_sql}))
        having count(*)>1
    )"""


async def _contract_authority_rows(cur: Any) -> list[dict[str, Any]]:
    vendor_name = "coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,contract.vendor_name)"
    ambiguous_name = contract_vendor_name_ambiguity_sql("contract.org_id", vendor_name)
    await cur.execute(
        f"""select contract.id as contract_id,contract.contract_name,
          {vendor_name} as vendor_name,{ambiguous_name} as vendor_name_ambiguous,
          contract.project_id,contract.contract_amount,contract.vendor_id,
          coalesce(override_vendor.vendor_id,imported_vendor.vendor_id) as effective_vendor_id,
          contract.raw_json as contract_raw_json,
          contract.signed_date,contract.contracting_method,contract.award_status,
          line.id as line_id,line.project_id as line_project_id,
          line.scope_cost_code,line.split_amount,
          line.raw_json as line_raw_json
        from cloud_contract_ledger contract
        left join cloud_contract_ledger_lines line
          on line.org_id=contract.org_id and line.contract_id=contract.id
         and coalesce(line.is_deleted,0)=0
        left join cloud_custom_cell_values vendor_override
          on vendor_override.org_id=contract.org_id
         and vendor_override.view_key='contract_ledger'
         and vendor_override.row_key=contract.id
         and vendor_override.column_key='recognized_vendor_id'
         and coalesce(vendor_override.is_deleted,0)=0
        left join cloud_vendor_master override_vendor
          on override_vendor.org_id=contract.org_id
         and override_vendor.vendor_id=vendor_override.value
         and coalesce(override_vendor.is_deleted,0)=0
        left join cloud_vendor_master imported_vendor
          on imported_vendor.org_id=contract.org_id
         and imported_vendor.vendor_id=contract.vendor_id
         and coalesce(imported_vendor.is_deleted,0)=0
        where contract.org_id=%s and coalesce(contract.is_deleted,0)=0
        order by contract.id,line.id""",
        (ORG_ID,),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    from costflow.services.contract_ledger_split import (
        reconcile_effective_contract_line_amounts,
    )

    return reconcile_effective_contract_line_amounts(rows)


def _vendor_resolver_from_rows(rows: list[dict[str, Any]]) -> VendorResolver:
    from costflow.services.supplier_identity import supplier_resolver

    return supplier_resolver(rows, prefer_standard=True)






def _contract_index_from_rows(
    *,
    rows: list[dict[str, Any]],
    project_rows: list[dict[str, Any]],
    cost_code_index: CostCodeIndex,
    vendor_resolver: VendorResolver,
) -> ContractIndex:
    project_names = {
        _text(row.get("project_id")): _text(row.get("project_name"))
        for row in project_rows
        if _text(row.get("project_id"))
    }
    from .source_contract_import import contract_project_identity, contract_project_resolver

    resolver = contract_project_resolver(project_rows) if rows else None
    contracts: dict[tuple[str, str], LedgerContract] = {}
    physical_lines = {}
    for row in rows:
        if _text(row.get("line_id")):
            physical_lines.setdefault(_text(row.get("contract_id")), []).append(dict(row))
    for row in rows:
        contract_id = _text(row.get("contract_id"))
        project_id = (
            _text(row.get("line_project_id"))
            if _text(row.get("line_id"))
            else _text(row.get("project_id"))
        )
        project_id = project_id or _text(row.get("project_id"))
        packet = source_contract_packet_from_raw(row.get("contract_raw_json"))
        project_id, project_name = contract_project_identity(
            project_id, project_names, resolver, source_bound=packet is not None)
        key = (contract_id, project_name)
        contract = contracts.get(key)
        if contract is None:
            contract = LedgerContract(
                contract_id=contract_id,
                name=_text(row.get("contract_name")),
                vendor=_text(row.get("vendor_name")),
                project=project_name,
                amount=_float(row.get("contract_amount")),
                signed_date=_text(row.get("signed_date")),
                contract_method=_text(row.get("contracting_method")),
                award_status=_text(row.get("award_status")),
                raw=row.get("contract_raw_json"),
                lines=[],
                project_id=project_id,
                vendor_id=_text(row.get("vendor_id") if packet is not None else row.get("effective_vendor_id")),
                vendor_name_ambiguous=bool(row.get("vendor_name_ambiguous")),
                source_packet=packet,
                physical_lines=physical_lines.get(contract_id, []),
            )
            contracts[key] = contract
        if _text(row.get("line_id")):
            contract.lines.append(
                (
                    _text(row.get("scope_cost_code")),
                    _float(row.get("split_amount")),
                )
            )
    return ContractIndex.build(
        _dedup_ledger_contracts(list(contracts.values())),
        cost_code_index,
        vendor_resolver,
    )


def _projection_engine_from_rows(
    *,
    project_rows: list[dict[str, Any]],
    cost_code_rows: list[dict[str, Any]],
    vendor_rows: list[dict[str, Any]],
    contract_rows: list[dict[str, Any]],
) -> tuple[SplitEngine, VendorResolver]:
    project_index, _project_identities = _project_recognition_authority_from_rows(project_rows)
    cost_code_index = _cost_code_index_from_rows(cost_code_rows)
    vendor_resolver = _vendor_resolver_from_rows(vendor_rows)
    contract_index = _contract_index_from_rows(
        rows=contract_rows,
        project_rows=project_rows,
        cost_code_index=cost_code_index,
        vendor_resolver=vendor_resolver,
    )
    # A complete standard workbook supersedes seeded import rows for expense
    # recognition only. Partial amendments cannot retire other dictionary keys.
    imported = [row for row in cost_code_rows if row.get("source") == "file_import"]
    if (imported and str(len(imported)) == str(imported[0].get("imported_count"))
            and {r["code"][:2] for r in cost_code_rows if r.get("source") == "import"}
            <= {r["code"][:2] for r in imported if r.get("level") == 1}):
        cost_code_index = _cost_code_index_from_rows([r for r in cost_code_rows if r.get("source") != "import"])
    source_project_index = ProjectIndex(
        [_project_from_row(row) for row in project_rows if "original_name" not in row],
        original_names=(row["original_name"] for row in project_rows if "original_name" in row),
        door_evidence_names=(r["original_name"] for r in project_rows if r.get("door_evidence")),
        original_scopes=(r["original_name"] for r in project_rows if r.get("original_priority", 3) < 2),
        reference_captions=((r["property_reference"], r["original_name"]) for r in project_rows
                            if r.get("property_reference")),
        source_aliases=project_source_alias_owners(project_rows),
    )
    if contract_index.source_mode:
        # Source packets carry real project UIDs. The legacy name-compatibility
        # index uses synthetic ids and cannot be used for exact attribution.
        project_index = source_project_index
    engine = SplitEngine(project_index, cost_code_index)
    engine.set_source_project_index(source_project_index)
    engine.set_contract_index(contract_index)
    return engine, vendor_resolver


def _cost_code_index_from_rows(rows: list[dict[str, Any]]) -> CostCodeIndex:
    entries = []
    for row in rows:
        code = _text(row.get("code"))
        entries.append(
            CostCodeEntry(
                code=code,
                description=_text(row.get("description")),
                desc_zh=_text(row.get("desc_zh")),
                scope_en=_text(row.get("scope_en")),
                scope_zh=_text(row.get("scope_zh")),
                level=_int(row.get("level"), default=classify_level(code)),
                sort_index=_int(row.get("sort_index")),
            )
        )
    return CostCodeIndex(entries)


def _record_from_source(source: dict[str, Any]) -> Record:
    record_key = _text(source.get("record_key"))
    record_id = record_id_for_key(record_key)
    if not record_key or record_id <= 0:
        raise RuntimeError("flow projection source row requires a stable record_key")
    normalized = {
        str(key): "" if value is None else str(value)
        for key, value in source.items()
        if key != "raw_json" and not str(key).startswith("_")
    }
    raw_json = _json_dict(source.get("raw_json"))
    for key, value in raw_json.items():
        normalized.setdefault(str(key), "" if value is None else str(value))
    record = Record(
        record_id=record_id,
        excel_row=_int(source.get("source_row")),
        raw=dict(normalized),
        effective=dict(normalized),
        record_key=record_key,
    )
    record.derived["original_source"] = deepcopy(source.get("_original_source", source))
    if "_scope_allocations" in source:
        record.derived["scope_allocations"] = source["_scope_allocations"]
        record.derived["effective_scope_details"] = source["_effective_scope_details"]
        if "_prepared_flow" in source:
            record.derived["source_flow_result"] = source["_prepared_flow"]
    if "_manual_source_amount" in source:
        record.derived["source_amount_is_manual"] = True
        record.derived["source_amount_manual_value"] = source["_manual_source_amount"]
    if source.get("_manual_vendor_override"):
        record.derived.update({key: _text(value) for key, value in source["_manual_vendor_override"].items()})
        record.derived.setdefault("recognized_vendor_id", "")
        record.derived.setdefault("recognized_vendor_name", "")
        record.derived["recognized_vendor_state"] = "user"
    return record


def _stamp_record_vendor(record: Record, resolver: VendorResolver) -> None:
    from costflow.services.supplier_identity import observed_vendor_resolution

    if (record.derived or {}).get("recognized_vendor_state") == "user":
        return
    original = (record.derived or {}).get("original_source") or record.raw
    resolution = observed_vendor_resolution(original, resolver)
    record.derived["recognized_vendor_id"] = resolution.vendor_id
    record.derived["recognized_vendor_name"] = resolution.vendor_name
    record.derived["recognized_vendor_state"] = resolution.state
    record.derived["recognized_vendor_method"] = (
        resolution.method if resolution.vendor_id else "original_name" if resolution.vendor_name else "invalid_payee"
    )


def _automatic_projection_rows(
    source: dict[str, Any],
    split_rows: list[SplitRow],
    *,
    output_revision: int,
    project_identities: dict[str, dict[str, Any]],
) -> list[FlowLeafProjectionRow]:
    parent_ids = {row.parent_row_id for row in split_rows if row.parent_row_id}
    return [
        FlowLeafProjectionRow(
            org_id=ORG_ID,
            source_key=_text(source.get("source_key")),
            record_key=_text(source.get("record_key")),
            record_id=row.record_id,
            row_id=row.row_id,
            parent_row_id=row.parent_row_id,
            level=row.level,
            sort_order=row.sort_order,
            is_leaf=row.row_id not in parent_ids,
            project_name=row.project_name,
            cost_code=row.cost_code,
            recognized_project_id=_text(
                project_identities.get(row.recognized_project_id, {}).get("project_id")
            )
            or row.recognized_project_id,
            recognized_project_state=row.recognized_project_state,
            recognized_project_name=_text(
                project_identities.get(row.recognized_project_id, {}).get("project_name")
            )
            or row.recognized_project_name,
            recognized_cost_code=row.recognized_cost_code,
            recognized_cost_code_state=row.recognized_cost_code_state,
            recognized_cost_code_desc=row.recognized_cost_code_desc,
            split_amount=float(row.split_amount),
            split_basis=_text(row.split_basis),
            warning_flags=_source_currency_warnings(source, row.warning_flags),
            is_user_modified=False,
            amount_origin="auto",
            source_batch_id=_text(source.get("source_batch_id")),
            output_revision=output_revision,
            contract_allocation=deepcopy(getattr(row, "contract_allocation", {}) or {}),
        )
        for row in split_rows
    ]


def _matching_mapping(
    source: dict[str, Any], mappings: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    raw = _json_dict(source.get("raw_json"))
    values = [
        source.get("desc_project"),
        source.get("desc_project_addr"),
        source.get("sw_project_addr"),
        raw.get("source_project_token"),
        raw.get("source_project_text"),
    ]
    for value in values:
        for token in split_multi_token(str(value or "")):
            mapping = mappings.get(_text(token))
            if mapping is not None:
                return mapping
    return None


def _matching_exact_project(
    source: dict[str, Any], exact_projects: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    raw = _json_dict(source.get("raw_json"))
    values = [
        source.get("desc_project"),
        source.get("desc_project_addr"),
        source.get("sw_project_addr"),
        raw.get("source_project_token"),
        raw.get("source_project_text"),
    ]
    matches: dict[str, dict[str, Any]] = {}
    for value in values:
        for token in split_multi_token(str(value or "")):
            mapping = exact_projects.get(_text(token).casefold())
            if mapping is not None:
                matches.setdefault(_text(mapping.get("project_id")), mapping)
    if len(matches) == 1:
        return next(iter(matches.values()))
    return None


def _automatic_project_mapping(
    source: dict[str, Any],
    split_rows: list[SplitRow],
    *,
    mappings: dict[str, dict[str, Any]],
    exact_projects: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Apply only the exact-name fallback from the approved recognition path.

    ``cloud_project_mapping`` is retained for migration/readback compatibility,
    but it is not an automatic recognition oracle. User-confirmed project values
    are preserved separately by ``_manual_projection_rows``.
    """
    del mappings
    parent_ids = {row.parent_row_id for row in split_rows if row.parent_row_id}
    leaf_count = sum(row.row_id not in parent_ids for row in split_rows)
    if leaf_count != 1:
        return None
    return _matching_exact_project(source, exact_projects)


def _manual_projection_rows(
    source: dict[str, Any],
    *,
    record_id: int,
    manual_rows: list[dict[str, Any]] | tuple[PackedManualProjectionRow, ...],
    output_revision: int,
) -> list[FlowLeafProjectionRow]:
    from costflow.services.contract_manual_migration import manual_allocation_protection
    from costflow.services.contract_override_state import contract_restore_warning_flags

    from .manual_source_amounts import amount_origin

    retained_rows = [_unpack_manual_projection_row(packed) for packed in manual_rows]
    unpacked_rows = [row for row in retained_rows if not _int(row.get("is_deleted"))]
    protections = {
        _text(row.get("row_id")): manual_allocation_protection(
            row, contract_override={} if row.get("has_manual_contract_override") else None
        )
        for row in unpacked_rows
    }
    # Tombstones keep a level-1/2 group empty after its last child is deleted.
    # An active level-0 root is explicitly unsplit, however: historic children
    # must not hide its amount when no active child remains.
    parent_ids = {
        _text(row.get("parent_row_id"))
        for row in retained_rows
        if _text(row.get("parent_row_id"))
    }
    active_parent_ids = {_text(row.get("parent_row_id")) for row in unpacked_rows
                         if _text(row.get("parent_row_id"))}
    return [
        FlowLeafProjectionRow(
            org_id=ORG_ID,
            source_key=_text(source.get("source_key")),
            record_key=_text(source.get("record_key")),
            record_id=record_id,
            row_id=_text(row.get("row_id")),
            parent_row_id=_text(row.get("parent_row_id")) or None,
            level=_int(row.get("level")),
            sort_order=_int(row.get("sort_order")),
            is_leaf=(_text(row.get("row_id")) not in active_parent_ids and (
                (_int(row.get("level")) == 0 and not _text(row.get("parent_row_id")))
                or _text(row.get("row_id")) not in parent_ids)),
            project_name=_text(row.get("project_name")),
            cost_code=_text(row.get("cost_code")),
            recognized_project_id=_text(row.get("recognized_project_id")),
            recognized_project_state=_text(row.get("recognized_project_state")),
            recognized_project_name=_text(row.get("recognized_project_name")),
            recognized_cost_code=_text(row.get("recognized_cost_code")),
            recognized_cost_code_state=_text(row.get("recognized_cost_code_state")),
            recognized_cost_code_desc=_text(row.get("recognized_cost_code_desc")),
            split_amount=_float(row.get("split_amount")),
            split_basis=_text(row.get("split_basis")),
            warning_flags=_source_currency_warnings(source, contract_restore_warning_flags(
                _warning_flags(row.get("warning_flags")), row.get("contract_override_raw_json"))),
            is_user_modified=bool(_int(row.get("is_user_modified"))),
            amount_origin=amount_origin(row),
            attribution_locked=protections[_text(row.get("row_id"))].attribution_locked,
            protected_fields=tuple(sorted(protections[_text(row.get("row_id"))].protected_fields)),
            source_batch_id=_text(source.get("source_batch_id")),
            output_revision=output_revision,
            contract_allocation=deepcopy(_json_dict(row.get("raw_json")).get("contract_allocation") or {}),
            automatic_contract_attribution=(
                _json_dict(row.get("raw_json")).get("contract_attribution_origin") == "automatic"
                and not row.get("has_manual_contract_override")
                and "attributed_contract" not in _json_dict(row.get("leaf_overrides_json"))),
            historical_contract_reset=(not row.get("has_manual_contract_override") and _text(row.get("row_id")) in source.get("_historical_contract_reset_rows",())),
        )
        for row in sorted(
            unpacked_rows,
            key=lambda item: (_int(item.get("sort_order")), _text(item.get("row_id"))),
        )
    ]


def _automatic_amount_ids(rows):
    """Only a persisted per-field marker proves an edited row was auto-priced."""
    return {_text(row.get("row_id")) for packed in rows
            if _json_dict((row := _unpack_manual_projection_row(packed)).get("leaf_overrides_json")).get(
                "__amount_origin_v1") == "auto"}


def _deleted_manual_row_ids(rows):
    return {_text(row.get("row_id")) for packed in rows
            if _int((row := _unpack_manual_projection_row(packed)).get("is_deleted"))}

def automatic_leaf_allocation(leaf, assessments, *, code_protected=False, changed_owner=False):
    """Refresh one automatic scope using the existing allocator, without splitting."""
    from dataclasses import asdict

    from costflow.services.contract_source_allocation import (
        FlowDetail,
        allocate_source_detail,
        money_minor,
    )

    metadata = leaf.contract_allocation or {}
    from costflow.services.contract_source_allocation import selected_expense_work

    selection = selected_expense_work(metadata, leaf.code)
    changed_supplier = changed_owner or ("supplier_key" in metadata and metadata["supplier_key"] != leaf.vendor_id)
    if (not changed_supplier and metadata.get("contract_id") and metadata.get("code") == leaf.code
            and metadata.get("project_id") == leaf.project_id
            and metadata.get("amount_minor") == money_minor(leaf.amount)):
        return None
    work = metadata.get("source_work") or {}
    source_item_id = metadata.get("source_item_id") or leaf.row_id
    description = (work.get("description", "") if isinstance(work, dict)
                   and work.get("source_item_id") == source_item_id else leaf.detail)
    # A missing item annotation must not erase an explicitly priced change
    # that the normal matcher would retain independently. Valid persisted
    # sibling allocations returned above are not vetoed by aggregate text.
    rows = allocate_source_detail(FlowDetail(source_item_id, leaf.project_id,
        leaf.vendor_id, money_minor(leaf.amount), leaf.code, description, code_protected=code_protected,
        selected_code=bool(selection), original_code_description=selection.get("original_code_description", ""),
        invoice_components=work.get("invoice_components", ()) if isinstance(work, dict)
            and work.get("source_item_id") == source_item_id else (),
        invoice_relation_state=work.get("invoice_relation_state", "") if isinstance(work, dict)
            and work.get("source_item_id") == source_item_id else "",
        source_supplier_name="" if getattr(leaf, "vendor_is_manual", False) else getattr(leaf, "source_supplier_name", "")), assessments)
    if (len(rows) != 1 or (not rows[0].contract_id and not changed_supplier) or rows[0].project_id != leaf.project_id
            or rows[0].basis.startswith("remaining_contract_amount:")):
        return None
    allocation = {**metadata, **asdict(rows[0]), "supplier_key": leaf.vendor_id}
    allocation["contract_line_ids"] = list(rows[0].contract_line_ids)
    return allocation if allocation != metadata else None


def project_manual_leaf_update(current: FlowLeafProjectionRow, manual: FlowLeafProjectionRow,
                               *, output_revision: int) -> FlowLeafProjectionRow:
    """Derive one locked, validated scalar edit without rebuilding its siblings.

    The caller owns permissions, OCC and the surrounding financial transaction.
    Structure changes must use the full tree path; this entry cannot create,
    delete or reparent rows or change their source identity.
    """
    identity = ("org_id", "source_key", "record_key", "record_id", "row_id",
                "parent_row_id", "level", "sort_order", "project_name", "cost_code")
    if (not current.is_leaf or not manual.is_leaf or not manual.is_user_modified
            or any(getattr(current, key) != getattr(manual, key) for key in identity)):
        raise ValueError("scalar leaf edit requires the same active leaf identity and structure")
    if type(output_revision) is not int or output_revision <= current.output_revision:
        raise ValueError("scalar leaf edit requires a newer output revision")
    return replace(_merge_manual_leaf(current, manual), output_revision=output_revision)


def annotate_manual_source_amounts(rows, source_amount):
    """Keep manual splits intact, publishing their difference with the new total."""
    from .manual_source_amounts import enabled, split_difference

    if not enabled():
        return [replace(row, warning_flags=tuple(flag for flag in row.warning_flags
                if not flag.startswith("manual_split_total_mismatch:") and flag != "legacy_manual_amount_unknown"))
                for row in rows]

    leaves = [row for row in rows if row.is_leaf]
    protected = any(row.attribution_locked or row.recognized_cost_code_state == "user"
                    or row.is_user_modified and row.amount_origin != "auto" for row in leaves)
    difference = split_difference(source_amount, [row.split_amount for row in leaves]) if protected else None
    result = []
    for row in rows:
        previous = any(flag.startswith("manual_split_total_mismatch:") for flag in row.warning_flags)
        flags = [flag for flag in row.warning_flags if not flag.startswith("manual_split_total_mismatch:")
                 and not (previous and flag == "split_amount_total_mismatch")
                 and flag != "legacy_manual_amount_unknown"]
        if row.is_user_modified and row.amount_origin == "legacy_unknown":
            flags.append("legacy_manual_amount_unknown")
        if difference:
            flags.extend(["split_amount_total_mismatch", "manual_split_total_mismatch:" + ":".join(difference)])
        result.append(replace(row, warning_flags=tuple(dict.fromkeys(flags))))
    return result


def _merge_manual_leaf(automatic: FlowLeafProjectionRow, manual: FlowLeafProjectionRow) -> FlowLeafProjectionRow:
    from costflow.services.contract_source_allocation import SOURCE_CONTRACT_REVIEW_BASES

    from .manual_source_amounts import effective_amount

    attribution_locked = "attributed_contract" in manual.protected_fields and not manual.historical_contract_reset
    # A note/project edit does not own the amount. Preserve topology and each
    # explicitly manual field, without freezing unrelated automatic values.
    project_is_manual = manual.recognized_project_state in {
        "user",
        "manual_override",
        "ignored",
    } or "recognized_project_id" in manual.protected_fields
    cost_code_is_manual = (manual.recognized_cost_code_state == "user"
                           or attribution_locked
                           or "recognized_cost_code" in manual.protected_fields)
    amount = (manual.split_amount if "split_amount" in manual.protected_fields else
              automatic.split_amount if manual.amount_origin == "auto" else
              effective_amount(automatic.split_amount, manual.split_amount, manual.amount_origin)
              if manual.is_user_modified else automatic.split_amount)
    allocation = deepcopy(manual.contract_allocation if attribution_locked else automatic.contract_allocation)
    # Older retained manual rows stored the selected agreement without source
    # lineage. Keep this choice on its original row unless explicitly released.
    legacy_choice = (manual.is_user_modified and manual.contract_allocation.get("contract_id")
                     and not manual.contract_allocation.get("source_item_id")
                     and not manual.automatic_contract_attribution and not manual.historical_contract_reset)
    if legacy_choice:
        allocation = deepcopy(manual.contract_allocation)
    reset_conflict = False
    if manual.historical_contract_reset or manual.automatic_contract_attribution:
        # The one-run exception owns only contract attribution, never these
        # manual money/project/code authorities, even if a contract edit set them.
        reset_conflict = (amount != automatic.split_amount
            or (project_is_manual and manual.recognized_project_id != automatic.recognized_project_id)
            or (cost_code_is_manual and manual.recognized_cost_code != automatic.recognized_cost_code))
        allocation = {} if reset_conflict else deepcopy(automatic.contract_allocation)
    if not attribution_locked and allocation and allocation != manual.contract_allocation and (
            project_is_manual and manual.recognized_project_id != automatic.recognized_project_id
            or cost_code_is_manual and manual.recognized_cost_code != automatic.recognized_cost_code):
        # The effective scope owns attribution. Never carry the previous automatic
        # contract across a manual scope change.
        allocation = {}
    if allocation:
        from costflow.services.contract_source_allocation import money_minor

        # The manual amount is independent authority. Keep source identity and
        # chosen contract evidence, but do not publish an obsolete leaf amount.
        allocation["amount_minor"] = money_minor(amount)
    # A source conflict still needs review after overlaying a manual project,
    # code or amount. An active manual contract choice remains its own authority.
    review_flags = (tuple(flag for flag in automatic.warning_flags
                         if flag in SOURCE_CONTRACT_REVIEW_BASES)
                    if "attributed_contract" not in manual.protected_fields or manual.historical_contract_reset
                    or manual.automatic_contract_attribution else ())
    return replace(
        manual,
        project_name=(automatic.project_name if not project_is_manual
                      and "project_name" not in manual.protected_fields and automatic.contract_allocation.get("source_item_id")
                      else manual.project_name),
        split_amount=amount,
        recognized_project_id=(
            manual.recognized_project_id
            if project_is_manual
            else automatic.recognized_project_id
        ),
        recognized_project_state=(
            manual.recognized_project_state
            if project_is_manual
            else automatic.recognized_project_state
        ),
        recognized_project_name=(
            manual.recognized_project_name
            if project_is_manual
            else automatic.recognized_project_name
        ),
        recognized_cost_code=(
            manual.recognized_cost_code
            if cost_code_is_manual
            else automatic.recognized_cost_code
        ),
        recognized_cost_code_state=(
            manual.recognized_cost_code_state
            if cost_code_is_manual
            else automatic.recognized_cost_code_state
        ),
        recognized_cost_code_desc=(
            manual.recognized_cost_code_desc
            if cost_code_is_manual
            else automatic.recognized_cost_code_desc
        ),
        contract_allocation=allocation,
        warning_flags=tuple(dict.fromkeys((*manual.warning_flags, *review_flags,
            *(('historical_contract_reset_protected_flow_conflict',) if reset_conflict else ())))),
    )


def _native_parent_id(row):
    """Discard only split suffixes appended by source_flow_details."""
    item = row.contract_allocation.get("source_item_id") or ""
    return re.split(r":(?:listing|door|due|quantity|destination|shift|timesheet|daily|milestone|project):",
                    item, maxsplit=1)[0]


def _refresh_retained_selector(row, items, leaves, index):
    """A retained split can lack an item id and still have one provable expense code."""
    from costflow.services.contract_source_allocation import money_minor
    from costflow.services.cost_code_utils import flow_dictionary_cost_code

    if (not row.is_leaf or row.attribution_locked or not index or not items
            or row.recognized_cost_code_state in {"user", "manual_override", "ignored"}
            or {"recognized_cost_code", "attributed_contract"}.intersection(row.protected_fields)
            or row.contract_allocation.get("source_work", {}).get("expense_code")):
        return row
    # Every item must agree, or a unique automatic item must agree in both
    # project and cents. Do not apply a whole-form label to a different trade.
    choices = {flow_dictionary_cost_code(item.get("code"), index) if isinstance(item, dict) else ""
               for item in items}
    if len(choices) == 1:
        code = next(iter(choices))
    else:
        same_owner = [leaf for leaf in leaves if row.recognized_project_id
                      and leaf.recognized_project_id == row.recognized_project_id]
        matches = [leaf for leaf in same_owner if money_minor(leaf.split_amount) == money_minor(row.split_amount)]
        if (not matches and len(same_owner) == 1 and row.recognized_cost_code.endswith("-0000")
                and row.recognized_project_state not in {"user", "manual_override"}
                and same_owner[0].recognized_cost_code[:6] == row.recognized_cost_code[:6]):
            matches = same_owner
        if len(matches) != 1:
            return row
        code = matches[0].contract_allocation.get("source_work", {}).get("expense_code")
        if code not in choices:
            return row
    if not code or (code == row.recognized_cost_code and (row.contract_allocation
                    or "manual_source_item_mapping_required" not in row.warning_flags)):
        return row
    # No old automatic deduction is valid for a changed expense until the
    # contract worker checks coverage again against the new selection.
    item_id = "retained:fragment:" + row.row_id
    allocation = dict(source_item_id=item_id, code=code, amount_minor=money_minor(row.split_amount),
                      project_id=row.recognized_project_id or ("raw:" + row.recognized_project_name
                                                             if row.recognized_project_name else ""),
                      contract_id="", contract_line_ids=[], basis="independent_no_eligible_contract",
                      source_work={"source_item_id": item_id, "expense_code": code})
    return replace(row, recognized_cost_code=code, recognized_cost_code_desc=index.by_code[code].desc_zh,
                   recognized_cost_code_state="confirmed", contract_allocation=allocation)


def _refresh_fragment_codes(source, leaves, rows, index=None):
    """Link a retained fragment to its unique verified selector, without moving its money."""
    from costflow.services.contract_source_allocation import money_minor
    from costflow.services.cost_code_utils import source_cost_code_items

    packet = _json_dict((source.get("_original_source") or source).get("raw_json")).get("_original_form")
    items = packet.get("native_details") if isinstance(packet, dict) else None
    if not items and source.get("source_key") == "ramp" and len(source_cost_code_items(source.get("sw_cost_code"))) == 1:
        # The ordinary adapter numbers the single original selector from zero.
        items = [{"source_item_id": "0", "code": source["sw_cost_code"]}]
    if not isinstance(items, list) or not items:
        return rows
    selections = {}
    for item in items:
        if not isinstance(item, dict) or not item.get("source_item_id"):
            continue
        tokens = source_cost_code_items(item.get("code"))
        if len(tokens) == 1:
            selections.setdefault(tokens[0], []).append(str(item["source_item_id"]))
    result = []
    for row in rows:
        row = _refresh_retained_selector(row, items, leaves, index)
        tokens = source_cost_code_items(row.cost_code)
        ids = selections.get(tokens[0], ()) if len(tokens) == 1 else ()
        if (not row.is_leaf or len(ids) != 1 or row.contract_allocation or row.attribution_locked
                or row.recognized_cost_code_state in {"user", "manual_override"}
                or "manual_source_item_mapping_required" not in row.warning_flags):
            result.append(row)
            continue
        candidates = [r for r in leaves if _native_parent_id(r).endswith(":" + ids[0])
                      and r.recognized_cost_code and r.contract_allocation.get("source_work", {}).get("expense_code")]
        if len({(_native_parent_id(r), r.recognized_cost_code, r.recognized_cost_code_desc)
                for r in candidates}) != 1:
            result.append(row)
            continue
        current = candidates[0]
        code = current.recognized_cost_code
        fragment = _native_parent_id(current) + ":fragment:" + row.row_id
        project = row.recognized_project_id or ("raw:" + row.recognized_project_name if row.recognized_project_name else "")
        work = current.contract_allocation["source_work"]
        if len(candidates) > 1:
            work = {k: work[k] for k in ("expense_code", "original_code_description") if k in work}
        allocation = dict(source_item_id=fragment, project_id=project, code=code, amount_minor=money_minor(row.split_amount),
                          contract_id="", contract_line_ids=[], basis="independent_no_eligible_contract",
                          source_work={**work, "source_item_id": fragment})
        result.append(replace(row, recognized_cost_code=code, recognized_cost_code_desc=current.recognized_cost_code_desc,
                              recognized_cost_code_state=current.recognized_cost_code_state,
                              contract_allocation=allocation))
    return result


def _restore_priced_equal_split(automatic, saved, items, evidence, automatic_amount_ids):
    """A balanced historic average may still have lost the original priced lines."""
    from costflow.services.contract_source_allocation import money_minor

    old = [row for row in saved if row.is_leaf]
    current = [row for row in automatic if row.is_leaf]
    if (len(old) < 2 or len(old) == len(items) or len(current) != len(items)
            or any(r.split_basis != "平均拆分" for r in old)
            or any(r.attribution_locked or r.recognized_project_state == "ignored"
                   or r.recognized_cost_code_state in {"user", "manual_override", "ignored"}
                   or set(r.protected_fields) - {"recognized_project_id"}
                   or r.is_user_modified and not r.is_leaf
                   or (r.amount_origin != "auto" and r.row_id not in automatic_amount_ids) for r in saved)):
        return None
    prices = [money_minor(row.split_amount) for row in old]
    if (max(prices) - min(prices) > 1 or sorted(money_minor(i["amount"]) for i in items)
            != sorted(money_minor(r.split_amount) for r in current)):
        return None
    edits = {}
    for row in old:
        if row.recognized_project_state not in {"user", "manual_override"} and not row.protected_fields:
            continue
        if not row.recognized_project_id:
            return None
        label = row.project_name.strip().casefold().rstrip(".")
        matches = [r for r in current if label and any(
            line.strip().rstrip(".") == label for field in evidence[r.row_id] for line in field.splitlines())]
        if not matches:
            matches = [r for r in current if r.recognized_project_id == row.recognized_project_id]
        if not matches or (len(matches) > 1 and any(
                r.recognized_project_id != row.recognized_project_id for r in matches)):
            return None
        for target in matches:
            if target.row_id in edits and edits[target.row_id].recognized_project_id != row.recognized_project_id:
                return None
            edits[target.row_id] = row
    merged = []
    for target in automatic:
        if target.row_id not in edits:
            merged.append(target)
            continue
        chosen = edits[target.row_id]
        overlay = replace(target, is_user_modified=True, protected_fields=("recognized_project_id",),
                          recognized_project_id=chosen.recognized_project_id, recognized_project_state="user",
                          recognized_project_name=chosen.recognized_project_name, amount_origin="auto",
                          contract_allocation={})
        updated = _merge_manual_leaf(target, overlay)
        if not updated.contract_allocation:
            lineage = {**target.contract_allocation, "contract_id": "", "contract_line_ids": [],
                       "project_id": updated.recognized_project_id,
                       "code": updated.recognized_cost_code, "basis": "manual_source_scope"}
            updated = replace(updated, contract_allocation=lineage)
        merged.append(updated)
    return merged


def _restore_native_rows(source, automatic, saved, automatic_amount_ids=frozenset()):
    """Restore a lost priced schedule, never infer edit ownership from row order."""
    from costflow.services.contract_source_allocation import money_minor

    leaves = [r for r in automatic if r.is_leaf]
    if len(leaves) < 2 or not saved or any(
        r.amount_origin == "manual" or r.contract_allocation.get("contract_id")
        or set(r.protected_fields) - {"recognized_cost_code", "recognized_project_id"}
        for r in saved
    ):
        return None
    packet = _json_dict((source.get("_original_source") or source).get("raw_json")).get("_original_form")
    items = packet.get("native_details") if isinstance(packet, dict) else None
    if not isinstance(items, list) or not 2 <= len(items) <= len(leaves):
        return None
    total = sum(money_minor(r.split_amount) for r in leaves)
    balanced = total == sum(money_minor(r.split_amount) for r in saved if r.is_leaf)
    try:
        if total != money_minor(source.get("amount")) or not all(
                isinstance(i, dict) and i.get("source_item_id") and money_minor(i.get("amount")) for i in items):
            return None
    except ValueError:
        return None
    ids = {str(i["source_item_id"]): i for i in items}
    if len(ids) != len(items):
        return None
    evidence = {}
    by_selector = {}
    covered = set()
    from costflow.services.cost_code_utils import source_cost_code_items

    for row in leaves:
        item = _native_parent_id(row)
        matching = [uid for uid in ids if item.endswith(":" + uid)]
        if len(matching) != 1:
            return None
        covered.add(matching[0])
        bound = ids[matching[0]]
        evidence[row.row_id] = {_text(bound.get(k)).casefold() for k in ("project", "work_description")}
        selectors = source_cost_code_items(bound.get("code"))
        if len(selectors) == 1:
            by_selector.setdefault((selectors[0], money_minor(row.split_amount)), []).append(row)
    if covered != ids.keys():
        return None
    if balanced:
        priced = _restore_priced_equal_split(automatic, saved, items, evidence, automatic_amount_ids)
        if priced:
            return priced
        # A project edit alone cannot freeze a retired inferred code. Keep
        # the existing tree and require a bijection of selector and cents.
        pending = {row.row_id for row in leaves}
        refreshed = []
        for old in saved:
            if not old.is_leaf:
                refreshed.append(old)
                continue
            selectors = source_cost_code_items(old.cost_code)
            if len(selectors) != 1:
                return None
            found = by_selector.get((selectors[0], money_minor(old.split_amount)), ())
            if len(found) != 1 or found[0].row_id not in pending:
                return None
            current = found[0]
            pending.remove(current.row_id)
            if ("recognized_cost_code" not in old.protected_fields
                    and old.recognized_cost_code_state not in {"user", "manual_override"}
                    and current.recognized_cost_code and not old.contract_allocation):
                old = replace(old, recognized_cost_code=current.recognized_cost_code,
                    recognized_cost_code_desc=current.recognized_cost_code_desc,
                    recognized_cost_code_state=current.recognized_cost_code_state)
            refreshed.append(old)
        if not pending:
            saved[:] = refreshed
        return None
    # The original edits remain in split_rows. Project-level evidence can
    # transfer a field only when both the old and new owner are unique.
    candidates = {}
    orphaned = False
    for old in saved:
        if not (old.is_user_modified or old.protected_fields):
            continue
        owner = old.recognized_project_id
        matches = [r for r in leaves if owner and r.recognized_project_id == owner]
        # A user may have moved this exact original address to a child site.
        # Match the original label, not a different row at the destination.
        if old.project_name and "recognized_project_id" in old.protected_fields:
            exact = [r for r in leaves if old.project_name.strip().casefold() in evidence[r.row_id]]
            if exact:
                matches = exact
        if len(matches) != 1 or not old.protected_fields:
            orphaned = True
            continue
        candidates.setdefault(matches[0].row_id, []).append(old)
    result = []
    for row in automatic:
        edits = candidates.get(row.row_id, [])
        if len(edits) != 1:
            orphaned |= bool(edits)
            result.append(row)
            continue
        old = edits[0]
        protected = replace(row, protected_fields=old.protected_fields, is_user_modified=True,
            recognized_project_id=old.recognized_project_id, recognized_project_name=old.recognized_project_name,
            recognized_project_state=old.recognized_project_state,
            recognized_cost_code=old.recognized_cost_code, recognized_cost_code_desc=old.recognized_cost_code_desc,
            recognized_cost_code_state=old.recognized_cost_code_state, amount_origin="auto", contract_allocation={})
        updated = _merge_manual_leaf(row, protected)
        if not updated.contract_allocation:
            # Invalidate the automatic deduction, retaining the actual form item.
            lineage = {**row.contract_allocation, "contract_id": "", "contract_line_ids": [],
                       "project_id": updated.recognized_project_id,
                       "code": updated.recognized_cost_code, "basis": "manual_source_scope"}
            updated = replace(updated, contract_allocation=lineage)
        result.append(updated)
    if orphaned:
        result = [replace(r, warning_flags=(*r.warning_flags, "manual_source_item_mapping_required"))
                  if r.is_leaf else r for r in result]
    return result


def _merge_manual_projection_rows(
    automatic_rows: list[FlowLeafProjectionRow],
    manual_rows: list[FlowLeafProjectionRow],
    *,
    deleted_row_ids: set[str] | frozenset[str] = frozenset(),
    automatic_amount_ids: set[str] | frozenset[str] = frozenset(),
    native_source: dict[str, Any] | None = None,
    source_bound: bool = False,
    scope_recomputed: bool = False,
    original_project: str = "",
    expense_index: CostCodeIndex | None = None,
    project_index: ProjectIndex | None = None,
    project_identities: dict[str, dict[str, Any]] | None = None,
) -> list[FlowLeafProjectionRow]:
    """Overlay manual edits while refreshing matching automatic recognition fields.

    A user restructure can add row ids that do not exist in today's automatic
    tree.  That topology must be preserved, but it must not freeze stale
    recognition on the unchanged automatic siblings in the same record.
    """
    # An explicitly removed automatic row must not return during recognition
    # refresh. Use retained manual parentage before finding descendants: a row
    # moved out of the deleted subtree must survive. Automatic parentage fills
    # in new source rows, including new descendants of a deleted node.
    source_leaves = [row for row in automatic_rows if row.is_leaf]
    if native_source and not deleted_row_ids and "_manual_source_amount" not in native_source:
        manual_rows = list(manual_rows)
        restored = _restore_native_rows(native_source, automatic_rows, manual_rows, automatic_amount_ids)
        if restored is not None:
            return restored
    blocked = set(deleted_row_ids)
    children = {}
    topology = {row.row_id: row for row in automatic_rows}
    topology.update((row.row_id, row) for row in manual_rows)
    for row in topology.values():
        children.setdefault(row.parent_row_id, []).append(row.row_id)
    pending = list(blocked)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in blocked:
                blocked.add(child)
                pending.append(child)
    automatic_rows = [row for row in automatic_rows if row.row_id not in blocked]
    manual_rows = [row for row in manual_rows if row.row_id not in blocked]
    manual_ids = {row.row_id for row in manual_rows}
    automatic_ids = {row.row_id for row in automatic_rows}
    if any(row.level not in {0, 1, 2, 3} for row in manual_rows):
        return manual_rows
    automatic_by_id = {row.row_id: row for row in automatic_rows}
    source_bound = source_bound or any(row.contract_allocation for row in automatic_rows)
    if (project_index is not None and len(manual_rows) == 1 and len(source_leaves) > 1
            and not deleted_row_ids):
        root = manual_rows[0]
        if (root.is_leaf and root.level == 0 and root.parent_row_id is None
                and root.recognized_project_state not in {"user", "ignored", "manual_override"}
                and not {"recognized_project_id", "project_name", "attributed_contract"}.intersection(root.protected_fields)
                and not root.contract_allocation.get("contract_id")
                and all(leaf.contract_allocation.get("source_item_id") for leaf in source_leaves)):
            from costflow.services.contract_source_allocation import money_minor

            actual = {leaf.recognized_project_id or leaf.recognized_project_name for leaf in source_leaves}
            owns_amount = ("split_amount" in root.protected_fields or
                           root.is_user_modified and root.amount_origin != "auto")
            balanced = sum(money_minor(leaf.split_amount) for leaf in source_leaves) == money_minor(root.split_amount)
            if len(actual) > 1 and "" not in actual and (not owns_amount or balanced):
                # The retained whole amount and each source-item charge agree.
                # A code edit belongs to all of this root's newly observed scopes.
                code_locked = ("recognized_cost_code" in root.protected_fields
                               or root.recognized_cost_code_state == "user")
                if not code_locked:
                    return automatic_rows
                result = []
                for row in automatic_rows:
                    preserved = replace(row, recognized_cost_code=root.recognized_cost_code,
                        recognized_cost_code_desc=root.recognized_cost_code_desc,
                        recognized_cost_code_state=root.recognized_cost_code_state,
                        protected_fields=("recognized_cost_code",), is_user_modified=True,
                        amount_origin="auto", contract_allocation={})
                    merged_row = _merge_manual_leaf(row, preserved)
                    if row.is_leaf and not merged_row.contract_allocation:
                        # Keep the source item identifiable when its old
                        # contract no longer matches the edited cost code.
                        lineage = {key: value for key, value in row.contract_allocation.items()
                                   if key in {"source_item_id", "source_work", "project_evidence", "amount_minor",
                                              "project_id", "supplier_key", "amount_origin"}}
                        lineage["code"] = root.recognized_cost_code
                        merged_row = replace(merged_row, contract_allocation=lineage)
                    result.append(merged_row)
                return result
    preserve_source_tree = source_bound and (
        not manual_ids.issubset(automatic_ids) or bool(deleted_row_ids)
        or any(row.row_id in automatic_by_id and
               (row.is_leaf, row.parent_row_id) !=
               (automatic_by_id[row.row_id].is_leaf, automatic_by_id[row.row_id].parent_row_id)
               for row in manual_rows))
    if manual_ids.issubset(automatic_ids) and not preserve_source_tree:
        merged = dict(automatic_by_id)
    else:
        merged = {row.row_id: row for row in manual_rows}
    # One current source item can refresh recognition on this record's retained
    # fragments without redistributing their amounts or assigning its contract.
    # Agreement among multiple new leaves is not source-item identity evidence.
    single_source_leaf = (source_leaves[0] if len(source_leaves) == 1
                          and source_leaves[0].row_id not in blocked
                          and source_leaves[0].contract_allocation.get("source_item_id") else None)
    own_project_rows: dict[str, FlowLeafProjectionRow] = {}
    for manual in manual_rows:
        automatic = automatic_by_id.get(manual.row_id)
        if (len(manual_rows) == 1 and manual.level == 0 and manual.is_leaf
                and manual.parent_row_id is None):
            own_project_rows[manual.row_id] = manual
        complete_unsplit_root = (len(manual_rows) == 1 and manual.level == 0 and manual.is_leaf
            and manual.parent_row_id is None and single_source_leaf is not None
            and (manual.org_id, manual.source_key, manual.record_key, manual.record_id)
            == (single_source_leaf.org_id, single_source_leaf.source_key,
                single_source_leaf.record_key, single_source_leaf.record_id))
        # Only a whole retained root can consume the new whole-source amount.
        # effective_amount still decides whether an auto/manual/legacy value wins.
        refresh_amount = single_source_leaf.split_amount if complete_unsplit_root else manual.split_amount
        if preserve_source_tree and scope_recomputed and manual.is_leaf:
            item = manual.contract_allocation.get("source_item_id")
            candidates = [r for r in source_leaves if item and r.contract_allocation.get("source_item_id") == item]
            if len(candidates) == 1 or complete_unsplit_root:
                fresh = candidates[0] if len(candidates) == 1 else single_source_leaf
                merged[manual.row_id] = _merge_manual_leaf(fresh, manual)
                continue
        if preserve_source_tree:
            # Even a reused root ID can now represent a different source item.
            # Retain every amount and relationship until mapping is explicit.
            item_id = manual.contract_allocation.get("source_item_id")
            if (automatic is not None and item_id and
                    item_id == automatic.contract_allocation.get("source_item_id")
                    and (manual.is_leaf, manual.parent_row_id) == (automatic.is_leaf, automatic.parent_row_id)):
                if not (manual.historical_contract_reset or manual.automatic_contract_attribution):
                    automatic = replace(automatic, split_amount=refresh_amount,
                                        contract_allocation=deepcopy(manual.contract_allocation))
            else:
                if manual.historical_contract_reset or manual.automatic_contract_attribution:
                    manual = replace(manual,contract_allocation={},warning_flags=tuple(dict.fromkeys(
                        (*manual.warning_flags,"historical_contract_reset_source_mapping_required"))))
                if (manual.is_leaf and not item_id and not manual.contract_allocation
                        and single_source_leaf is not None
                        and (manual.org_id, manual.source_key, manual.record_key, manual.record_id)
                        == (single_source_leaf.org_id, single_source_leaf.source_key,
                            single_source_leaf.record_key, single_source_leaf.record_id)):
                    automatic = replace(single_source_leaf, split_amount=refresh_amount,
                                        contract_allocation=deepcopy(manual.contract_allocation))
                    if not (len(manual_rows) == 1 and manual.level == 0 and manual.parent_row_id is None):
                        own_project_rows.pop(manual.row_id, None)
                else:
                    # Missing/multiple source items still require explicit
                    # mapping; never guess from row order or matching labels.
                    automatic = manual
                    own_project_rows[manual.row_id] = manual
        if automatic is not None:
            merged[manual.row_id] = _merge_manual_leaf(automatic, manual)
    if preserve_source_tree:
        merged = {key: replace(row, warning_flags=tuple(dict.fromkeys(
            (*row.warning_flags, "manual_source_item_mapping_required"))))
            for key, row in merged.items()}
    # Leaf membership belongs to the final tree. A retained parent can look
    # like a leaf in the partial manual input before automatic children return.
    # Preserve its identity/amount while preventing it from contributing again.
    parent_ids = {row.parent_row_id for row in merged.values() if row.parent_row_id}
    result = sorted(
        (replace(row, is_leaf=row.is_leaf and row.row_id not in parent_ids) for row in merged.values()),
        key=lambda row: (row.sort_order, row.row_id),
    )
    if project_index is None:
        return result
    resolver = ProjectResolver(project_index)
    identities = project_identities or {}
    # A retained equal split can still carry the exact declared door on
    # each child. Require the entire set, including distinct unknown sites.
    doors = [s.strip() for s in re.split(r"[,|]", original_project or "")]
    children = [r for r in result if r.is_leaf]
    if (len(children) == len(set(doors)) == len(doors) >= 2 and not deleted_row_ids
            and all(re.fullmatch(r"\d{2,5}", n) for n in doors)
            and {r.project_name for r in children} == set(doors)
            and all(r.split_basis == "平均拆分" and not r.contract_allocation for r in result)):
        from costflow.services.contract_source_allocation import cent_shares, money_minor

        total = sum(money_minor(r.split_amount) for r in source_leaves)
        prices = [money_minor(r.split_amount) for r in children]
        if (len(result) == len(children) + 1 and source_leaves
                and all(r.contract_allocation.get("source_item_id") for r in source_leaves)
                and not any(r.amount_origin == "manual"
                            or (r.amount_origin == "legacy_unknown" and r.row_id not in automatic_amount_ids)
                            or {"split_amount", "attributed_contract"}.intersection(r.protected_fields) for r in result)
                and len(set(prices)) == 1 and 0 < abs(sum(prices) - total) <= len(children) // 2):
            shares = iter(cent_shares(total, len(children)))
            result = [replace(r, split_amount=(next(shares) if r.is_leaf else total) / 100) for r in result]
        for pos, child in enumerate(result):
            if (not child.is_leaf or child.recognized_project_state in {"user", "manual_override", "ignored"}
                    or {"recognized_project_id", "project_name"}.intersection(child.protected_fields)):
                continue
            sites = resolver.declared_site_projects(child.project_name)
            if len(sites) == 1:
                site = sites[0]
                identity = identities.get(site.project_id, {})
                own_project_rows.pop(child.row_id, None)
                result[pos] = replace(child, recognized_project_id=identity.get("project_id") or site.project_id or "",
                                      recognized_project_name=identity.get("project_name") or site.project_name or site.original_name,
                                      recognized_project_state=site.state)
    for old in manual_rows:
        if old.project_name and old.project_name.isdigit() and retained_project_evidence(old.project_name, original_project) != old.project_name:
            own_project_rows[old.row_id] = old
    refreshed = []
    for row in result:
        manual = own_project_rows.get(row.row_id)
        # A retained sibling can have no current item mapping. Its old
        # automatic code is not authority after the dictionary retires it.
        if (manual and row.is_leaf and expense_index is not None and expense_index.by_code and row.recognized_cost_code
                and row.recognized_cost_code_state in {"confirmed", "suggested"}
                and "recognized_cost_code" not in manual.protected_fields
                and not row.contract_allocation.get("contract_id")
                and row.recognized_cost_code not in expense_index.by_code):
            from costflow.services.cost_code_utils import flow_dictionary_cost_code

            code = flow_dictionary_cost_code(manual.cost_code, expense_index)
            row = replace(row, recognized_cost_code=code,
                          recognized_cost_code_desc=expense_index.by_code[code].desc_zh if code else "",
                          recognized_cost_code_state="confirmed" if code else "unmatched")
        if not row.is_leaf or manual is None:
            refreshed.append(row)
            continue
        # Project identity belongs to this retained leaf's name, independently
        # of unavailable amount/contract item mapping. An explicit exclusion or
        # clear is authority, even if the old source overlay lost that state.
        if (manual.recognized_project_state in {"user", "manual_override", "ignored"}
                or "recognized_project_id" in manual.protected_fields):
            project_id, state, name = (manual.recognized_project_id,
                manual.recognized_project_state, manual.recognized_project_name)
        else:
            if ((row.contract_allocation.get("project_evidence") and row.contract_allocation.get("source_item_id"))
                    or (row.split_basis == "source_flow_pending" and row.recognized_project_name)):
                refreshed.append(row)
                continue
            recognized = recognize_split_project(resolver, retained_project_evidence(manual.project_name, original_project))
            identity = identities.get(recognized.project_id, {})
            project_id = _text(identity.get("project_id")) or recognized.project_id
            state = recognized.state
            name = _text(identity.get("project_name")) or recognized.project_name
        refreshed.append(replace(row, project_name=manual.project_name, recognized_project_id=project_id,
            recognized_project_state=state, recognized_project_name=name))
    return _refresh_fragment_codes(native_source, source_leaves, refreshed, expense_index) if native_source else refreshed


async def _insert_leaf_rows(
    cur: Any,
    rows: list[FlowLeafProjectionRow],
    *,
    table_name: str = "business_flow_projection_leaf_rows",
) -> None:
    if table_name not in {
        "business_flow_projection_leaf_rows",
        "costflow_cost_code_projection_candidates",
    }:
        raise ValueError("unsupported flow leaf projection target")
    await cur.executemany(
        f"""insert into {table_name}(
          org_id,source_key,record_key,record_id,row_id,parent_row_id,level,sort_order,is_leaf,
          project_name,cost_code,recognized_project_id,recognized_project_state,
          recognized_project_name,recognized_cost_code,recognized_cost_code_state,
          recognized_cost_code_desc,split_amount,split_basis,warning_flags,
          is_user_modified,source_batch_id,
          contract_allocation,output_revision
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s::jsonb,%s)""",
        [_leaf_values(row) for row in rows],
    )


async def _copy_leaf_rows(
    cur: Any,
    rows: list[FlowLeafProjectionRow],
    *,
    copy_batches: tuple[ProjectionCopyBatch, ...] = (),
    copy_batch_queue: asyncio.Queue[ProjectionCopyBatch | None] | None = None,
    table_name: str = "business_flow_projection_leaf_rows",
) -> int:
    if table_name not in {
        "business_flow_projection_leaf_rows",
        "costflow_cost_code_projection_candidates",
    }:
        raise ValueError("unsupported flow leaf projection target")
    copied_rows = 0
    async with cur.copy(
        f"""copy {table_name}(
          org_id,source_key,record_key,record_id,row_id,parent_row_id,level,sort_order,is_leaf,
          project_name,cost_code,recognized_project_id,recognized_project_state,
          recognized_project_name,recognized_cost_code,recognized_cost_code_state,
          recognized_cost_code_desc,split_amount,split_basis,warning_flags,
          is_user_modified,source_batch_id,
          contract_allocation,output_revision
        ) from stdin"""
    ) as copy:
        buffer = bytearray()

        async def append_chunk(chunk: bytes) -> None:
            if not chunk:
                return
            if buffer and len(buffer) + len(chunk) > COPY_BUFFER_BYTES:
                await copy.write(bytes(buffer))
                buffer.clear()
            if len(chunk) >= COPY_BUFFER_BYTES:
                await copy.write(chunk)
            else:
                buffer.extend(chunk)

        for batch in copy_batches:
            for chunk in batch.chunks:
                await append_chunk(chunk)
            copied_rows += batch.row_count
        if copy_batch_queue is not None:
            while True:
                batch = await copy_batch_queue.get()
                if batch is None:
                    break
                for chunk in batch.chunks:
                    await append_chunk(chunk)
                copied_rows += batch.row_count
        for row in rows:
            await append_chunk(_copy_line(row))
        if buffer:
            await copy.write(bytes(buffer))
    return copied_rows + len(rows)


def _projection_copy_batch(rows: list[FlowLeafProjectionRow]) -> ProjectionCopyBatch:
    chunks: list[bytes] = []
    buffer = bytearray()
    for row in rows:
        encoded = _copy_line(row)
        if buffer and len(buffer) + len(encoded) > COPY_BUFFER_BYTES:
            chunks.append(bytes(buffer))
            buffer.clear()
        buffer.extend(encoded)
    if buffer:
        chunks.append(bytes(buffer))
    return ProjectionCopyBatch(row_count=len(rows), chunks=tuple(chunks))


def _copy_line(row: FlowLeafProjectionRow) -> bytes:
    return ("\t".join(map(_copy_text_value, _leaf_values(row))) + "\n").encode("utf-8")


def _copy_text_value(value: Any) -> str:
    if value is None:
        return r"\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    text = str(value)
    if "\\" not in text and "\t" not in text and "\n" not in text and "\r" not in text:
        return text
    return text.replace("\\", r"\\").replace("\t", r"\t").replace("\n", r"\n").replace("\r", r"\r")


def _leaf_values(row: FlowLeafProjectionRow) -> tuple[Any, ...]:
    return (
        row.org_id,
        row.source_key,
        row.record_key,
        row.record_id,
        row.row_id,
        row.parent_row_id,
        row.level,
        row.sort_order,
        row.is_leaf,
        row.recognized_project_name if row.is_leaf else row.project_name,
        row.cost_code,
        row.recognized_project_id,
        row.recognized_project_state,
        row.recognized_project_name,
        row.recognized_cost_code,
        row.recognized_cost_code_state,
        row.recognized_cost_code_desc,
        row.split_amount,
        row.split_basis,
        json.dumps(list(row.warning_flags), ensure_ascii=False, separators=(",", ":")),
        row.is_user_modified,
        row.source_batch_id,
        json.dumps(row.contract_allocation, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
        row.output_revision,
    )


def _source_bound_rules(source, source_bound=False):
    from costflow.integrations.original_form_input_status import has_original_form_input
    return bool(source_bound or has_original_form_input(source.get("_original_source") or source))


def _source_currency_warnings(source: Mapping[str, Any], flags) -> tuple[str, ...]:
    from costflow.services.original_form_input_summary import TOTAL_CHANGED_REASONS
    values = tuple(_text(flag) for flag in flags if _text(flag))
    if "_source_currency_blocked" in source:
        reason = _text(source["_source_currency_blocked"])
        values = tuple(flag for flag in values if flag != "source_currency_unsupported_or_ambiguous")
        if reason:
            values = (*values, reason)
    if "_source_total_changed" in source:
        values = tuple(flag for flag in values if flag not in TOTAL_CHANGED_REASONS)
        reason = source["_source_total_changed"]
        if reason in TOTAL_CHANGED_REASONS:
            values = (*values, reason)
    return tuple(dict.fromkeys(values))


def _warning_flags(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except json.JSONDecodeError:
            return ()
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(_text(item) for item in value if _text(item))


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _int(value: Any, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0

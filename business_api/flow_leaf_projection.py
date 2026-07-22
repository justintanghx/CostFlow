"""Qt-free adapter from authoritative PostgreSQL rows to SplitEngine leaves."""

from __future__ import annotations

import asyncio
import atexit
import json
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from typing import Any

from costflow.constants import (
    FLOW_PROJECTION_COPY_BUFFER_BYTES,
    FLOW_PROJECTION_LEAF_INSERT_BATCH_SIZE,
    FLOW_PROJECTION_PARALLEL_THRESHOLD,
    FLOW_PROJECTION_WORKER_LIMIT,
)
from costflow.cost_code import CostCodeEntry, CostCodeIndex, classify_level
from costflow.paths import (
    linux_cgroup_cpu_max_path,
    linux_cgroup_cpuset_effective_path,
)
from costflow.project_map import Project, ProjectIndex, make_project
from costflow.schema import COLUMN_KEYS, Record, record_id_for_key, split_multi_token
from costflow.split_engine import SplitEngine, SplitRow

from .job_control import checkpoint_job

ORG_ID = "local"
LEAF_INSERT_BATCH_SIZE = FLOW_PROJECTION_LEAF_INSERT_BATCH_SIZE
COPY_BUFFER_BYTES = FLOW_PROJECTION_COPY_BUFFER_BYTES
PROJECTION_PARALLEL_THRESHOLD = FLOW_PROJECTION_PARALLEL_THRESHOLD
PROJECTION_WORKER_LIMIT = FLOW_PROJECTION_WORKER_LIMIT
_PROJECTION_POOL: ProcessPoolExecutor | None = None
_PROJECTION_POOL_WORKERS = 0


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


@dataclass(frozen=True)
class ProjectionCopyBatch:
    """Compact worker result ready for one transactional PostgreSQL COPY."""

    row_count: int
    chunks: tuple[bytes, ...]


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
    if not sources:
        return 0
    manual_by_key, manual_by_record_id = await _manual_rows(cur, sources=sources)
    mappings = await _project_mappings(cur)
    runtime_job = job or {}
    total_sources = max(1, len(sources))
    await checkpoint_job(
        runtime_job,
        stage="flow_leaf_projection",
        current=0,
        total=total_sources,
    )
    project_rows = await _project_authority_rows(cur)
    project_index, exact_projects = _project_authority_from_rows(project_rows)
    cost_code_rows = await _cost_code_rows(cur)
    cost_code_index = _cost_code_index_from_rows(cost_code_rows)
    manual_sources: list[tuple[int, dict[str, Any]]] = []
    manual_rows_by_index: dict[int, list[dict[str, Any]]] = {}
    automatic_sources: list[tuple[int, dict[str, Any]]] = []
    for index, source in enumerate(sources):
        record = _record_from_source(source)
        manual = manual_by_key.get(record.record_key) or manual_by_record_id.get(record.record_id)
        if manual:
            manual_sources.append((index, source))
            manual_rows_by_index[index] = manual
        else:
            automatic_sources.append((index, source))

    automatic_projection_by_index, automatic_copy_batches = await _automatic_projection_batches(
        automatic_sources,
        project_rows=project_rows,
        cost_code_rows=cost_code_rows,
        mappings=mappings,
        exact_projects=exact_projects,
        output_revision=output_revision,
        sequential_engine=SplitEngine(project_index, cost_code_index),
    )
    manual_projection_by_index: dict[int, list[FlowLeafProjectionRow]] = {}
    if manual_sources:
        automatic_manual_rows = dict(
            _project_automatic_chunk(
                (
                    manual_sources,
                    project_rows,
                    cost_code_rows,
                    mappings,
                    exact_projects,
                    output_revision,
                    SplitEngine(project_index, cost_code_index),
                )
            )
        )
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
            )
    projection_rows_by_index = {
        **automatic_projection_by_index,
        **manual_projection_by_index,
    }
    pending_rows = [
        row for index in range(len(sources)) for row in projection_rows_by_index.get(index, ())
    ]
    persisted = await _persist_leaf_rows(
        cur,
        pending_rows,
        copy_batches=automatic_copy_batches,
    )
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
    manual_by_key, manual_by_record_id = await _manual_rows(cur, sources=sources)
    automatic_sources: list[tuple[int, dict[str, Any]]] = []
    for index, source in enumerate(sources):
        record = _record_from_source(source)
        if manual_by_key.get(record.record_key) or manual_by_record_id.get(record.record_id):
            continue
        automatic_sources.append((index, source))
    project_rows = await _project_authority_rows(cur)
    project_index, exact_projects = _project_authority_from_rows(project_rows)
    cost_code_rows = await _cost_code_rows(cur)
    mappings = await _project_mappings(cur)
    projected, copy_batches = await _automatic_projection_batches(
        automatic_sources,
        project_rows=project_rows,
        cost_code_rows=cost_code_rows,
        mappings=mappings,
        exact_projects=exact_projects,
        output_revision=0,
        sequential_engine=SplitEngine(
            project_index,
            _cost_code_index_from_rows(cost_code_rows),
        ),
    )
    rows = [
        row
        for index in range(len(sources))
        for row in projected.get(index, ())
    ]
    await _persist_leaf_rows(
        cur,
        rows,
        copy_batches=copy_batches,
        table_name="costflow_cost_code_projection_candidates",
    )
    await checkpoint_job(job, stage="cost_code_scan_compute", current=len(sources), total=len(sources))
    return len(sources)


async def _automatic_projection_batches(
    sources: list[tuple[int, dict[str, Any]]],
    *,
    project_rows: list[dict[str, Any]],
    cost_code_rows: list[dict[str, Any]],
    mappings: dict[str, dict[str, Any]],
    exact_projects: dict[str, dict[str, Any]],
    output_revision: int,
    sequential_engine: SplitEngine,
) -> tuple[dict[int, list[FlowLeafProjectionRow]], tuple[ProjectionCopyBatch, ...]]:
    worker_count = _projection_worker_count(len(sources))
    if worker_count == 1:
        return (
            dict(
                _project_automatic_chunk(
                    (
                        sources,
                        project_rows,
                        cost_code_rows,
                        mappings,
                        exact_projects,
                        output_revision,
                        sequential_engine,
                    )
                )
            ),
            (),
        )
    chunks = _balanced_chunks(sources, worker_count)
    loop = asyncio.get_running_loop()
    pool = _get_projection_pool(worker_count)
    futures: list[asyncio.Future[Any]] = []
    try:
        futures = [
            loop.run_in_executor(
                pool,
                _project_automatic_copy_chunk,
                (
                    chunk,
                    project_rows,
                    cost_code_rows,
                    mappings,
                    exact_projects,
                    output_revision,
                    None,
                ),
            )
            for chunk in chunks
        ]
        batches = await asyncio.gather(*futures)
    except BaseException:
        for future in futures:
            future.cancel()
        _discard_projection_pool(pool)
        raise
    return {}, tuple(batches)


def _get_projection_pool(worker_count: int) -> ProcessPoolExecutor:
    global _PROJECTION_POOL, _PROJECTION_POOL_WORKERS
    if _PROJECTION_POOL is not None and _PROJECTION_POOL_WORKERS == worker_count:
        return _PROJECTION_POOL
    if _PROJECTION_POOL is not None:
        _PROJECTION_POOL.shutdown(wait=False, cancel_futures=True)
    context = multiprocessing.get_context("spawn")
    _PROJECTION_POOL = ProcessPoolExecutor(
        max_workers=worker_count,
        mp_context=context,
    )
    _PROJECTION_POOL_WORKERS = worker_count
    return _PROJECTION_POOL


def _discard_projection_pool(pool: ProcessPoolExecutor | None = None) -> None:
    global _PROJECTION_POOL, _PROJECTION_POOL_WORKERS
    target = pool or _PROJECTION_POOL
    if target is None:
        return
    terminate = getattr(target, "terminate_workers", None)
    if callable(terminate):
        terminate()
    else:
        target.shutdown(wait=False, cancel_futures=True)
    if target is _PROJECTION_POOL:
        _PROJECTION_POOL = None
        _PROJECTION_POOL_WORKERS = 0


atexit.register(_discard_projection_pool)


def _project_automatic_chunk(
    payload: tuple[
        list[tuple[int, dict[str, Any]]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, dict[str, Any]],
        dict[str, dict[str, Any]],
        int,
        SplitEngine | None,
    ],
) -> list[tuple[int, list[FlowLeafProjectionRow]]]:
    (
        sources,
        project_rows,
        cost_code_rows,
        mappings,
        exact_projects,
        output_revision,
        engine,
    ) = payload
    if engine is None:
        project_index, _worker_exact_projects = _project_authority_from_rows(project_rows)
        engine = SplitEngine(project_index, _cost_code_index_from_rows(cost_code_rows))
    projected: list[tuple[int, list[FlowLeafProjectionRow]]] = []
    for source_index, source in sources:
        record = _record_from_source(source)
        split_rows = engine.auto_split(record)
        projected.append(
            (
                source_index,
                _automatic_projection_rows(
                    source,
                    split_rows,
                    output_revision=output_revision,
                    mapping=_automatic_project_mapping(
                        source,
                        split_rows,
                        mappings=mappings,
                        exact_projects=exact_projects,
                    ),
                ),
            )
        )
    return projected


def _project_automatic_copy_chunk(
    payload: tuple[
        list[tuple[int, dict[str, Any]]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, dict[str, Any]],
        dict[str, dict[str, Any]],
        int,
        SplitEngine | None,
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
        mappings,
        exact_projects,
        output_revision,
        engine,
    ) = payload
    if engine is None:
        project_index, _worker_exact_projects = _project_authority_from_rows(project_rows)
        engine = SplitEngine(project_index, _cost_code_index_from_rows(cost_code_rows))
    row_count = 0
    chunks: list[bytes] = []
    buffer = bytearray()
    for _source_index, source in sources:
        record = _record_from_source(source)
        split_rows = engine.auto_split(record)
        rows = _automatic_projection_rows(
            source,
            split_rows,
            output_revision=output_revision,
            mapping=_automatic_project_mapping(
                source,
                split_rows,
                mappings=mappings,
                exact_projects=exact_projects,
            ),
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


def _projection_worker_count(source_count: int) -> int:
    if source_count < PROJECTION_PARALLEL_THRESHOLD:
        return 1
    if multiprocessing.current_process().daemon:
        return 1
    configured = _int(
        os.environ.get("COSTFLOW_PROJECTION_WORKERS"),
        default=PROJECTION_WORKER_LIMIT,
    )
    return max(1, min(configured, PROJECTION_WORKER_LIMIT, _effective_cpu_count()))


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


async def _persist_leaf_rows(
    cur: Any,
    rows: list[FlowLeafProjectionRow],
    *,
    copy_batches: tuple[ProjectionCopyBatch, ...] = (),
    table_name: str = "business_flow_projection_leaf_rows",
) -> int:
    copy_row_count = sum(batch.row_count for batch in copy_batches)
    if not rows and not copy_row_count:
        return 0
    if callable(getattr(cur, "copy", None)):
        await _copy_leaf_rows(
            cur,
            rows,
            copy_batches=copy_batches,
            table_name=table_name,
        )
        return len(rows) + copy_row_count
    if copy_batches:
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
    select_sql = """select source.source_key,source.record_key,source.source_batch_id,
          source.source_row,source.revision,
          flow_type,request_no,status,desc_project,has_attachment,url,
          attachment_count,desc_reason,desc_details,desc_cost_code,sw_cost_code,
          payer,payee,amount,flow_split_amount,sw_split_amount,d_door_numbers,
          fg_door_numbers,desc_project_addr,sw_project_addr,split_row_type,
          split_basis,remark,source_sheet,source_record_id,source.raw_json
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
    sources = [dict(row) for row in await cur.fetchall()]
    return await _apply_source_overrides(cur, sources)


async def _apply_source_overrides(
    cur: Any,
    sources: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Apply durable legacy cell edits before the shared SplitEngine boundary."""
    source_by_record_id = {
        record_id_for_key(_text(source.get("record_key"))): source for source in sources
    }
    record_ids = sorted(record_id for record_id in source_by_record_id if record_id > 0)
    if not record_ids:
        return sources
    await cur.execute(
        """select record_id,"column",value from cell_state
        where org_id=%s and coalesce(is_deleted,0)=0 and record_id=any(%s)""",
        (ORG_ID, record_ids),
    )
    editable_fields = frozenset(COLUMN_KEYS)
    for raw in await cur.fetchall():
        row = dict(raw)
        field = _text(row.get("column"))
        source = source_by_record_id.get(_int(row.get("record_id")))
        if source is not None and field in editable_fields:
            source[field] = row.get("value")
    return sources


async def _manual_rows(
    cur: Any,
    *,
    sources: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
    record_keys = [_text(row.get("record_key")) for row in sources if _text(row.get("record_key"))]
    record_ids = [record_id_for_key(key) for key in record_keys]
    await cur.execute(
        """select distinct record_key,record_id
        from split_rows
        where org_id=%s and coalesce(is_deleted,0)=0
          and coalesce(is_user_modified,0)=1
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
    await cur.execute(
        """select row_id,record_id,record_key,parent_row_id,level,sort_order,
          project_name,cost_code,split_amount,recognized_project_id,
          recognized_project_state,recognized_project_name,recognized_cost_code,
          recognized_cost_code_state,recognized_cost_code_desc,split_basis,warning_flags,
          is_user_modified
        from split_rows selected
        where selected.org_id=%s and coalesce(selected.is_deleted,0)=0
          and (record_key=any(%s) or record_id=any(%s))
        order by record_id,sort_order,row_id""",
        (ORG_ID, manual_record_keys, manual_record_ids),
    )
    by_key: dict[str, list[dict[str, Any]]] = {}
    by_record_id: dict[int, list[dict[str, Any]]] = {}
    source_key_by_record_id = {
        record_id_for_key(record_key): record_key for record_key in record_keys
    }
    for raw in await cur.fetchall():
        row = dict(raw)
        record_id = _int(row.get("record_id"))
        by_record_id.setdefault(record_id, []).append(row)
        source_record_key = source_key_by_record_id.get(record_id, "")
        if source_record_key:
            by_key.setdefault(source_record_key, []).append(row)
        elif record_key := _text(row.get("record_key")):
            by_key.setdefault(record_key, []).append(row)
    return by_key, by_record_id


async def _project_authority(
    cur: Any,
) -> tuple[ProjectIndex, dict[str, dict[str, Any]]]:
    return _project_authority_from_rows(await _project_authority_rows(cur))


async def _project_authority_rows(cur: Any) -> list[dict[str, Any]]:
    await cur.execute(
        """select project_id,project_number,project_name,raw_json
        from cloud_project_master
        where org_id=%s and coalesce(is_deleted,0)=0
        order by coalesce(nullif(project_number,''),project_id),project_name""",
        (ORG_ID,),
    )
    return [dict(row) for row in await cur.fetchall()]


def _project_authority_from_rows(
    rows: list[dict[str, Any]],
) -> tuple[ProjectIndex, dict[str, dict[str, Any]]]:
    projects = [_project_from_row(row) for row in rows]
    exact_projects: dict[str, dict[str, Any]] = {}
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
            exact_projects.setdefault(token, mapping)
    return ProjectIndex(projects), exact_projects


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
        """select code,description,desc_zh,scope_en,scope_zh,level,sort_index
        from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0
        order by sort_index,code""",
        (ORG_ID,),
    )
    return [dict(row) for row in await cur.fetchall()]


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


def _project_from_row(row: dict[str, Any]) -> Project:
    project_id = _text(row.get("project_id"))
    project_number = _text(row.get("project_number"))
    raw = _json_dict(row.get("raw_json"))
    parent_override = raw.get("parent_id") if "parent_id" in raw else None
    return make_project(
        project_id,
        _text(row.get("project_name")),
        parent_override,
        project_number=project_number or project_id,
    )


def _record_from_source(source: dict[str, Any]) -> Record:
    record_key = _text(source.get("record_key"))
    record_id = record_id_for_key(record_key)
    if not record_key or record_id <= 0:
        raise RuntimeError("flow projection source row requires a stable record_key")
    normalized = {
        str(key): "" if value is None else str(value)
        for key, value in source.items()
        if key != "raw_json"
    }
    raw_json = _json_dict(source.get("raw_json"))
    for key, value in raw_json.items():
        normalized.setdefault(str(key), "" if value is None else str(value))
    return Record(
        record_id=record_id,
        excel_row=_int(source.get("source_row")),
        raw=dict(normalized),
        effective=dict(normalized),
        record_key=record_key,
    )


def _automatic_projection_rows(
    source: dict[str, Any],
    split_rows: list[SplitRow],
    *,
    output_revision: int,
    mapping: dict[str, Any] | None,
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
            recognized_project_id=_text(mapping.get("project_id"))
            if mapping
            else row.recognized_project_id,
            recognized_project_state=_text(mapping.get("mapping_state"))
            if mapping
            else row.recognized_project_state,
            recognized_project_name=_text(mapping.get("project_name"))
            if mapping
            else row.recognized_project_name,
            recognized_cost_code=row.recognized_cost_code,
            recognized_cost_code_state=row.recognized_cost_code_state,
            recognized_cost_code_desc=row.recognized_cost_code_desc,
            split_amount=float(row.split_amount),
            split_basis=_text(row.split_basis),
            warning_flags=tuple(_text(value) for value in row.warning_flags if _text(value)),
            is_user_modified=False,
            source_batch_id=_text(source.get("source_batch_id")),
            output_revision=output_revision,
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
    manual_rows: list[dict[str, Any]],
    output_revision: int,
) -> list[FlowLeafProjectionRow]:
    parent_ids = {
        _text(row.get("parent_row_id")) for row in manual_rows if _text(row.get("parent_row_id"))
    }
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
            is_leaf=_text(row.get("row_id")) not in parent_ids,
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
            warning_flags=_warning_flags(row.get("warning_flags")),
            is_user_modified=bool(_int(row.get("is_user_modified"))),
            source_batch_id=_text(source.get("source_batch_id")),
            output_revision=output_revision,
        )
        for row in sorted(
            manual_rows,
            key=lambda item: (_int(item.get("sort_order")), _text(item.get("row_id"))),
        )
    ]


def _merge_manual_projection_rows(
    automatic_rows: list[FlowLeafProjectionRow],
    manual_rows: list[FlowLeafProjectionRow],
) -> list[FlowLeafProjectionRow]:
    """Overlay leaf-only manual edits without deleting automatic sibling leaves."""
    manual_ids = {row.row_id for row in manual_rows}
    automatic_ids = {row.row_id for row in automatic_rows}
    if any(
        row.level not in {0, 3}
        or (row.parent_row_id is not None and row.parent_row_id in manual_ids)
        for row in manual_rows
    ) or not manual_ids.issubset(automatic_ids):
        return manual_rows
    automatic_by_id = {row.row_id: row for row in automatic_rows}
    merged = dict(automatic_by_id)
    for manual in manual_rows:
        automatic = automatic_by_id[manual.row_id]
        project_is_manual = manual.recognized_project_state in {"user", "manual_override"}
        cost_code_is_manual = manual.recognized_cost_code_state == "user"
        merged[manual.row_id] = replace(
            manual,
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
        )
    return sorted(merged.values(), key=lambda row: (row.sort_order, row.row_id))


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
          output_revision
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)""",
        [_leaf_values(row) for row in rows],
    )


async def _copy_leaf_rows(
    cur: Any,
    rows: list[FlowLeafProjectionRow],
    *,
    copy_batches: tuple[ProjectionCopyBatch, ...] = (),
    table_name: str = "business_flow_projection_leaf_rows",
) -> None:
    if table_name not in {
        "business_flow_projection_leaf_rows",
        "costflow_cost_code_projection_candidates",
    }:
        raise ValueError("unsupported flow leaf projection target")
    async with cur.copy(
        f"""copy {table_name}(
          org_id,source_key,record_key,record_id,row_id,parent_row_id,level,sort_order,is_leaf,
          project_name,cost_code,recognized_project_id,recognized_project_state,
          recognized_project_name,recognized_cost_code,recognized_cost_code_state,
          recognized_cost_code_desc,split_amount,split_basis,warning_flags,
          is_user_modified,source_batch_id,
          output_revision
        ) from stdin"""
    ) as copy:
        for batch in copy_batches:
            for chunk in batch.chunks:
                await copy.write(chunk)
        chunks: list[str] = []
        buffered_bytes = 0
        for row in rows:
            line = _copy_line(row).decode("utf-8")
            chunks.append(line)
            buffered_bytes += len(line.encode("utf-8"))
            if buffered_bytes >= COPY_BUFFER_BYTES:
                await copy.write("".join(chunks).encode("utf-8"))
                chunks.clear()
                buffered_bytes = 0
        if chunks:
            await copy.write("".join(chunks).encode("utf-8"))


def _copy_line(row: FlowLeafProjectionRow) -> bytes:
    return ("\t".join(_copy_text_value(value) for value in _leaf_values(row)) + "\n").encode(
        "utf-8"
    )


def _copy_text_value(value: Any) -> str:
    if value is None:
        return r"\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    return (
        str(value)
        .replace("\\", r"\\")
        .replace("\t", r"\t")
        .replace("\n", r"\n")
        .replace("\r", r"\r")
    )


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
        row.project_name,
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
        row.output_revision,
    )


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

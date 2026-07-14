"""Qt-free adapter from authoritative PostgreSQL rows to SplitEngine leaves."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from costflow.cost_code import CostCodeEntry, CostCodeIndex, classify_level
from costflow.project_map import ID_CHILD_PATTERN, Project, ProjectIndex
from costflow.schema import Record, record_id_for_key, split_multi_token
from costflow.split_engine import SplitEngine, SplitRow

from .job_control import checkpoint_job

ORG_ID = "local"
LEAF_INSERT_BATCH_SIZE = 1_000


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
    is_user_modified: bool
    source_batch_id: str
    output_revision: int


async def rebuild_flow_leaf_projection(
    cur: Any,
    *,
    source_key: str,
    output_revision: int,
    job: dict[str, Any] | None = None,
) -> int:
    """Replace the scoped automatic SplitEngine tree in the caller's transaction."""
    sources = await _source_rows(cur, source_key=source_key)
    await cur.execute(
        """delete from business_flow_projection_leaf_rows
        where (%s='' or source_key=%s)""",
        (source_key, source_key),
    )
    if not sources:
        return 0
    manual_by_key, manual_by_record_id = await _manual_rows(cur, sources=sources)
    mappings = await _project_mappings(cur)
    project_index, exact_projects = await _project_authority(cur)
    cost_code_index = await _cost_code_index(cur)
    engine = SplitEngine(project_index, cost_code_index)
    persisted = 0
    pending_rows: list[FlowLeafProjectionRow] = []
    runtime_job = job or {}
    total_sources = max(1, len(sources))
    await checkpoint_job(
        runtime_job,
        stage="flow_leaf_projection",
        current=0,
        total=total_sources,
    )
    for index, source in enumerate(sources, start=1):
        record = _record_from_source(source)
        manual = manual_by_key.get(record.record_key) or manual_by_record_id.get(record.record_id)
        if manual:
            projection_rows = _manual_projection_rows(
                source,
                record_id=record.record_id,
                manual_rows=manual,
                output_revision=output_revision,
            )
        else:
            projection_rows = _automatic_projection_rows(
                source,
                engine.auto_split(record),
                output_revision=output_revision,
                mapping=(
                    _matching_mapping(source, mappings)
                    or _matching_exact_project(source, exact_projects)
                ),
            )
        pending_rows.extend(projection_rows)
        while len(pending_rows) >= LEAF_INSERT_BATCH_SIZE:
            batch = pending_rows[:LEAF_INSERT_BATCH_SIZE]
            del pending_rows[:LEAF_INSERT_BATCH_SIZE]
            await _insert_leaf_rows(cur, batch)
            persisted += len(batch)
        if index % 100 == 0 or index == len(sources):
            await checkpoint_job(
                runtime_job,
                stage="flow_leaf_projection",
                current=index,
                total=total_sources,
            )
    if pending_rows:
        await _insert_leaf_rows(cur, pending_rows)
        persisted += len(pending_rows)
    return persisted


async def _source_rows(cur: Any, *, source_key: str) -> list[dict[str, Any]]:
    await cur.execute(
        """select * from source_transactions
        where coalesce(is_deleted,0)=0 and (%s='' or source_key=%s)
        order by source_key,record_key""",
        (source_key, source_key),
    )
    return [dict(row) for row in await cur.fetchall()]


async def _manual_rows(
    cur: Any,
    *,
    sources: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
    record_keys = [_text(row.get("record_key")) for row in sources if _text(row.get("record_key"))]
    record_ids = [record_id_for_key(key) for key in record_keys]
    await cur.execute(
        """select row_id,record_id,record_key,parent_row_id,level,sort_order,
          project_name,cost_code,split_amount,recognized_project_id,
          recognized_project_state,recognized_project_name,recognized_cost_code,
          recognized_cost_code_state,recognized_cost_code_desc,is_user_modified
        from split_rows
        where org_id=%s and coalesce(is_deleted,0)=0 and coalesce(is_user_modified,0)=1
          and (record_key=any(%s) or record_id=any(%s))
        order by record_id,sort_order,row_id""",
        (ORG_ID, record_keys, record_ids),
    )
    by_key: dict[str, list[dict[str, Any]]] = {}
    by_record_id: dict[int, list[dict[str, Any]]] = {}
    for raw in await cur.fetchall():
        row = dict(raw)
        record_key = _text(row.get("record_key"))
        if record_key:
            by_key.setdefault(record_key, []).append(row)
        else:
            by_record_id.setdefault(_int(row.get("record_id")), []).append(row)
    return by_key, by_record_id


async def _project_authority(
    cur: Any,
) -> tuple[ProjectIndex, dict[str, dict[str, Any]]]:
    await cur.execute(
        """select project_id,project_number,project_name,raw_json
        from cloud_project_master
        where org_id=%s and coalesce(is_deleted,0)=0
        order by coalesce(nullif(project_number,''),project_id),project_name""",
        (ORG_ID,),
    )
    rows = [dict(row) for row in await cur.fetchall()]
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
        for value in (row.get("project_name"), row.get("project_number")):
            token = _text(value).casefold()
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
    await cur.execute(
        """select code,description,desc_zh,scope_en,scope_zh,level,sort_index
        from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0
        order by sort_index,code""",
        (ORG_ID,),
    )
    entries = []
    for raw in await cur.fetchall():
        row = dict(raw)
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
    structure_number = project_number or project_id
    raw = _json_dict(row.get("raw_json"))
    parent_id = _text(raw.get("parent_id")) or None
    match = ID_CHILD_PATTERN.match(structure_number)
    is_parent = parent_id is None and (match is None or match.group(2) == "00")
    return Project(
        project_id=project_id,
        project_number=project_number,
        name=_text(row.get("project_name")),
        is_parent=is_parent,
        parent_id=parent_id,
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
            recognized_project_id=_text(mapping.get("project_id")) if mapping else row.recognized_project_id,
            recognized_project_state=_text(mapping.get("mapping_state")) if mapping else row.recognized_project_state,
            recognized_project_name=_text(mapping.get("project_name")) if mapping else row.recognized_project_name,
            recognized_cost_code=row.recognized_cost_code,
            recognized_cost_code_state=row.recognized_cost_code_state,
            recognized_cost_code_desc=row.recognized_cost_code_desc,
            split_amount=float(row.split_amount),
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


def _manual_projection_rows(
    source: dict[str, Any],
    *,
    record_id: int,
    manual_rows: list[dict[str, Any]],
    output_revision: int,
) -> list[FlowLeafProjectionRow]:
    parent_ids = {
        _text(row.get("parent_row_id"))
        for row in manual_rows
        if _text(row.get("parent_row_id"))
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
            is_user_modified=True,
            source_batch_id=_text(source.get("source_batch_id")),
            output_revision=output_revision,
        )
        for row in sorted(
            manual_rows,
            key=lambda item: (_int(item.get("sort_order")), _text(item.get("row_id"))),
        )
    ]


async def _insert_leaf_rows(cur: Any, rows: list[FlowLeafProjectionRow]) -> None:
    await cur.executemany(
        """insert into business_flow_projection_leaf_rows(
          org_id,source_key,record_key,record_id,row_id,parent_row_id,level,sort_order,is_leaf,
          project_name,cost_code,recognized_project_id,recognized_project_state,
          recognized_project_name,recognized_cost_code,recognized_cost_code_state,
          recognized_cost_code_desc,split_amount,is_user_modified,source_batch_id,
          output_revision
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        [
            (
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
                row.is_user_modified,
                row.source_batch_id,
                row.output_revision,
            )
            for row in rows
        ],
    )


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

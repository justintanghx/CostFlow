from __future__ import annotations

import asyncio
import json
import multiprocessing
import re
import time
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

import business_api.flow_leaf_projection as leaf_projection
from business_api.compute_projection_jobs import (
    complete_compute_job,
    run_compute_projection_jobs,
)
from business_api.flow_leaf_projection import (
    ProjectionCopyBatch,
    _apply_source_overrides,
    _automatic_projection_rows,
    _copy_text_value,
    _cost_code_index_from_rows,
    _manual_rows,
    _manual_tree_needs_automatic_overlay,
    _merge_manual_projection_rows,
    _persist_leaf_rows,
    _project_authority_from_rows,
    _project_automatic_chunk,
    _project_automatic_copy_chunk,
    _project_recognition_authority_from_rows,
    _projection_worker_count,
    _record_from_source,
    _source_rows,
    stage_cost_code_projection_candidates,
)
from business_api.flow_projection_jobs import (
    FlowProjectionResult,
    complete_flow_job,
    rebuild_flow_projection,
)
from business_api.job_control import (
    ComputeJobCancelled,
    bind_job_runtime_control,
    reset_job_runtime_control,
)
from costflow.constants import FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record, record_id_for_key
from costflow.split_engine import SplitEngine
from tests.test_additional_compute_jobs import _unit_dependency_guard  # noqa: F401


class _FakeEvent:
    def __init__(self) -> None:
        self._set = False

    def clear(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True


class _FakeSharedValue:
    def __init__(self, value: int = 0) -> None:
        self.value = value


class _FakeProcessContext:
    def __init__(self) -> None:
        self.events: list[_FakeEvent] = []
        self.values: list[_FakeSharedValue] = []

    def Event(self) -> _FakeEvent:
        event = _FakeEvent()
        self.events.append(event)
        return event

    def Value(self, _typecode: str, value: int) -> _FakeSharedValue:
        shared = _FakeSharedValue(value)
        self.values.append(shared)
        return shared


class _Cursor:
    def __init__(
        self,
        *,
        sources: list[dict[str, Any]],
        projects: list[dict[str, Any]],
        cost_codes: list[dict[str, Any]],
        manual_rows: list[dict[str, Any]] | None = None,
        overrides: list[dict[str, Any]] | None = None,
        mature_roots: list[dict[str, Any]] | None = None,
        vendors: list[dict[str, Any]] | None = None,
        contracts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.sources = sources
        self.projects = projects
        self.cost_codes = cost_codes
        self.manual_rows = list(manual_rows or [])
        self.overrides = list(overrides or [])
        self.mature_roots = list(mature_roots or [])
        self.vendors = list(vendors or [])
        self.contracts = list(contracts or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.current_sql = ""
        self.rowcount = 1
        self.executemany_calls = 0
        self.executemany_batch_sizes: list[int] = []

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.current_sql = " ".join(sql.split())
        self.calls.append((self.current_sql, tuple(params)))

    async def executemany(self, sql: str, params_seq) -> None:
        params_batch = list(params_seq)
        self.executemany_calls += 1
        self.executemany_batch_sizes.append(len(params_batch))
        for params in params_batch:
            await self.execute(sql, tuple(params))

    async def fetchone(self) -> dict[str, Any] | None:
        normalized = self.current_sql.lower()
        if "select revision from business_projection_revisions" in normalized:
            return {"revision": 4}
        if "as detail_rows" in normalized and "as rollup_rows" in normalized:
            return {"detail_rows": len(self.sources), "rollup_rows": 1}
        return None

    async def fetchall(self) -> list[dict[str, Any]]:
        normalized = self.current_sql.lower()
        if "/* empty_flow_candidates */" in normalized:
            # These source-tree fixtures retain projected leaves; no source
            # has an explicit complete-tree deletion to publish here.
            return []
        if normalized.startswith("with recursive known as materialized"):
            # This cursor has only the selected source records and no queued peers.
            return [{"source_key": source, "record_key": key} for source, key in self.calls[-1][1][1].obj]
        if "from cloud_project_mapping" in normalized or normalized.startswith("select caption as original_name"):
            return []
        if "item->>'work_description' work" in normalized:
            return [{"source_key": src["source_key"], "record_key": src["record_key"],
                     "caption": item.get("project"), "work": item["work_description"]}
                    for src in self.sources if isinstance(src.get("raw_json"), dict)
                    for form in [src["raw_json"].get("_original_form")] if isinstance(form, dict)
                    for items in [form.get("native_details")] if isinstance(items, list)
                    for item in items if isinstance(item, dict) and item.get("work_description")]
        if "from source_transactions" in normalized:
            return self.sources
        if "from cloud_project_master" in normalized:
            return self.projects
        if "from cloud_cost_code_dict" in normalized:
            return self.cost_codes
        if "from cloud_contract_ledger contract" in normalized:
            return self.contracts
        if "from cloud_vendor_master" in normalized:
            return self.vendors
        if "from business_retained_flow_recognition" in normalized:
            return []
        if "from split_rows" in normalized:
            if "parent_row_id is null" in normalized:
                return self.mature_roots
            if "select distinct record_key,record_id" in normalized and (
                "coalesce(is_user_modified,0)=1" in normalized
            ):
                return [row for row in self.manual_rows if bool(row.get("is_user_modified")) or bool(row.get("is_deleted"))]
            return self.manual_rows
        if "from cell_state" in normalized:
            return self.overrides
        raise AssertionError(f"unexpected fetchall query: {self.current_sql}")


class _CopyWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    async def __aenter__(self) -> _CopyWriter:
        return self

    async def __aexit__(self, *_args) -> None:
        return None

    async def write(self, chunk: bytes) -> None:
        self.chunks.append(chunk)


class _CopyCursor(_Cursor):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.copy_sql = ""
        self.copy_writer = _CopyWriter()

    def copy(self, sql: str) -> _CopyWriter:
        self.copy_sql = " ".join(sql.split())
        return self.copy_writer


class _MixedRecordKeyCursor:
    def __init__(self, changed: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        self._results = [[changed], rows]
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._results.pop(0)


class _CompletionCursor:
    def __init__(self, *, leaf_rows: int) -> None:
        self.leaf_rows = leaf_rows
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.current_sql = ""
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.current_sql = " ".join(sql.split())
        self.calls.append((self.current_sql, tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        if "business_flow_projection_outputs" in self.current_sql.lower():
            return {"output_revision": 5, "leaf_rows": self.leaf_rows}
        return None


class _SequenceCursor:
    def __init__(self, fetchones: list[dict[str, Any] | None]) -> None:
        self.fetchones = list(fetchones)
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))
        self.claim_mutex_pending = "costflow:compute-job-claim" in sql

    async def fetchone(self) -> dict[str, Any] | None:
        if getattr(self, "claim_mutex_pending", False):
            self.claim_mutex_pending = False
            return {"acquired": True}
        return self.fetchones.pop(0) if self.fetchones else None


class _CursorContext:
    def __init__(self, cursor: _SequenceCursor) -> None:
        self.cursor = cursor

    async def __aenter__(self) -> _SequenceCursor:
        return self.cursor

    async def __aexit__(self, *_args) -> None:
        return None


class _Connection:
    def __init__(self, cursor: _SequenceCursor) -> None:
        self.cursor_value = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> _CursorContext:
        return _CursorContext(self.cursor_value)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _source_row() -> dict[str, Any]:
    return {
        "source_key": "speed_lark",
        "record_key": "speed::1",
        "source_row": 2,
        "source_batch_id": "batch-7",
        "revision": 1,
        "amount": "100",
        "flow_split_amount": "60 | 40",
        "sw_split_amount": "",
        "sw_project_addr": "Project One | Project Two",
        "sw_cost_code": "01-00-0010 | 01-00-0020",
        "desc_project": "Project One | Project Two",
        "desc_details": "Project One | Project Two",
        "desc_reason": "",
    }


def _sleeping_process_worker(seconds: float) -> None:
    time.sleep(seconds)


def _project_rows() -> list[dict[str, Any]]:
    return [
        {
            "project_id": "P1",
            "project_number": "P1",
            "project_name": "Project One",
            "raw_json": {},
        },
        {
            "project_id": "P2",
            "project_number": "P2",
            "project_name": "Project Two",
            "raw_json": {},
        },
    ]


def _cost_code_rows() -> list[dict[str, Any]]:
    return [
        {
            "code": "01-00-0010",
            "description": "Framing Labor",
            "desc_zh": "",
            "scope_en": "",
            "scope_zh": "",
            "level": 3,
            "sort_order": 1,
        },
        {
            "code": "01-00-0020",
            "description": "Framing Material",
            "desc_zh": "",
            "scope_en": "",
            "scope_zh": "",
            "level": 3,
            "sort_order": 2,
        },
    ]


def _oracle_rows(source: dict[str, Any]):
    normalized = {key: "" if value is None else str(value) for key, value in source.items()}
    record = Record(
        record_id=record_id_for_key(source["record_key"]),
        excel_row=2,
        raw=normalized,
        effective=dict(normalized),
        record_key=source["record_key"],
    )
    projects = ProjectIndex(
        [
            Project(project_id="P1", project_number="P1", name="Project One"),
            Project(project_id="P2", project_number="P2", name="Project Two"),
        ]
    )
    codes = CostCodeIndex(
        [
            CostCodeEntry("01-00-0010", "Framing Labor", level=3, sort_index=1),
            CostCodeEntry("01-00-0020", "Framing Material", level=3, sort_index=2),
        ]
    )
    return SplitEngine(projects, codes).auto_split(record)


def _inserted_rows(cursor: _Cursor, table: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pattern = re.compile(rf"insert into {table}\s*\((.*?)\)\s*values", re.IGNORECASE)
    for sql, params in cursor.calls:
        match = pattern.search(sql)
        if match is None:
            continue
        columns = [item.strip() for item in match.group(1).split(",")]
        if len(columns) == len(params) + 1 and columns[-1] == "created_at":
            columns.pop()
        out.append(dict(zip(columns, params, strict=True)))
    return out


def test_flow_projection_persists_exact_local_oracle_leaf_tree() -> None:
    source = _source_row()
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
    )

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-leaf-1",
                "job_type": "rebuild_split_rows",
                "source_key": "speed_lark",
                "source_batch_id": "batch-7",
            },
        )
    )

    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    oracle = _oracle_rows(source)
    child_ids = {row.parent_row_id for row in oracle if row.parent_row_id}

    assert result.leaf_rows == len(oracle)
    assert cursor.executemany_calls == 1
    assert len(persisted) == len(oracle)
    assert {row["record_id"] for row in persisted} == {record_id_for_key("speed::1")}
    for expected, actual in zip(oracle, persisted, strict=True):
        assert actual == {
            "org_id": "local",
            "source_key": "speed_lark",
            "record_key": "speed::1",
            "record_id": record_id_for_key("speed::1"),
            "row_id": expected.row_id,
            "parent_row_id": expected.parent_row_id,
            "level": expected.level,
            "sort_order": expected.sort_order,
            "is_leaf": expected.row_id not in child_ids,
            "project_name": expected.project_name,
            "cost_code": expected.cost_code,
            "recognized_project_id": expected.recognized_project_id,
            "recognized_project_state": expected.recognized_project_state,
            "recognized_project_name": expected.recognized_project_name,
            "recognized_cost_code": expected.recognized_cost_code,
            "recognized_cost_code_state": expected.recognized_cost_code_state,
            "recognized_cost_code_desc": expected.recognized_cost_code_desc,
            "split_amount": expected.split_amount,
            "split_basis": expected.split_basis,
            "warning_flags": json.dumps(
                list(expected.warning_flags),
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "is_user_modified": False,
            "source_batch_id": "batch-7",
            "output_revision": 0,
            "contract_allocation": "{}",
        }
    assert sum(row["split_amount"] for row in persisted if row["is_leaf"]) == 100.0
    assert result.output_revision == 5
    binding = [
        params for sql, params in cursor.calls
        if "update business_flow_projection_leaf_rows set output_revision=%s" in sql
    ]
    assert binding == [(5, "speed_lark", "speed_lark")]
    output = _inserted_rows(cursor, "business_flow_projection_outputs")
    assert output[0]["leaf_rows"] == len(oracle)


def test_blank_project_field_uses_exact_project_from_same_source_detail() -> None:
    source = {
        **_source_row(),
        "source_key": "ramp",
        "record_key": "ramp:request:20260714",
        "desc_project": "Golden Cloud 2.2.2",
        "desc_project_addr": "",
        "sw_project_addr": "",
        "desc_details": "Golden Material",
        "amount": "300",
        "flow_split_amount": "",
        "sw_split_amount": "",
        "sw_cost_code": "01-00-0010",
    }
    projects = [
        {
            "project_id": "golden-222-project",
            "project_number": "G-222",
            "project_name": "Golden Cloud 2.2.2",
            "raw_json": {},
        }
    ]
    cursor = _Cursor(
        sources=[source],
        projects=projects,
        cost_codes=_cost_code_rows(),
    )

    asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-exact-project-name",
                "job_type": "rebuild_split_rows",
                "source_key": "ramp",
                "source_batch_id": "batch-golden",
            },
        )
    )

    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert persisted
    assert {row["recognized_project_id"] for row in persisted} == {"golden-222-project"}
    assert {row["recognized_project_state"] for row in persisted} == {"confirmed"}
    assert {row["recognized_project_name"] for row in persisted} == {"Golden Cloud 2.2.2"}


def test_exact_project_fallback_does_not_override_a_multi_leaf_split() -> None:
    source = {
        **_source_row(),
        "source_key": "payment_lark",
        "record_key": "payment_lark:request:20260715",
        "desc_project": "Golden Cloud 2.2.2",
        "desc_project_addr": "Project One | Project Two",
        "sw_project_addr": "Project One | Project Two",
        "desc_details": "Project One | Project Two",
        "amount": "100",
        "flow_split_amount": "40|60",
        "sw_split_amount": "40|60",
        "sw_cost_code": "01-00-0010",
    }
    projects = [
        {
            "project_id": "golden-222-project",
            "project_number": "G-222",
            "project_name": "Golden Cloud 2.2.2",
            "raw_json": {},
        },
        {
            "project_id": "project-one",
            "project_number": "P-1",
            "project_name": "Project One",
            "raw_json": {},
        },
        {
            "project_id": "project-two",
            "project_number": "P-2",
            "project_name": "Project Two",
            "raw_json": {},
        },
    ]
    cursor = _Cursor(
        sources=[source],
        projects=projects,
        cost_codes=_cost_code_rows(),
    )

    asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-multi-project-exact-fallback",
                "job_type": "rebuild_split_rows",
                "source_key": "payment_lark",
                "source_batch_id": "batch-golden",
            },
        )
    )

    persisted = [
        row
        for row in _inserted_rows(cursor, "business_flow_projection_leaf_rows")
        if row["is_leaf"]
    ]
    assert len(persisted) == 2
    assert {row["recognized_project_id"] for row in persisted} == {"project-one", "project-two"}


def test_automatic_project_mapping_ignores_legacy_mapping_rows() -> None:
    source = {
        **_source_row(),
        "desc_project": "Project One",
        "desc_project_addr": "",
        "sw_project_addr": "Project One",
    }
    engine = SplitEngine(
        ProjectIndex([Project(project_id="project-one", name="Project One")]),
        _cost_code_index_from_rows(_cost_code_rows()),
    )

    mapping = leaf_projection._automatic_project_mapping(
        source,
        engine.auto_split(_record_from_source(source)),
        mappings={
            "Project One": {
                "project_id": "wrong-project",
                "project_name": "Wrong Project",
                "mapping_state": "confirmed",
            }
        },
        exact_projects={},
    )

    assert mapping is None


def test_manual_rows_replace_the_entire_automatic_record_tree() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    manual_rows = [
        {
            "row_id": "manual-parent",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": None,
            "level": 1,
            "sort_order": 0,
            "project_name": "Manual Project",
            "cost_code": "01-00-0020",
            "split_amount": 100,
            "recognized_project_id": "",
            "recognized_project_state": "",
            "recognized_project_name": "",
            "recognized_cost_code": "",
            "recognized_cost_code_state": "",
            "recognized_cost_code_desc": "",
            "is_user_modified": 1,
        },
        {
            "row_id": "manual-leaf",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": "manual-parent",
            "level": 3,
            "sort_order": 1,
            "project_name": "Project Two",
            "cost_code": "01-00-0020",
            "split_amount": 100,
            "recognized_project_id": "P2",
            "recognized_project_state": "confirmed",
            "recognized_project_name": "Project Two",
            "recognized_cost_code": "01-00-0020",
            "recognized_cost_code_state": "user",
            "recognized_cost_code_desc": "Framing Material",
            "is_user_modified": 1,
        },
    ]
    manual_rows.append({**manual_rows[-1], "row_id": "manual-deleted", "sort_order": 2, "is_deleted": 1})
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=manual_rows,
    )

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-manual-1",
                "job_type": "rebuild_split_rows",
                "source_key": "speed_lark",
                "source_batch_id": "batch-7",
            },
        )
    )

    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert result.leaf_rows == 2
    assert [row["row_id"] for row in persisted] == ["manual-parent", "manual-leaf"]
    assert all(row["is_user_modified"] is True for row in persisted)
    assert persisted[0]["is_leaf"] is False
    assert persisted[1]["is_leaf"] is True
    assert persisted[1]["parent_row_id"] == "manual-parent"
    assert persisted[1]["recognized_project_id"] == "P2"
    assert persisted[1]["recognized_cost_code_state"] == "user"
    assert all(not row["row_id"].startswith(f"{record_id}-") for row in persisted)
    manual_sql = [
        sql.lower().replace(" ", "")
        for sql, _params in cursor.calls
        if "from split_rows" in sql.lower()
    ]
    assert all("coalesce(is_user_modified,0)=1" not in sql for sql in manual_sql)
    assert "manual-deleted" not in {row["row_id"] for row in persisted}


@pytest.mark.parametrize("source_key", ("speed_lark", "payment_lark", "ramp"))
def test_amount_override_preserves_existing_manual_tree_and_split_amounts(
    monkeypatch: pytest.MonkeyPatch,
    source_key: str,
) -> None:
    source = _source_row()
    source["source_key"] = source_key
    source["record_key"] = f"{source_key}::amount-override-manual-tree"
    record_id = record_id_for_key(source["record_key"])
    manual_rows = [
        {
            "row_id": "manual-parent",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": None,
            "level": 1,
            "sort_order": 0,
            "project_name": "Manual Project",
            "cost_code": "",
            "split_amount": 100,
            "is_user_modified": 1,
        },
        {
            "row_id": "manual-leaf-a",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": "manual-parent",
            "level": 3,
            "sort_order": 1,
            "project_name": "Project One",
            "cost_code": "01-00-0010",
            "split_amount": 60,
            "recognized_project_id": "P1",
            "recognized_project_state": "user",
            "recognized_project_name": "Project One",
            "recognized_cost_code": "01-00-0010",
            "recognized_cost_code_state": "user",
            "recognized_cost_code_desc": "Framing Labor",
            "is_user_modified": 1,
        },
        {
            "row_id": "manual-leaf-b",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": "manual-parent",
            "level": 3,
            "sort_order": 2,
            "project_name": "Project Two",
            "cost_code": "01-00-0020",
            "split_amount": 40,
            "recognized_project_id": "P2",
            "recognized_project_state": "user",
            "recognized_project_name": "Project Two",
            "recognized_cost_code": "01-00-0020",
            "recognized_cost_code_state": "user",
            "recognized_cost_code_desc": "Framing Material",
            "is_user_modified": 1,
        },
    ]
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=manual_rows,
        overrides=[
            {"record_id": record_id, "column": "amount", "value": "700"},
        ],
    )
    projected_sources: list[tuple[str, bool]] = []
    project_batches = leaf_projection._automatic_projection_batches

    async def capture_projected_source_amounts(sources, **kwargs):
        projected_sources.extend(
            (
                str(candidate["amount"]),
                bool(candidate.get("_amount_override_applied")),
            )
            for _index, candidate in sources
        )
        return await project_batches(sources, **kwargs)

    monkeypatch.setattr(
        leaf_projection,
        "_automatic_projection_batches",
        capture_projected_source_amounts,
    )

    asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": f"job-{source_key}-amount-override-manual-tree",
                "job_type": "rebuild_split_rows",
                "source_key": source["source_key"],
                "source_batch_id": source["source_batch_id"],
            },
        )
    )

    assert projected_sources == [("700", True)]
    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert [
        (
            row["row_id"],
            row["parent_row_id"],
            row["level"],
            row["sort_order"],
            row["split_amount"],
        )
        for row in persisted
    ] == [
        ("manual-parent", None, 1, 0, 100.0),
        ("manual-leaf-a", "manual-parent", 3, 1, 60.0),
        ("manual-leaf-b", "manual-parent", 3, 2, 40.0),
    ]


def test_reused_manual_trees_route_recognition_overlay_through_parallel_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    manual_rows = [
        {
            "row_id": "manual-leaf",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": None,
            "level": 3,
            "sort_order": 0,
            "project_name": "Project Two",
            "cost_code": "01-00-0020",
            "split_amount": 100,
            "recognized_project_id": "P2",
            "recognized_project_state": "confirmed",
            "recognized_project_name": "Project Two",
            "recognized_cost_code": "01-00-0020",
            "recognized_cost_code_state": "user",
            "recognized_cost_code_desc": "Framing Material",
            "is_user_modified": 1,
        }
    ]
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=manual_rows,
    )
    calls: list[tuple[int, bool]] = []

    async def project(sources, *, manual_rows_by_index=None, **kwargs):
        calls.append((len(sources), manual_rows_by_index is not None))
        projected = _project_automatic_chunk(
            (
                sources,
                kwargs["project_rows"],
                kwargs["cost_code_rows"],
                kwargs["vendor_rows"],
                kwargs["contract_rows"],
                kwargs["project_identities"],
                kwargs["output_revision"],
                kwargs["sequential_engine"],
                kwargs["sequential_vendor_resolver"],
            )
        )
        return dict(projected), ()

    monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-manual-parallel-overlay",
                "job_type": "rebuild_split_rows",
                "source_key": "speed_lark",
                "source_batch_id": "batch-7",
            },
        )
    )

    assert calls == [(0, False), (1, True)]
    assert result.leaf_rows == 1
    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert persisted[0]["row_id"] == "manual-leaf"
    assert persisted[0]["recognized_project_id"] == "P2"
    assert persisted[0]["recognized_cost_code_state"] == "user"


def test_manual_projection_overlaps_the_existing_delete_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()
    automatic_source = {
        **source,
        "source_key": "ramp",
        "record_key": "ramp::2",
        "source_row": 3,
    }
    record_id = record_id_for_key(source["record_key"])
    manual_rows = [
        {
            "row_id": "manual-parent",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": None,
            "level": 1,
            "sort_order": 0,
            "project_name": "Manual Project",
            "cost_code": "01-00-0020",
            "split_amount": 100,
            "is_user_modified": 1,
        },
        {
            "row_id": "manual-leaf",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": "manual-parent",
            "level": 3,
            "sort_order": 1,
            "project_name": "Project Two",
            "cost_code": "01-00-0020",
            "split_amount": 100,
            "recognized_project_id": "P2",
            "recognized_project_state": "confirmed",
            "recognized_project_name": "Project Two",
            "recognized_cost_code": "01-00-0020",
            "recognized_cost_code_state": "user",
            "recognized_cost_code_desc": "Framing Material",
            "is_user_modified": 1,
        },
    ]

    async def invoke() -> tuple[_CopyCursor, list[tuple[bool, int]], list[int], int]:
        class BlockingDeleteCursor(_CopyCursor):
            def __init__(self) -> None:
                super().__init__(
                    sources=[source, automatic_source],
                    projects=_project_rows(),
                    cost_codes=_cost_code_rows(),
                    manual_rows=manual_rows,
                )
                self.delete_started = asyncio.Event()
                self.release_delete = asyncio.Event()

            async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                await super().execute(sql, params)
                if "delete from business_flow_projection_leaf_rows" in sql.lower():
                    self.delete_started.set()
                    await self.release_delete.wait()

        cursor = BlockingDeleteCursor()
        calls: list[tuple[bool, int]] = []
        durable_currents: list[int] = []
        active_checkpoints = 0
        max_active_checkpoints = 0

        async def checkpoint(_job, *, stage, current, total):
            nonlocal active_checkpoints, max_active_checkpoints
            active_checkpoints += 1
            max_active_checkpoints = max(max_active_checkpoints, active_checkpoints)
            assert 0 <= current <= total
            try:
                if stage == "flow_leaf_projection_delete_compute":
                    await asyncio.sleep(0.03)
                else:
                    await asyncio.sleep(0.01)
                durable_currents.append(current)
            finally:
                active_checkpoints -= 1

        async def project(sources, *, manual_rows_by_index=None, **kwargs):
            is_manual = manual_rows_by_index is not None
            offset = kwargs["progress_current_offset"]
            calls.append((is_manual, offset))
            if not is_manual:
                await cursor.delete_started.wait()
                assert not cursor.release_delete.is_set()
                kwargs["progress_state"].update(
                    stage="flow_leaf_projection_parallel", current=1, total=2
                )
                await checkpoint(
                    kwargs["job"],
                    stage="flow_leaf_projection_parallel",
                    current=1,
                    total=2,
                )
                assert not cursor.release_delete.is_set()
                await kwargs["copy_batch_sink"](
                    ProjectionCopyBatch(row_count=1, chunks=(b"automatic\n",))
                )
                cursor.release_delete.set()
                return {}, ()
            assert cursor.release_delete.is_set()
            kwargs["progress_state"].update(
                stage="flow_leaf_projection_parallel", current=2, total=2
            )
            await checkpoint(
                kwargs["job"],
                stage="flow_leaf_projection_parallel",
                current=2,
                total=2,
            )
            await kwargs["copy_batch_sink"](ProjectionCopyBatch(row_count=1, chunks=(b"manual\n",)))
            return {}, ()

        monkeypatch.setattr(leaf_projection, "checkpoint_job", checkpoint)
        monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
        monkeypatch.setattr(leaf_projection, "_projection_worker_count", lambda _count: 2)
        result = await leaf_projection.rebuild_flow_leaf_projection(
            cursor,
            source_key="",
            output_revision=5,
            job={"job_id": "job-overlap-manual-delete"},
        )
        assert max_active_checkpoints == 1
        return cursor, calls, durable_currents, result

    cursor, calls, durable_currents, result = asyncio.run(invoke())

    assert result == 2
    assert calls == [(False, 0), (True, 1)]
    merged_copy = b"".join(cursor.copy_writer.chunks)
    assert merged_copy == b"automatic\nmanual\n"
    assert merged_copy.splitlines() == [b"automatic", b"manual"]
    assert durable_currents == sorted(durable_currents)


@pytest.mark.parametrize("failure_source", ["delete", "compute"])
def test_projection_delete_overlap_cancels_and_awaits_the_other_task_on_failure(
    monkeypatch: pytest.MonkeyPatch,
    failure_source: str,
) -> None:
    source = _source_row()

    async def invoke() -> tuple[bool, bool]:
        class FailingCursor(_Cursor):
            def __init__(self) -> None:
                super().__init__(
                    sources=[source],
                    projects=_project_rows(),
                    cost_codes=_cost_code_rows(),
                )
                self.delete_started = asyncio.Event()
                self.delete_finished = False

            async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                await super().execute(sql, params)
                if "delete from business_flow_projection_leaf_rows" not in sql.lower():
                    return
                self.delete_started.set()
                try:
                    if failure_source == "delete":
                        raise RuntimeError("delete failed")
                    await asyncio.Future()
                finally:
                    self.delete_finished = True

        cursor = FailingCursor()
        compute_finished = False

        async def project(*_args, **_kwargs):
            nonlocal compute_finished
            await cursor.delete_started.wait()
            try:
                if failure_source == "compute":
                    raise RuntimeError("compute failed")
                await asyncio.Future()
            finally:
                compute_finished = True

        monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
        with pytest.raises(RuntimeError, match=f"{failure_source} failed"):
            await leaf_projection.rebuild_flow_leaf_projection(
                cursor,
                source_key="speed_lark",
                output_revision=5,
                job={"job_id": "job-overlap-failure"},
            )
        return cursor.delete_finished, compute_finished

    delete_finished, compute_finished = asyncio.run(invoke())

    assert delete_finished is True
    assert compute_finished is True


@pytest.mark.parametrize("cancel_source", ["delete", "compute"])
def test_projection_delete_overlap_self_cancellation_awaits_the_other_task(
    monkeypatch: pytest.MonkeyPatch,
    cancel_source: str,
) -> None:
    source = _source_row()

    async def invoke() -> tuple[bool, bool]:
        class CancellingCursor(_Cursor):
            def __init__(self) -> None:
                super().__init__(
                    sources=[source],
                    projects=_project_rows(),
                    cost_codes=_cost_code_rows(),
                )
                self.delete_started = asyncio.Event()
                self.delete_finished = False

            async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                await super().execute(sql, params)
                if "delete from business_flow_projection_leaf_rows" not in sql.lower():
                    return
                self.delete_started.set()
                try:
                    if cancel_source == "delete":
                        raise asyncio.CancelledError
                    await asyncio.Future()
                finally:
                    self.delete_finished = True

        cursor = CancellingCursor()
        compute_finished = False

        async def project(*_args, **_kwargs):
            nonlocal compute_finished
            await cursor.delete_started.wait()
            try:
                if cancel_source == "compute":
                    raise asyncio.CancelledError
                await asyncio.Future()
            finally:
                compute_finished = True

        monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(
                leaf_projection.rebuild_flow_leaf_projection(
                    cursor,
                    source_key="speed_lark",
                    output_revision=5,
                    job={"job_id": "job-overlap-self-cancel"},
                ),
                timeout=0.5,
            )
        return cursor.delete_finished, compute_finished

    delete_finished, compute_finished = asyncio.run(invoke())

    assert delete_finished is True
    assert compute_finished is True


def test_projection_overlap_checkpoint_cancellation_awaits_delete_and_compute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()

    async def invoke() -> tuple[bool, bool]:
        class BlockingCursor(_Cursor):
            def __init__(self) -> None:
                super().__init__(
                    sources=[source],
                    projects=_project_rows(),
                    cost_codes=_cost_code_rows(),
                )
                self.delete_started = asyncio.Event()
                self.delete_finished = False

            async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                await super().execute(sql, params)
                if "delete from business_flow_projection_leaf_rows" not in sql.lower():
                    return
                self.delete_started.set()
                try:
                    await asyncio.Future()
                finally:
                    self.delete_finished = True

        cursor = BlockingCursor()
        compute_finished = False
        checkpoints = 0

        async def project(*_args, **_kwargs):
            nonlocal compute_finished
            await cursor.delete_started.wait()
            try:
                await checkpoint({}, stage="flow_leaf_projection", current=0, total=1)
                await checkpoint({}, stage="flow_leaf_projection", current=1, total=1)
            finally:
                compute_finished = True

        async def checkpoint(_job, *, stage, current, total):
            nonlocal checkpoints
            checkpoints += 1
            if checkpoints == 2:
                raise ComputeJobCancelled("cancel overlap")

        monkeypatch.setattr(leaf_projection, "checkpoint_job", checkpoint)
        monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
        with pytest.raises(ComputeJobCancelled, match="cancel overlap"):
            await leaf_projection.rebuild_flow_leaf_projection(
                cursor,
                source_key="speed_lark",
                output_revision=5,
                job={"job_id": "job-overlap-cancel"},
            )
        return cursor.delete_finished, compute_finished

    delete_finished, compute_finished = asyncio.run(invoke())

    assert delete_finished is True
    assert compute_finished is True


def test_projection_cleanup_failure_overrides_pipeline_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()

    async def invoke() -> None:
        class CancellingDeleteCursor(_Cursor):
            def __init__(self) -> None:
                super().__init__(
                    sources=[source],
                    projects=_project_rows(),
                    cost_codes=_cost_code_rows(),
                )
                self.delete_started = asyncio.Event()

            async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                await super().execute(sql, params)
                if "delete from business_flow_projection_leaf_rows" in sql.lower():
                    self.delete_started.set()
                    raise ComputeJobCancelled("cancel projection pipeline")

        cursor = CancellingDeleteCursor()

        async def project(*_args, **_kwargs):
            await cursor.delete_started.wait()
            try:
                await asyncio.Future()
            except asyncio.CancelledError as exc:
                raise RuntimeError("projection cleanup failed") from exc

        monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
        with pytest.raises(RuntimeError, match="projection cleanup failed"):
            await leaf_projection.rebuild_flow_leaf_projection(
                cursor,
                source_key="speed_lark",
                output_revision=5,
                job={"job_id": "job-projection-cleanup-failure"},
            )

    asyncio.run(invoke())


def test_persist_cleanup_failure_overrides_checkpoint_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()

    async def invoke() -> None:
        cursor = _Cursor(
            sources=[source],
            projects=_project_rows(),
            cost_codes=_cost_code_rows(),
        )
        persist_started = asyncio.Event()

        async def project(*_args, **_kwargs):
            return {}, ()

        async def persist(*_args, **_kwargs):
            persist_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError as exc:
                raise RuntimeError("persist cleanup failed") from exc

        async def checkpoint(_job, *, stage, current, total):
            if stage == "flow_leaf_projection_persist":
                await persist_started.wait()
                raise ComputeJobCancelled("cancel persist")

        monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
        monkeypatch.setattr(leaf_projection, "_persist_leaf_rows", persist)
        monkeypatch.setattr(leaf_projection, "checkpoint_job", checkpoint)
        with pytest.raises(RuntimeError, match="persist cleanup failed"):
            await leaf_projection.rebuild_flow_leaf_projection(
                cursor,
                source_key="speed_lark",
                output_revision=5,
                job={"job_id": "job-persist-cleanup-failure"},
            )

    asyncio.run(invoke())


@pytest.mark.parametrize(
    ("source_key", "reuse_persisted"),
    [("speed_lark", True), ("payment_lark", True), ("ramp", False)],
)
def test_only_mature_speed_payment_trees_are_reused_before_recognition_overlay(
    source_key: str,
    reuse_persisted: bool,
) -> None:
    source = _source_row()
    source["source_key"] = source_key
    source["amount"] = "90.51"
    source["flow_split_amount"] = ""
    source["sw_cost_code"] = "01-00-0010"
    record_id = record_id_for_key(source["record_key"])
    persisted = [
        {
            "row_id": "persisted-parent",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": None,
            "level": 1,
            "sort_order": 0,
            "project_name": "Project One",
            "cost_code": "01-00-0010",
            "split_amount": "90.50",
            "recognized_project_id": "",
            "recognized_project_state": "",
            "recognized_project_name": "",
            "recognized_cost_code": "",
            "recognized_cost_code_state": "",
            "recognized_cost_code_desc": "",
            "split_basis": "按金额",
            "warning_flags": "[]",
            "is_user_modified": 0,
        },
        {
            "row_id": "persisted-leaf",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": "persisted-parent",
            "level": 3,
            "sort_order": 1,
            "project_name": "Project One",
            "cost_code": "01-00-0010",
            "split_amount": "90.50",
            "recognized_project_id": "",
            "recognized_project_state": "",
            "recognized_project_name": "",
            "recognized_cost_code": "",
            "recognized_cost_code_state": "",
            "recognized_cost_code_desc": "",
            "split_basis": "按金额",
            "warning_flags": "[]",
            "is_user_modified": 0,
        },
    ]
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=persisted,
    )

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-persisted-p1-tree",
                "job_type": "rebuild_split_rows",
                "source_key": source["source_key"],
                "source_batch_id": "batch-7",
            },
        )
    )

    rows = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    if reuse_persisted:
        assert result.leaf_rows == 2
        assert [row["row_id"] for row in rows] == [
            "persisted-parent",
            "persisted-leaf",
        ]
        assert [row["split_amount"] for row in rows] == [90.50, 90.50]
        assert (
            round(
                sum(row["split_amount"] for row in rows if row["is_leaf"]),
                2,
            )
            == 90.50
        )
    else:
        oracle = _oracle_rows(source)
        assert result.leaf_rows == len(oracle)
        assert [row["row_id"] for row in rows] == [row.row_id for row in oracle]
        assert [row["split_amount"] for row in rows] == [row.split_amount for row in oracle]
        assert (
            round(
                sum(row["split_amount"] for row in rows if row["is_leaf"]),
                2,
            )
            == 90.51
        )
    assert all(row["is_user_modified"] is False for row in rows)


def test_cost_code_scan_does_not_exclude_a_persisted_automatic_tree(
    monkeypatch,
) -> None:
    source = _source_row()
    automatic = _automatic_projection_rows(
        source,
        _oracle_rows(source),
        output_revision=0,
        project_identities={},
    )
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=[
            {
                "record_key": source["record_key"],
                "record_id": record_id_for_key(source["record_key"]),
                "is_user_modified": 0,
            }
        ],
    )
    staged_sources: list[tuple[int, dict[str, Any]]] = []
    staged_rows = []

    async def project(sources, **_kwargs):
        staged_sources.extend(sources)
        return {0: automatic}, ()

    async def persist(_cur, rows, **_kwargs):
        staged_rows.extend(rows)
        return len(rows)

    async def checkpoint(*_args, **_kwargs):
        return None

    monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
    monkeypatch.setattr(leaf_projection, "_persist_leaf_rows", persist)
    monkeypatch.setattr(leaf_projection, "checkpoint_job", checkpoint)

    scanned = asyncio.run(
        stage_cost_code_projection_candidates(
            cursor,
            job={"job_id": "cost-code-scan"},
        )
    )

    assert scanned == 1
    assert staged_sources == [(0, {**source, "_original_source": source})]
    assert staged_rows == automatic
    manual_lookups = [
        (sql, params) for sql, params in cursor.calls if "from split_rows selected" in sql.lower()
    ]
    assert len(manual_lookups) == 1
    manual_lookup_sql, params = manual_lookups[0]
    assert "record_key=any(%s) or record_id=any(%s)" in manual_lookup_sql.lower()
    assert params == ("local", [source["record_key"]], [record_id_for_key(source["record_key"])])


def test_cost_code_scan_propagates_job_and_existing_source_progress_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
    )
    captured: dict[str, Any] = {}
    job = {"job_id": "cost-code-scan", "lease_token": "lease-1"}

    async def project(_sources, **kwargs):
        captured.update(kwargs)
        return {}, ()

    async def persist(_cur, _rows, **_kwargs):
        return 0

    async def checkpoint(*_args, **_kwargs):
        return None

    monkeypatch.setattr(leaf_projection, "_automatic_projection_batches", project)
    monkeypatch.setattr(leaf_projection, "_persist_leaf_rows", persist)
    monkeypatch.setattr(leaf_projection, "checkpoint_job", checkpoint)

    scanned = asyncio.run(stage_cost_code_projection_candidates(cursor, job=job))

    assert scanned == 1
    assert captured["job"] is job
    assert captured["progress_current_offset"] == 0
    assert captured["progress_total"] == 1


def test_amount_only_modified_leaf_refreshes_automatic_recognition() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    automatic = _oracle_rows(source)
    parent_ids = {row.parent_row_id for row in automatic if row.parent_row_id}
    automatic_leaves = [row for row in automatic if row.row_id not in parent_ids]
    edited = automatic_leaves[0]
    manual_rows = [
        {
            "row_id": edited.row_id,
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": edited.parent_row_id,
            "level": edited.level,
            "sort_order": edited.sort_order,
            "project_name": "Project Two",
            "cost_code": "01-00-0020",
            "split_amount": 40,
            "split_basis": "人工拆分",
            "warning_flags": "[]",
            "recognized_project_id": "stale-project",
            "recognized_project_state": "confirmed",
            "recognized_project_name": "Stale Project",
            "recognized_cost_code": "99-99-9999",
            "recognized_cost_code_state": "confirmed",
            "recognized_cost_code_desc": "Stale Cost Code",
            "is_user_modified": 1,
        },
    ]
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=manual_rows,
    )

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-partial-manual-tree",
                "job_type": "rebuild_split_rows",
                "source_key": "speed_lark",
                "source_batch_id": "batch-7",
            },
        )
    )

    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert result.leaf_rows == len(automatic)
    assert {row["row_id"] for row in persisted} == {row.row_id for row in automatic}
    edited_row = next(row for row in persisted if row["row_id"] == edited.row_id)
    assert edited_row["is_user_modified"] is True
    assert edited_row["split_basis"] == "人工拆分"
    assert edited_row["split_amount"] == 40
    assert edited_row["recognized_project_id"] == edited.recognized_project_id
    assert edited_row["recognized_project_name"] == edited.recognized_project_name
    assert edited_row["recognized_cost_code"] == edited.recognized_cost_code
    assert edited_row["recognized_cost_code_desc"] == edited.recognized_cost_code_desc
    assert sum(not row["is_user_modified"] for row in persisted) == len(automatic) - 1


@pytest.mark.parametrize("manual_id", ["record", "manual-uuid"])
def test_restructured_manual_tree_refreshes_automatic_sibling_recognition(manual_id) -> None:
    source = _source_row()
    automatic = _automatic_projection_rows(source, _oracle_rows(source), output_revision=7, project_identities={})
    assert len(automatic) >= 2
    stale_automatic = replace(
        automatic[0],
        recognized_project_id="stale-project",
        recognized_project_state="confirmed",
        recognized_project_name="Stale Project",
        recognized_cost_code="99-99-9999",
        recognized_cost_code_state="confirmed",
        recognized_cost_code_desc="Stale Cost Code",
    )
    edited = replace(
        automatic[1],
        recognized_project_id="manual-project",
        recognized_project_state="user",
        recognized_project_name="Manual Project",
        is_user_modified=True,
    )
    extra = replace(
        edited,
        row_id=f"{edited.row_id}-manual" if manual_id == "record" else manual_id,
        level=2,
        sort_order=max(row.sort_order for row in automatic) + 1,
    )
    manual_rows = [stale_automatic, edited, *automatic[2:], extra]

    assert _manual_tree_needs_automatic_overlay(stale_automatic.record_id, manual_rows)
    merged = _merge_manual_projection_rows(automatic, manual_rows)

    merged_by_id = {row.row_id: row for row in merged}
    assert set(merged_by_id) == {row.row_id for row in manual_rows}
    assert merged_by_id[stale_automatic.row_id].recognized_project_id == automatic[
        0
    ].recognized_project_id
    assert merged_by_id[stale_automatic.row_id].recognized_cost_code == automatic[
        0
    ].recognized_cost_code
    assert merged_by_id[edited.row_id].recognized_project_id == "manual-project"
    assert merged_by_id[extra.row_id] == extra


def test_deleted_parent_suppresses_new_automatic_descendants():
    source = _source_row()
    automatic = _automatic_projection_rows(source, _oracle_rows(source), output_revision=7, project_identities={})
    parent = next(row for row in automatic if row.parent_row_id is None)
    added = replace(automatic[-1], row_id="new-source-descendant", parent_row_id=automatic[-1].row_id)
    assert _merge_manual_projection_rows([*automatic, added], [], deleted_row_ids={parent.row_id}) == []


def test_deleted_parent_preserves_child_moved_to_manual_parent():
    source = _source_row()
    automatic = _automatic_projection_rows(source, _oracle_rows(source), output_revision=7, project_identities={})
    parent = next(row for row in automatic if row.parent_row_id is None)
    child = next(row for row in automatic if row.parent_row_id == parent.row_id)
    new_parent = replace(parent, row_id="manual-parent", is_user_modified=True)
    moved = replace(child, parent_row_id=new_parent.row_id, is_user_modified=True)
    merged = _merge_manual_projection_rows(automatic, [new_parent, moved], deleted_row_ids={parent.row_id})
    assert {row.row_id for row in merged} == {new_parent.row_id, moved.row_id}
    assert next(row for row in merged if row.row_id == moved.row_id) == moved


@pytest.mark.parametrize("source_key", ["payment_lark", "ramp"])
def test_level_zero_manual_leaf_survives_fresh_projection_baseline(
    source_key: str,
) -> None:
    source = {
        **_source_row(),
        "source_key": source_key,
        "flow_split_amount": "",
        "sw_project_addr": "Project One",
        "sw_cost_code": "01-00-0010",
        "desc_project": "Project One",
        "desc_details": "Project One",
    }
    automatic = _automatic_projection_rows(
        source,
        _oracle_rows(source),
        output_revision=7,
        project_identities={},
    )
    assert len(automatic) == 1
    assert automatic[0].level == 0
    manual = replace(
        automatic[0],
        recognized_project_state="user",
        recognized_cost_code_state="user",
        is_user_modified=True,
    )

    merged = _merge_manual_projection_rows(automatic, [manual])

    assert merged == [manual]


@pytest.mark.parametrize("changes", [
    {"split_amount": 3500},
    {"recognized_cost_code": "01-00-0020", "recognized_cost_code_desc": "Framing Material",
     "recognized_cost_code_state": "user"},
    {"recognized_project_id": "P2", "recognized_project_name": "Project Two", "recognized_project_state": "user"},
])
def test_scalar_manual_leaf_matches_tree_rules_without_changing_siblings(changes):
    from business_api.flow_leaf_projection import project_manual_leaf_update

    source = _source_row()
    rows = _automatic_projection_rows(source, _oracle_rows(source), output_revision=7, project_identities={})
    current = next(row for row in rows if row.is_leaf)
    manual = replace(current, is_user_modified=True, **changes)
    before = list(rows)
    direct = project_manual_leaf_update(current, manual, output_revision=8)
    full = _merge_manual_projection_rows(rows, [manual])
    assert direct == replace(next(row for row in full if row.row_id == current.row_id), output_revision=8)
    assert rows == before
    assert {row.row_id: row for row in full if row.row_id != current.row_id} == {
        row.row_id: row for row in before if row.row_id != current.row_id}
    for invalid in (replace(manual, row_id="other"), replace(manual, parent_row_id="other"),
                    replace(manual, source_key="other"), replace(manual, is_leaf=False),
                    replace(manual, cost_code="raw-change"), replace(manual, is_user_modified=False)):
        with pytest.raises(ValueError, match="identity and structure"):
            project_manual_leaf_update(current, invalid, output_revision=8)
    with pytest.raises(ValueError, match="newer output revision"):
        project_manual_leaf_update(current, manual, output_revision=7)


def test_manual_tree_keeps_blank_record_key_siblings_of_named_modified_row() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    changed = {
        "record_key": source["record_key"],
        "record_id": record_id,
    }
    rows = [
        {
            "row_id": "automatic-sibling",
            "record_id": record_id,
            "record_key": "",
            "is_user_modified": 0,
        },
        {
            "row_id": "edited-sibling",
            "record_id": record_id,
            "record_key": source["record_key"],
            "is_user_modified": 1,
        },
    ]
    cursor = _MixedRecordKeyCursor(changed, rows)

    by_key, by_record_id = asyncio.run(_manual_rows(cursor, sources=[source]))

    assert [row["row_id"] for row in by_key[source["record_key"]]] == [
        "automatic-sibling",
        "edited-sibling",
    ]
    assert [row["row_id"] for row in by_record_id[record_id]] == [
        "automatic-sibling",
        "edited-sibling",
    ]
    _sql, params = cursor.calls[1]
    assert params[2] == [record_id]
    manual_lookup_sql = cursor.calls[0][0].lower()
    assert "coalesce(is_user_modified,0)=1" not in manual_lookup_sql


def test_manual_tree_groups_row_specific_keys_under_the_canonical_source() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    changed = {"record_key": "manual-leaf-a", "record_id": record_id}
    rows = [
        {
            "row_id": "manual-leaf-a",
            "record_id": record_id,
            "record_key": "manual-leaf-a",
            "is_user_modified": 1,
        },
        {
            "row_id": "manual-leaf-b",
            "record_id": record_id,
            "record_key": "manual-leaf-b",
            "is_user_modified": 0,
        },
    ]
    cursor = _MixedRecordKeyCursor(changed, rows)

    by_key, by_record_id = asyncio.run(_manual_rows(cursor, sources=[source]))

    assert [row["row_id"] for row in by_key[source["record_key"]]] == [
        "manual-leaf-a",
        "manual-leaf-b",
    ]
    assert [row["row_id"] for row in by_record_id[record_id]] == [
        "manual-leaf-a",
        "manual-leaf-b",
    ]
    assert "manual-leaf-a" not in by_key
    assert "manual-leaf-b" not in by_key


def test_full_scope_manual_query_scopes_history_and_keeps_linked_siblings() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    rows = [
        {
            "row_id": "automatic-sibling",
            "record_id": record_id,
            "record_key": "",
            "is_user_modified": 0,
        },
        {
            "row_id": "edited-sibling",
            "record_id": record_id,
            "record_key": source["record_key"],
            "is_user_modified": 1,
        },
        {
            "row_id": "unrelated",
            "record_id": record_id_for_key("unrelated"),
            "record_key": "unrelated",
            "is_user_modified": 1,
        },
    ]
    cursor = _MixedRecordKeyCursor({}, rows)
    cursor._results = [rows]

    by_key, by_record_id = asyncio.run(_manual_rows(cursor, sources=[source], full_scope=True))

    assert [row["row_id"] for row in by_key[source["record_key"]]] == [
        "automatic-sibling",
        "edited-sibling",
    ]
    assert [row["row_id"] for row in by_record_id[record_id]] == [
        "automatic-sibling",
        "edited-sibling",
    ]
    assert record_id_for_key("unrelated") not in by_record_id
    assert len(cursor.calls) == 1
    sql, params = cursor.calls[0]
    assert "record_key=any(%s) or record_id=any(%s)" in sql.lower()
    assert params == ("local", [source["record_key"]], [record_id])


def test_flow_projection_bounds_leaf_insert_batches() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    manual_rows = [
        {
            "row_id": f"manual-{index}",
            "record_id": record_id,
            "record_key": source["record_key"],
            "parent_row_id": None,
            "level": 3,
            "sort_order": index,
            "project_name": "Project One",
            "cost_code": "01-00-0010",
            "split_amount": 1,
            "is_user_modified": 1,
        }
        for index in range(1_001)
    ]
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        manual_rows=manual_rows,
    )

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-bounded-batch",
                "job_type": "rebuild_split_rows",
                "source_key": "speed_lark",
                "source_batch_id": "batch-7",
            },
        )
    )

    assert result.leaf_rows == 1_001
    assert cursor.executemany_batch_sizes == [1_000, 1]


def test_real_cursor_uses_one_copy_for_the_complete_deterministic_leaf_set() -> None:
    source = _source_row()
    cursor = _CopyCursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
    )
    project_index, _exact = _project_authority_from_rows(_project_rows())
    engine = SplitEngine(project_index, _cost_code_index_from_rows(_cost_code_rows()))
    rows = _automatic_projection_rows(
        source,
        engine.auto_split(_record_from_source(source)),
        output_revision=7,
        project_identities={},
    )

    persisted = asyncio.run(_persist_leaf_rows(cursor, rows))

    assert persisted == len(rows)
    assert cursor.executemany_calls == 0
    copied = b"".join(cursor.copy_writer.chunks).decode("utf-8").splitlines()
    assert len(copied) == len(rows)
    assert "copy business_flow_projection_leaf_rows" in cursor.copy_sql.lower()
    assert [line.split("\t")[4] for line in copied] == [row.row_id for row in rows]


def test_automatic_projection_preserves_split_engine_rounding_without_postprocessing() -> None:
    source = _source_row()
    source["amount"] = "10.00"
    split_rows = [
        leaf_projection.SplitRow(
            row_id="leaf-1",
            record_id=1,
            parent_row_id=None,
            level=3,
            sort_order=1,
            split_amount=3.33,
        ),
        leaf_projection.SplitRow(
            row_id="leaf-2",
            record_id=1,
            parent_row_id=None,
            level=3,
            sort_order=2,
            split_amount=6.66,
        ),
    ]

    rows = _automatic_projection_rows(
        source,
        split_rows,
        output_revision=7,
        project_identities={},
    )

    assert [row.split_amount for row in rows] == [3.33, 6.66]
    assert sum(row.split_amount for row in rows if row.is_leaf) == 9.99


def test_cloud_project_and_cost_code_adapters_match_shared_legacy_authority() -> None:
    project_index, exact = _project_authority_from_rows(
        [
            {
                "project_id": "project-uid",
                "project_number": "S0014",
                "project_name": "2 Lowery Drive",
                "raw_json": {},
            }
        ]
    )
    project_match = project_index.resolve_one("2 Lowery Dr Atherton")
    assert project_match.matched is not None
    assert project_match.matched.project_id == "project-uid"
    assert exact["2 lowery drive"]["project_id"] == "project-uid"
    assert "s0014" not in exact

    index = _cost_code_index_from_rows(
        [
            {
                "code": "10-00-0010",
                "description": "Later",
                "desc_zh": "",
                "sort_index": 1,
            },
            {
                "code": "2-00-0010",
                "description": "Earlier",
                "desc_zh": "",
                "sort_index": 99,
            },
        ]
    )
    assert [entry.code for entry in index.ordered] == ["10-00-0010", "2-00-0010"]


def test_cloud_project_exact_name_adapter_rejects_cross_family_duplicates() -> None:
    project_rows = [
        {
            "project_id": "project-a",
            "project_number": "S0143-01",
            "project_name": "LOT 1",
            "raw_json": {},
        },
        {
            "project_id": "project-b",
            "project_number": "S0247-01",
            "project_name": "LOT 1",
            "raw_json": {},
        },
    ]

    project_index, exact = _project_authority_from_rows(project_rows)
    recognition_index, _identities = _project_recognition_authority_from_rows(project_rows)

    assert "lot 1" not in exact
    assert project_index.resolve_one("LOT 1").ambiguous
    assert recognition_index.resolve_one("LOT 1").ambiguous


def test_cloud_project_recognition_adapter_rejects_same_number_family_duplicate_name() -> None:
    project_rows = [
        {
            "project_id": "project-parent",
            "project_number": "S0143",
            "project_name": "Shared Site",
            "raw_json": {},
        },
        {
            "project_id": "project-child",
            "project_number": "S0143-01",
            "project_name": "Shared Site",
            "raw_json": {"parent_id": "project-parent"},
        },
    ]

    project_index, identities = _project_recognition_authority_from_rows(project_rows)
    match = project_index.resolve_one("Shared Site")

    assert match.matched is None
    assert match.ambiguous
    assert {
        identities[project.project_id]["project_id"] for project in match.ambiguous
    } == {"project-parent", "project-child"}


def test_cloud_project_recognition_uses_2_1_27_name_labels_and_returns_stable_ids() -> None:
    project_index, identities = _project_recognition_authority_from_rows(
        [
            {
                "project_id": "stable-project-uid",
                "project_number": "DISPLAY-ONLY",
                "project_name": "2 Lowery Drive",
                "raw_json": {},
            }
        ]
    )

    match = project_index.resolve_one("2 Lowery Dr Atherton")

    assert match.matched is not None
    assert match.matched.project_id.startswith("__name_authority_")
    assert identities[match.matched.project_id] == {
        "project_id": "stable-project-uid",
        "project_name": "2 Lowery Drive",
    }
    assert "display-only" not in project_index._fuzzy_choice_labels


def test_projection_uses_the_canonical_source_amount_not_a_persisted_root() -> None:
    source = {
        **_source_row(),
        "record_key": "speed::canonical-source-amount",
        "amount": "100",
        "revision": 3,
    }
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        mature_roots=[
            {
                "record_key": source["record_key"],
                "record_id": record_id_for_key(source["record_key"]),
                "split_amount": "100.01",
                "revision": 3,
            }
        ],
    )

    asyncio.run(
        rebuild_flow_projection(
            cursor,
            {
                "job_id": "job-canonical-source-amount",
                "job_type": "rebuild_split_rows",
                "source_key": source["source_key"],
                "source_batch_id": source["source_batch_id"],
            },
        )
    )

    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert sum(row["split_amount"] for row in persisted if row["is_leaf"]) == pytest.approx(100)
    assert not [
        sql
        for sql, _params in cursor.calls
        if "select record_key,record_id,split_amount,revision" in sql.lower()
    ]


def test_real_projection_loop_realigns_automatic_cost_code_to_unique_signed_contract() -> None:
    source = {
        **_source_row(),
        "record_key": "speed::contract-alignment",
        "amount": "10",
        "flow_split_amount": "",
        "sw_split_amount": "",
        "sw_project_addr": "Project One",
        "desc_project": "Project One",
        "desc_details": "Framing labor",
        "sw_cost_code": "01-00-0010",
        "payee": "Vendor One",
    }
    project_rows = [_project_rows()[0]]
    _project_index, identities = _project_recognition_authority_from_rows(project_rows)
    projected = _project_automatic_chunk(
        (
            [(0, source)],
            project_rows,
            _cost_code_rows(),
            [{"vendor_id": "vendor-1", "vendor_number": "V1", "vendor_name": "Vendor One"}],
            [
                {
                    "contract_id": "contract-1",
                    "contract_name": "Framing Contract",
                    "vendor_name": "Vendor One",
                    "project_id": "P1",
                    "contract_amount": 10,
                    "signed_date": "2026-01-01",
                    "contracting_method": "Subcontract",
                    "award_status": "已中标",
                    "line_id": "line-1",
                    "line_project_id": "P1",
                    "scope_cost_code": "01-00-0020",
                    "split_amount": 10,
                }
            ],
            identities,
            9,
            None,
            None,
        )
    )

    leaf_rows = [row for _index, rows in projected for row in rows if row.is_leaf]
    assert {row.recognized_project_id for row in leaf_rows} == {"P1"}
    assert {row.recognized_cost_code for row in leaf_rows} == {"01-00-0020"}








def test_worker_source_payload_applies_only_permitted_business_overrides() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        overrides=[
            {"record_id": record_id, "column": "amount", "value": "700"},
            {"record_id": record_id, "column": "payee", "value": "Edited Vendor"},
            {
                "record_id": record_id,
                "column": "desc_project",
                "value": "Software-overridden project",
            },
            {
                "record_id": record_id,
                "column": "sw_project_addr",
                "value": "Legacy recognized project override",
            },
            {
                "record_id": record_id,
                "column": "sw_cost_code",
                "value": "99-99-9999 Legacy override",
            },
            {"record_id": record_id, "column": "include_in_dynamic", "value": "no"},
        ],
    )

    rows = asyncio.run(_source_rows(cursor, source_key=""))

    expected = dict(source)
    expected.update(
        {
            "amount": "700",
            "_include_in_dynamic_override": "no",
            "_amount_override_applied": True,
            "_original_source": source,
        }
    )
    assert rows == [expected]
    sql = next(sql for sql, _params in cursor.calls if "from source_transactions" in sql.lower())
    sql = sql.lower()
    assert "select *" not in sql
    for field in (
        "record_key",
        "flow_type",
        "request_no",
        "status",
        "desc_project",
        "has_attachment",
        "url",
        "attachment_count",
        "sw_project_addr",
        "desc_details",
        "desc_reason",
        "sw_cost_code",
        "payer",
        "amount",
        "flow_split_amount",
        "d_door_numbers",
        "fg_door_numbers",
        "split_row_type",
        "split_basis",
        "remark",
        "source_sheet",
        "source_record_id",
    ):
        assert field in sql
    assert "source.raw_json as raw_json" not in sql
    assert "as original_form" not in sql
    assert "jsonb_object_agg(input.key,input.value)" in sql
    assert "where input.value is not null)::text as raw_json" in sql
    assert set(re.findall(r"::jsonb->'([^']+)'", sql)) == {
        "_original_form", "__payment_capture_new_only", "__payment_capture_file", "流程描述cost code"}
    assert "case when source.source_key='payment_lark' and nullif(source.sw_cost_code,'') is null" in sql
    assert "jsonb_strip_nulls" not in sql
    assert "source_artifact_path" not in sql
    assert "imported_at" not in sql
    override_sql, override_params = next(call for call in cursor.calls if "from cell_state" in call[0].lower())
    assert "from cell_state" in override_sql.lower()
    assert "any(" not in override_sql.lower()
    assert override_params == ("local",)


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark"])
@pytest.mark.parametrize("raw_as_text", [False, True])
@pytest.mark.parametrize("raw_json,pending", [
    ({}, False),
    ({"_original_form": None}, True),
    ({"_original_form": {}}, True),
    ({"_original_form": []}, True),
    ({"_original_form": "invalid"}, True),
    ({"_original_form": False}, True),
])
def test_compact_source_input_keeps_absent_and_invalid_form_paths_distinct(source_key, raw_json, pending, raw_as_text):
    # Both decoded inputs and the SQL text envelope preserve JSON null as a
    # present key, while an absent packet produces an empty object.
    raw_json = json.dumps(raw_json) if raw_as_text else raw_json
    source = {**_source_row(), "source_key": source_key,
              "source_record_id": "stable", "raw_json": raw_json}
    cursor = _Cursor(sources=[source], projects=_project_rows(), cost_codes=_cost_code_rows())
    result = asyncio.run(rebuild_flow_projection(cursor, {
        "job_id": "source-input", "job_type": "rebuild_split_rows", "source_key": source_key}))
    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    leaves = [row for row in persisted if row["is_leaf"]]
    assert result.leaf_rows == len(persisted) == (1 if pending else 3)
    assert sum(row["split_amount"] for row in leaves) == 100
    if pending:
        assert leaves[0]["split_basis"] == "source_flow_pending"
        assert not leaves[0]["recognized_project_id"] and not leaves[0]["recognized_cost_code"]
        assert "original_form_evidence_missing" in json.loads(leaves[0]["warning_flags"])
    else:
        assert {row["recognized_project_id"] for row in leaves} == {"P1", "P2"}
        assert {row["recognized_cost_code"] for row in leaves} == {"01-00-0010", "01-00-0020"}
        assert sorted(row["split_amount"] for row in leaves) == [40, 60]
    sql = next(sql for sql, _params in cursor.calls if "from source_transactions" in sql.lower())
    assert "as original_form" not in sql
    assert "where input.value is not null)::text as raw_json" in sql
    assert "jsonb_strip_nulls" not in sql
    assert source["raw_json"] == raw_json


@pytest.mark.parametrize("marker", [True, False, None])
@pytest.mark.parametrize("raw_as_text", [False, True])
def test_compact_payment_capture_marker_without_form_stays_pending(marker, raw_as_text):
    source = {**_source_row(), "source_key": "payment_lark", "source_record_id": "stable",
              "raw_json": {"__payment_capture_new_only": marker, "__payment_capture_file": {}}}
    if raw_as_text:
        source["raw_json"] = json.dumps(source["raw_json"])
    cursor = _Cursor(sources=[source], projects=_project_rows(), cost_codes=_cost_code_rows())
    asyncio.run(rebuild_flow_projection(cursor, {
        "job_id": "pending-capture", "job_type": "rebuild_split_rows", "source_key": "payment_lark"}))
    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert len(persisted) == 1 and persisted[0]["split_amount"] == 100
    assert persisted[0]["split_basis"] == "source_flow_pending"
    assert "original_form_evidence_missing" in json.loads(persisted[0]["warning_flags"])


@pytest.mark.parametrize("capture_file", [False, True])
@pytest.mark.parametrize("raw_as_text", [False, True])
def test_compact_payment_form_preserves_valid_binding_and_capture_repreview_guard(capture_file, raw_as_text):
    from tests.test_source_flow_evidence import payment_source

    source = payment_source()
    source["raw_json"].pop("legacy_original")
    if capture_file:
        source["raw_json"].update(__payment_capture_new_only=True, __payment_capture_file={})
    if raw_as_text:
        source["raw_json"] = json.dumps(source["raw_json"])
    cursor = _Cursor(sources=[source], projects=[{
        "project_id": "P1", "project_name": "975 Berry Ave", "project_number": "P1"}],
        cost_codes=[{"code": "06-11-0030", "description": "Framing", "level": 3}],
        vendors=[{"vendor_id": "V1", "vendor_name": "Contract Supplier"}])
    asyncio.run(rebuild_flow_projection(cursor, {
        "job_id": "bound-capture", "job_type": "rebuild_split_rows", "source_key": "payment_lark"}))
    persisted = _inserted_rows(cursor, "business_flow_projection_leaf_rows")
    assert len(persisted) == 1 and persisted[0]["split_amount"] == 100
    if capture_file:
        assert persisted[0]["split_basis"] == "source_flow_pending"
        assert "payment_capture_source_changed_repreview" in json.loads(persisted[0]["warning_flags"])
        assert not persisted[0]["recognized_project_id"] and not persisted[0]["recognized_cost_code"]
    else:
        assert persisted[0]["recognized_project_id"] == "P1"
        assert persisted[0]["recognized_cost_code"] == "06-11-0030"
        assert persisted[0]["split_basis"] != "source_flow_pending"


@pytest.mark.parametrize("kind", ["speed", "payment"])
def test_compact_source_text_and_decoded_evidence_project_identical_rows(kind):
    from tests.test_original_form_input_status import speed_source
    from tests.test_source_flow_evidence import payment_source

    source = (speed_source if kind == "speed" else payment_source)()
    source["raw_json"].pop("legacy_original", None)
    if kind == "speed":
        packet = source["raw_json"]["_original_form"]
        packet["source_id"] = "speed_3"
        packet["record"]["fields"] = {"Request No.": "R1", "Confirm Total Amount": 100,
            "Currency": ["USD"], "Payment Details": "Payment Details1", "Payment Details-Amount": "100",
            "Project Name": "975 Berry Ave", "Vendor Name": "Contract Supplier",
            "Payment Details-Hard Cost Cost Code": "06-11-0030", "Payment Details-Reason for payment": "Framing"}
    outputs = []
    for raw_json in (source["raw_json"], json.dumps(source["raw_json"], ensure_ascii=False)):
        cursor = _Cursor(sources=[{**source, "raw_json": raw_json}], projects=[{
            "project_id": "P1", "project_name": "975 Berry Ave", "project_number": "P1"}],
            cost_codes=[{"code": "06-11-0030", "description": "Framing", "level": 3}],
            vendors=[{"vendor_id": "V1", "vendor_name": "Contract Supplier"}])
        asyncio.run(rebuild_flow_projection(cursor, {
            "job_id": "source-text", "job_type": "rebuild_split_rows", "source_key": source["source_key"]}))
        outputs.append(_inserted_rows(cursor, "business_flow_projection_leaf_rows"))
    assert outputs[0] and outputs[0] == outputs[1]
    leaves = [row for row in outputs[0] if row["is_leaf"]]
    assert sum(row["split_amount"] for row in leaves) == 100
    assert all(row["recognized_project_id"] == "P1" and row["recognized_cost_code"] == "06-11-0030"
               and row["split_basis"] != "source_flow_pending" for row in leaves)


@pytest.mark.parametrize("raw_as_text", [False, True])
def test_source_and_record_original_snapshots_isolate_evidence_and_overrides(raw_as_text):
    raw_json = {"_original_form": {"record": {"fields": {"observed": ["original", None]}}}}
    original_text = json.dumps(raw_json)
    source = {**_source_row(), "raw_json": original_text if raw_as_text else raw_json}
    original_amount = source["amount"]
    cursor = _Cursor(sources=[source], projects=[], cost_codes=[], overrides=[{
        "record_id": record_id_for_key(source["record_key"]), "column": "amount",
        "value": "0", "is_user_modified": 1}])
    projected = asyncio.run(_source_rows(cursor, source_key=source["source_key"]))[0]
    record = _record_from_source(projected)
    assert projected["amount"] == "0"
    assert record.derived["source_amount_manual_value"] == "0"
    assert projected["_original_source"]["amount"] == original_amount
    assert record.derived["original_source"]["amount"] == original_amount

    # Mutating either working copy must not rewrite its original evidence.
    changed = json.loads(projected["raw_json"]) if raw_as_text else projected["raw_json"]
    changed["_original_form"]["record"]["fields"]["observed"][0] = "working change"
    if raw_as_text:
        projected["raw_json"] = json.dumps(changed)
    expected = original_text if raw_as_text else json.loads(original_text)
    assert projected["_original_source"]["raw_json"] == expected
    assert record.derived["original_source"]["raw_json"] == expected
    record_original = record.derived["original_source"]
    changed = json.loads(record_original["raw_json"]) if raw_as_text else record_original["raw_json"]
    changed["_original_form"]["record"]["fields"]["observed"][0] = "record change"
    if raw_as_text:
        record_original["raw_json"] = json.dumps(changed)
    record_original["amount"] = "record amount change"
    assert projected["_original_source"]["raw_json"] == expected
    assert projected["_original_source"]["amount"] == original_amount


def test_scoped_source_overrides_keep_exact_record_id_filtering() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        overrides=[{"record_id": record_id, "column": "amount", "value": "700"}],
    )

    rows = asyncio.run(_source_rows(cursor, source_key="speed_lark"))

    assert rows[0]["amount"] == "700"
    override_sql, override_params = next(call for call in cursor.calls if "from cell_state" in call[0].lower())
    assert "record_id=any(%s)" in override_sql.lower()
    assert override_params == ("local", [record_id])


def test_source_overrides_ignore_non_business_projection_fields() -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    cursor = _Cursor(
        sources=[source],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
        overrides=[
            {"record_id": record_id, "column": "amount", "value": "15.25"},
            {"record_id": record_id, "column": "recognized_vendor_id", "value": "v-1"},
        ],
    )

    rows = asyncio.run(_apply_source_overrides(cursor, [dict(source)]))

    assert rows[0]["amount"] == "15.25"
    assert "recognized_vendor_id" not in rows[0]


def test_copy_text_encoding_preserves_null_boolean_and_control_characters() -> None:
    assert _copy_text_value(None) == r"\N"
    assert _copy_text_value(True) == "t"
    assert _copy_text_value(False) == "f"
    assert _copy_text_value(42) == "42"
    assert _copy_text_value("ordinary text") == "ordinary text"
    assert _copy_text_value("a\tb\nc\rd\\e") == r"a\tb\nc\rd\\e"


def test_parallel_worker_returns_compact_copy_bytes_without_row_object_ipc() -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in (2, 3, 4)]

    batch = _project_automatic_copy_chunk(
        (
            sources,
            _project_rows(),
            _cost_code_rows(),
            [],
            [],
            {},
            9,
            None,
            None,
        )
    )

    assert isinstance(batch, ProjectionCopyBatch)
    copied = b"".join(batch.chunks).decode("utf-8").splitlines()
    assert batch.row_count == len(copied)
    assert batch.row_count > 0
    assert {line.split("\t")[-1] for line in copied} == {"9"}


def test_initialized_lane_coalesces_across_progress_boundaries_without_reordering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(5)]
    cancel_event = _FakeEvent()
    progress = _FakeSharedValue()
    monkeypatch.setattr(leaf_projection, "PROJECTION_MAX_SHARD_ROWS", 2)
    monkeypatch.setattr(leaf_projection, "COPY_BUFFER_BYTES", 1024 * 1024 * 1024)
    leaf_projection._initialize_projection_worker(
        _project_rows(),
        _cost_code_rows(),
        [],
        [],
        {},
        cancel_event,
        progress,
    )
    expected = _project_automatic_copy_chunk(
        (
            sources,
            [],
            [],
            [],
            [],
            {},
            9,
            leaf_projection._WORKER_ENGINE,
            leaf_projection._WORKER_VENDOR_RESOLVER,
        )
    )

    actual = leaf_projection._project_initialized_automatic_copy_chunk((sources, 9))

    assert actual.row_count == expected.row_count
    assert actual.chunks == expected.chunks
    assert len(actual.chunks) == 1
    assert progress.value == len(sources)
    assert not cancel_event.is_set()


def test_initialized_lane_observes_cancellation_at_progress_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(3)]

    class CancelAfterFirstBoundary(_FakeEvent):
        def __init__(self) -> None:
            super().__init__()
            self.checks = 0

        def is_set(self) -> bool:
            self.checks += 1
            return self.checks > 1

    cancel_event = CancelAfterFirstBoundary()
    progress = _FakeSharedValue()
    monkeypatch.setattr(leaf_projection, "PROJECTION_MAX_SHARD_ROWS", 2)
    leaf_projection._initialize_projection_worker(
        _project_rows(),
        _cost_code_rows(),
        [],
        [],
        {},
        cancel_event,
        progress,
    )

    with pytest.raises(RuntimeError, match="projection worker cancelled"):
        leaf_projection._project_initialized_automatic_copy_chunk((sources, 9))

    assert progress.value == 2


def test_parallel_manual_worker_merges_persisted_rows_before_compact_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()
    automatic = _oracle_rows(source)
    persisted = automatic[0]
    manual_row = {
        "row_id": persisted.row_id,
        "record_id": record_id_for_key(source["record_key"]),
        "record_key": source["record_key"],
        "parent_row_id": persisted.parent_row_id,
        "level": persisted.level,
        "sort_order": persisted.sort_order,
        "project_name": "Manual Project",
        "cost_code": persisted.cost_code,
        "split_amount": persisted.split_amount,
        "recognized_project_id": "manual-project",
        "recognized_project_state": "user",
        "recognized_project_name": "Manual Project",
        "recognized_cost_code": persisted.cost_code,
        "recognized_cost_code_state": "user",
        "recognized_cost_code_desc": "Manual Cost Code",
        "split_basis": persisted.split_basis,
        "warning_flags": persisted.warning_flags,
        "is_user_modified": 1,
    }

    monkeypatch.setattr(leaf_projection, "_WORKER_ENGINE", None)
    monkeypatch.setattr(leaf_projection, "_WORKER_VENDOR_RESOLVER", None)
    monkeypatch.setattr(leaf_projection, "_WORKER_PROJECT_IDENTITIES", {})
    leaf_projection._initialize_projection_worker(
        _project_rows(),
        _cost_code_rows(),
        [],
        [],
        {},
    )

    batch = leaf_projection._project_initialized_manual_copy_chunk(
        (
            [(0, source)],
            9,
            {0: leaf_projection._pack_manual_projection_rows([manual_row])},
        )
    )

    copied = b"".join(batch.chunks).decode("utf-8").splitlines()
    assert batch.row_count == len(copied)
    assert persisted.row_id in {line.split("\t")[4] for line in copied}
    assert {line.split("\t")[-1] for line in copied} == {"9"}
    manual_line = next(line for line in copied if line.split("\t")[4] == persisted.row_id)
    assert manual_line.split("\t")[11] == "manual-project"
    assert manual_line.split("\t")[15] == "user"


def test_parallel_manual_worker_skips_automatic_rows_that_cannot_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source_row()
    record_id = record_id_for_key(source["record_key"])
    manual_row = {
        "row_id": "legacy-record-id-L1",
        "record_id": record_id,
        "record_key": source["record_key"],
        "parent_row_id": None,
        "level": 0,
        "sort_order": 0,
        "project_name": "Persisted Project",
        "cost_code": "01-00-0020",
        "split_amount": 100,
        "recognized_project_id": "persisted-project",
        "recognized_project_state": "confirmed",
        "recognized_project_name": "Persisted Project",
        "recognized_cost_code": "01-00-0020",
        "recognized_cost_code_state": "user",
        "recognized_cost_code_desc": "Persisted Cost Code",
        "split_basis": "",
        "warning_flags": (),
        "is_user_modified": 1,
    }

    class RejectAutomaticEngine:
        contract_index = None  # Match the real engine's default legacy state.

        def auto_split(self, _record):
            pytest.fail("non-mergeable persisted tree ran automatic recognition")

    monkeypatch.setattr(leaf_projection, "_WORKER_ENGINE", RejectAutomaticEngine())
    monkeypatch.setattr(
        leaf_projection,
        "_WORKER_VENDOR_RESOLVER",
        leaf_projection.VendorResolver([]),
    )
    monkeypatch.setattr(leaf_projection, "_WORKER_PROJECT_IDENTITIES", {})

    batch = leaf_projection._project_initialized_manual_copy_chunk(
        (
            [(0, source)],
            9,
            {0: leaf_projection._pack_manual_projection_rows([manual_row])},
        )
    )

    copied = b"".join(batch.chunks).decode("utf-8").splitlines()
    assert batch.row_count == 1
    assert copied[0].split("\t")[4] == "legacy-record-id-L1"
    assert copied[0].split("\t")[11] == "persisted-project"


def test_preformatted_worker_batches_share_the_one_transactional_copy() -> None:
    cursor = _CopyCursor(
        sources=[_source_row()],
        projects=_project_rows(),
        cost_codes=_cost_code_rows(),
    )
    batches = (
        ProjectionCopyBatch(row_count=1, chunks=(b"one\n",)),
        ProjectionCopyBatch(row_count=2, chunks=(b"two\n", b"three\n")),
    )

    persisted = asyncio.run(_persist_leaf_rows(cursor, [], copy_batches=batches))

    assert persisted == 3
    assert cursor.copy_writer.chunks == [b"one\ntwo\nthree\n"]
    assert b"".join(cursor.copy_writer.chunks) == b"one\ntwo\nthree\n"
    assert cursor.executemany_calls == 0


def test_parallel_chunk_rebuild_preserves_source_and_leaf_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(9)]
    project_rows = _project_rows()
    cost_code_rows = _cost_code_rows()
    worker_count = 3
    baseline = [
        _project_automatic_copy_chunk(
            (
                lane,
                project_rows,
                cost_code_rows,
                [],
                [],
                {},
                9,
                None,
                None,
            )
        )
        for lane in leaf_projection._balanced_chunks(sources, worker_count)
    ]
    baseline_bytes = b"".join(chunk for batch in baseline for chunk in batch.chunks)
    submitted: list[tuple[Any, tuple[int, ...], Future[Any], Any]] = []
    submitted_workers: list[Any] = []
    discarded: list[Any] = []
    cancel_event = _FakeEvent()
    progress_values = tuple(_FakeSharedValue() for _index in range(worker_count))

    class FakePool:
        def __init__(self, lane_index: int) -> None:
            self.lane_index = lane_index

        def submit(self, worker: Any, payload: Any) -> Future[Any]:
            indices = tuple(index for index, _source in payload[0])
            future: Future[Any] = Future()
            submitted_workers.append(worker)
            monkeypatch.setattr(leaf_projection, "_WORKER_CANCEL_EVENT", cancel_event)
            monkeypatch.setattr(
                leaf_projection,
                "_WORKER_PROGRESS_VALUE",
                progress_values[self.lane_index],
            )
            submitted.append((self, indices, future, worker(payload)))
            return future

    pools = (FakePool(0), FakePool(1), FakePool(2))

    async def invoke() -> tuple[dict[int, list[Any]], tuple[ProjectionCopyBatch, ...]]:
        return await leaf_projection._automatic_projection_batches(
            sources,
            project_rows=project_rows,
            cost_code_rows=cost_code_rows,
            vendor_rows=[],
            contract_rows=[],
            project_identities={},
            output_revision=9,
            sequential_engine=None,
            sequential_vendor_resolver=None,
        )

    async def complete_in_reverse():
        task = asyncio.create_task(invoke())
        for _attempt in range(100):
            if len(submitted) >= 3 or task.done():
                break
            await asyncio.sleep(0)
        if task.done():
            return await task
        assert len(submitted) >= 3
        for _pool, _indices, future, result in reversed(list(submitted)):
            future.set_result(result)
        while not task.done():
            for _pool, _indices, future, result in submitted:
                if not future.done():
                    future.set_result(result)
            await asyncio.sleep(0)
        return await task

    monkeypatch.setattr(leaf_projection, "_projection_worker_count", lambda _count: worker_count)
    monkeypatch.setattr(leaf_projection, "PROJECTION_MAX_SHARD_ROWS", 2)
    engine, vendor_resolver = leaf_projection._projection_engine_from_rows(
        project_rows=project_rows,
        cost_code_rows=cost_code_rows,
        vendor_rows=[],
        contract_rows=[],
    )
    monkeypatch.setattr(leaf_projection, "_WORKER_ENGINE", engine)
    monkeypatch.setattr(leaf_projection, "_WORKER_VENDOR_RESOLVER", vendor_resolver)
    monkeypatch.setattr(leaf_projection, "_WORKER_PROJECT_IDENTITIES", {})
    monkeypatch.setattr(
        leaf_projection,
        "_projection_engine_from_rows",
        lambda **_kwargs: pytest.fail("parallel path rebuilt sequential authority"),
    )
    monkeypatch.setattr(
        leaf_projection.asyncio,
        "to_thread",
        lambda *_args, **_kwargs: pytest.fail("parallel path used parent CPU thread"),
    )
    monkeypatch.setattr(
        leaf_projection,
        "_get_projection_pools",
        lambda _count, **_kwargs: pools,
    )
    monkeypatch.setattr(leaf_projection, "_PROJECTION_CANCEL_EVENT", cancel_event)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_PROGRESS_VALUES", progress_values)
    monkeypatch.setattr(
        leaf_projection,
        "_discard_projection_pools",
        lambda discarded_pools: discarded.append(discarded_pools),
    )

    projected, batches = asyncio.run(complete_in_reverse())

    assert projected == {}
    assert {(pools.index(pool), indices) for pool, indices, _future, _result in submitted} == {
        (0, (0, 3, 6)),
        (1, (1, 4, 7)),
        (2, (2, 5, 8)),
    }
    assert submitted_workers
    assert all(
        worker is leaf_projection._project_initialized_automatic_copy_chunk
        for worker in submitted_workers
    )
    assert b"".join(chunk for batch in batches for chunk in batch.chunks) == baseline_bytes
    assert sum(batch.row_count for batch in batches) == sum(batch.row_count for batch in baseline)
    assert sum(batch.row_count for batch in baseline) > len(sources)
    assert discarded == []

    submitted.clear()
    streamed: list[ProjectionCopyBatch] = []

    async def stream_in_shard_order():
        async def accept(batch: ProjectionCopyBatch) -> None:
            streamed.append(batch)

        task = asyncio.create_task(
            leaf_projection._automatic_projection_batches(
                sources,
                project_rows=project_rows,
                cost_code_rows=cost_code_rows,
                vendor_rows=[],
                contract_rows=[],
                project_identities={},
                output_revision=9,
                sequential_engine=None,
                sequential_vendor_resolver=None,
                copy_batch_sink=accept,
            )
        )
        completed_count = 0
        while not task.done():
            for _pool, _indices, future, result in reversed(submitted[completed_count:]):
                future.set_result(result)
            completed_count = len(submitted)
            await asyncio.sleep(0)
        return await task

    streamed_result, returned_batches = asyncio.run(stream_in_shard_order())
    expected_shards = leaf_projection._projection_shards(sources, worker_count)
    expected_stream = [
        leaf_projection._project_initialized_automatic_copy_chunk((shard, 9))
        for _key, shard in expected_shards
    ]

    assert streamed_result == {}
    assert returned_batches == ()
    assert [(pools.index(pool), indices) for pool, indices, _future, _result in submitted] == [
        (key[0], tuple(index for index, _source in shard)) for key, shard in expected_shards
    ]
    assert b"".join(chunk for batch in streamed for chunk in batch.chunks) == b"".join(
        chunk for batch in expected_stream for chunk in batch.chunks
    )
    assert sum(batch.row_count for batch in streamed) == sum(
        batch.row_count for batch in expected_stream
    )

    submitted.clear()

    async def fail_one_shard() -> list[Future[Any]]:
        task = asyncio.create_task(invoke())
        while len(submitted) < 2:
            await asyncio.sleep(0)
        futures = [future for _pool, _indices, future, _result in submitted]
        futures[0].set_exception(RuntimeError("projection shard failed"))
        for index, future in enumerate(futures[1:], start=1):
            future.set_result(submitted[index][3])
        resolved_count = len(submitted)
        while not task.done():
            for _pool, _indices, future, result in submitted[resolved_count:]:
                future.set_result(result)
            resolved_count = len(submitted)
            await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="projection shard failed"):
            await task
        return [future for _pool, _indices, future, _result in submitted]

    failed_futures = asyncio.run(fail_one_shard())

    assert all(future.done() for future in failed_futures[1:])
    assert discarded == [pools]


def test_parallel_projection_checkpoints_true_parent_shards_while_child_pools_are_cold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(12)]
    project_rows = _project_rows()
    cost_code_rows = _cost_code_rows()
    submitted: list[tuple[int, Future[Any], Any, tuple[int, ...], Any]] = []
    discarded: list[Any] = []
    checkpoints: list[tuple[str, int, int]] = []
    requested_pool_counts: list[int] = []
    cancel_event = _FakeEvent()
    progress_values = tuple(_FakeSharedValue() for _index in range(3))

    class FakePool:
        def __init__(self, lane_index: int) -> None:
            self.lane_index = lane_index

        def submit(self, _worker: Any, payload: Any) -> Future[Any]:
            future: Future[Any] = Future()
            indices = tuple(index for index, _source in payload[0])
            if not indices:
                future.set_result(ProjectionCopyBatch(row_count=0, chunks=()))
                return future
            submitted.append(
                (
                    self.lane_index,
                    future,
                    ProjectionCopyBatch(row_count=len(indices), chunks=()),
                    indices,
                    _worker,
                )
            )
            return future

    class Control:
        async def checkpoint(self, _job, *, stage, current, total):
            checkpoints.append((stage, current, total))
            return False

    monkeypatch.setattr(leaf_projection, "_projection_worker_count", lambda _count: 3)
    monkeypatch.setattr(leaf_projection, "PROJECTION_MAX_SHARD_ROWS", 2)
    monkeypatch.setattr(
        leaf_projection,
        "_projection_engine_from_rows",
        lambda **_kwargs: pytest.fail("parallel path rebuilt sequential authority"),
    )
    monkeypatch.setattr(
        leaf_projection.asyncio,
        "to_thread",
        lambda *_args, **_kwargs: pytest.fail("parallel path used parent CPU thread"),
    )
    pools = (FakePool(0), FakePool(1), FakePool(2))

    def get_pools(count: int, **_kwargs: Any) -> tuple[FakePool, ...]:
        requested_pool_counts.append(count)
        return pools

    monkeypatch.setattr(
        leaf_projection,
        "_get_projection_pools",
        get_pools,
    )
    monkeypatch.setattr(leaf_projection, "_PROJECTION_CANCEL_EVENT", cancel_event)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_PROGRESS_VALUES", progress_values)
    monkeypatch.setattr(
        leaf_projection,
        "_discard_projection_pools",
        lambda discarded_pools: discarded.append(discarded_pools),
    )

    async def invoke():
        token = bind_job_runtime_control(Control())
        task = asyncio.create_task(
            leaf_projection._automatic_projection_batches(
                sources,
                project_rows=project_rows,
                cost_code_rows=cost_code_rows,
                vendor_rows=[],
                contract_rows=[],
                project_identities={},
                output_revision=9,
                sequential_engine=None,
                sequential_vendor_resolver=None,
                job={"job_id": "job-1"},
            )
        )
        try:
            for _attempt in range(100):
                if len(submitted) >= 3 or task.done():
                    break
                await asyncio.sleep(0)
            if task.done():
                await task
            assert len(submitted) >= 3
            assert [lane for lane, _future, _result, _indices, _worker in submitted] == [
                0,
                1,
                2,
            ]
            progress_values[0].value = 2
            while not any(current >= 2 for _stage, current, _total in checkpoints):
                await asyncio.sleep(0)
            progress_values[1].value = 2
            while checkpoints[-1][0] != "flow_leaf_projection_parallel":
                await asyncio.sleep(0)
            started = asyncio.get_running_loop().time()
            task.cancel()
            for _lane, future, result, _indices, _worker in submitted:
                if not future.done():
                    future.set_result(result)
            with pytest.raises(asyncio.CancelledError):
                await task
            assert asyncio.get_running_loop().time() - started < 0.25
        finally:
            reset_job_runtime_control(token)

    asyncio.run(invoke())

    assert requested_pool_counts == [3]
    assert checkpoints
    assert checkpoints[0] == ("flow_leaf_projection", 0, 12)
    assert checkpoints[1] == ("flow_leaf_projection", 2, 12)
    parallel_index = next(
        index
        for index, (stage, _current, _total) in enumerate(checkpoints)
        if stage == "flow_leaf_projection_parallel"
    )
    assert parallel_index >= 2
    assert all(
        stage == "flow_leaf_projection_parallel"
        for stage, _current, _total in checkpoints[parallel_index:]
    )
    assert all(
        later_current > earlier_current
        for (
            _earlier_stage,
            earlier_current,
            _earlier_total,
        ), (
            _later_stage,
            later_current,
            _later_total,
        ) in pairwise(checkpoints)
    )
    assert {lane for lane, _future, _result, _indices, _worker in submitted} == {
        0,
        1,
        2,
    }
    assert all(
        worker is leaf_projection._project_initialized_automatic_copy_chunk
        for _lane, _future, _result, _indices, worker in submitted
    )
    assert all(future.done() for _lane, future, _result, _indices, _worker in submitted)
    assert cancel_event.is_set()
    assert discarded == []


def test_parallel_projection_drain_timeout_preserves_primary_cancellation_after_termination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(12)]
    submitted: list[tuple[int, Future[Any], Any]] = []
    terminated: list[Any] = []
    cancel_event = _FakeEvent()
    progress_values = tuple(_FakeSharedValue() for _index in range(3))

    class FakePool:
        def __init__(self, lane_index: int) -> None:
            self.lane_index = lane_index

        def submit(self, _worker: Any, _payload: Any) -> Future[Any]:
            future: Future[Any] = Future()
            if not _payload[0]:
                future.set_result(ProjectionCopyBatch(row_count=0, chunks=()))
                return future
            assert future.set_running_or_notify_cancel()
            submitted.append((self.lane_index, future, _worker))
            return future

    pools = (FakePool(0), FakePool(1), FakePool(2))
    monkeypatch.setattr(leaf_projection, "_projection_worker_count", lambda _count: 3)
    monkeypatch.setattr(leaf_projection, "PROJECTION_MAX_SHARD_ROWS", 2)
    monkeypatch.setattr(
        leaf_projection,
        "_get_projection_pools",
        lambda _count, **_kwargs: pools,
    )
    monkeypatch.setattr(leaf_projection, "_PROJECTION_CANCEL_EVENT", cancel_event)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_PROGRESS_VALUES", progress_values)
    monkeypatch.setattr(
        leaf_projection,
        "_terminate_projection_pools",
        lambda terminated_pools: terminated.append(terminated_pools),
    )

    async def invoke() -> None:
        task = asyncio.create_task(
            leaf_projection._automatic_projection_batches(
                sources,
                project_rows=_project_rows(),
                cost_code_rows=_cost_code_rows(),
                vendor_rows=[],
                contract_rows=[],
                project_identities={},
                output_revision=9,
                sequential_engine=None,
                sequential_vendor_resolver=None,
            )
        )
        for _attempt in range(100):
            if len(submitted) >= 3:
                break
            await asyncio.sleep(0)
        if len(submitted) < 3:
            task.cancel()
            for _lane, future, _worker in submitted:
                if not future.done():
                    future.set_result(ProjectionCopyBatch(row_count=0, chunks=()))
            with pytest.raises((asyncio.CancelledError, RuntimeError)):
                await task
        assert len(submitted) == 3
        await asyncio.sleep(0)
        started = asyncio.get_running_loop().time()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled() is True
        elapsed = asyncio.get_running_loop().time() - started
        assert 0.45 <= elapsed < 1.0
        for _lane, future, _worker in submitted:
            if not future.done():
                future.set_result(ProjectionCopyBatch(row_count=0, chunks=()))
        await asyncio.sleep(0)

    asyncio.run(invoke())

    assert [lane for lane, _future, _worker in submitted] == [0, 1, 2]
    assert all(
        worker is leaf_projection._project_initialized_automatic_copy_chunk
        for _lane, _future, worker in submitted
    )
    assert all(future.done() for _lane, future, _worker in submitted)
    assert terminated == [pools]
    assert terminated[0] is pools
    assert cancel_event.is_set()


def test_hard_termination_joins_real_spawn_worker() -> None:
    context = multiprocessing.get_context("spawn")
    pool = ProcessPoolExecutor(max_workers=1, mp_context=context)
    future = pool.submit(_sleeping_process_worker, 30.0)
    processes: list[Any] = []
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            processes = list(getattr(pool, "_processes", {}).values())
            if processes and all(process.is_alive() for process in processes):
                break
            time.sleep(0.01)
        assert processes
        assert all(process.is_alive() for process in processes)

        leaf_projection._terminate_projection_pools((pool,))

        assert all(not process.is_alive() for process in processes)
        deadline = time.monotonic() + 1.0
        while not future.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert future.done()
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(1.0)
        pool.shutdown(wait=False, cancel_futures=True)


def test_parallel_projection_serializes_and_resets_shared_controls_for_pool_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(6)]
    cancel_event = _FakeEvent()
    progress_values = (_FakeSharedValue(), _FakeSharedValue())
    submissions: list[tuple[int, Any, Future[Any], bool, tuple[int, ...]]] = []

    class FakePool:
        def __init__(self, lane_index: int) -> None:
            self.lane_index = lane_index

        def submit(self, worker: Any, _payload: Any) -> Future[Any]:
            future: Future[Any] = Future()
            submissions.append(
                (
                    self.lane_index,
                    worker,
                    future,
                    cancel_event.is_set(),
                    tuple(value.value for value in progress_values),
                )
            )
            return future

    pools = (FakePool(0), FakePool(1))
    monkeypatch.setattr(leaf_projection, "_projection_worker_count", lambda _count: 2)
    monkeypatch.setattr(
        leaf_projection,
        "_get_projection_pools",
        lambda _count, **_kwargs: pools,
    )
    monkeypatch.setattr(leaf_projection, "_PROJECTION_CANCEL_EVENT", cancel_event)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_PROGRESS_VALUES", progress_values)

    async def project(*, manual: bool = False):
        return await leaf_projection._automatic_projection_batches(
            sources,
            project_rows=_project_rows(),
            cost_code_rows=_cost_code_rows(),
            vendor_rows=[],
            contract_rows=[],
            project_identities={},
            output_revision=9,
            sequential_engine=None,
            sequential_vendor_resolver=None,
            manual_rows_by_index=({index: [] for index, _source in sources} if manual else None),
        )

    async def invoke() -> None:
        cancel_event.set()
        progress_values[0].value = 99
        progress_values[1].value = 99
        first = asyncio.create_task(project())
        while len(submissions) < 2:
            await asyncio.sleep(0)
        second = asyncio.create_task(project())
        await asyncio.sleep(0)
        assert len(submissions) == 2
        with pytest.raises(RuntimeError, match="cannot be shared across event loops"):
            await asyncio.to_thread(lambda: asyncio.run(project()))
        assert len(submissions) == 2
        assert all(not event_set and values == (0, 0) for *_head, event_set, values in submissions)
        progress_values[0].value = 3
        progress_values[1].value = 3
        for _lane, _worker, future, _event_set, _values in submissions[:2]:
            future.set_result(ProjectionCopyBatch(row_count=3, chunks=()))
        await first
        while len(submissions) < 4:
            await asyncio.sleep(0)
        assert all(
            not event_set and values == (0, 0) for *_head, event_set, values in submissions[2:4]
        )
        progress_values[0].value = 3
        progress_values[1].value = 3
        for _lane, _worker, future, _event_set, _values in submissions[2:4]:
            future.set_result(ProjectionCopyBatch(row_count=3, chunks=()))
        await second
        manual = asyncio.create_task(project(manual=True))
        while len(submissions) < 6:
            await asyncio.sleep(0)
        for _lane, _worker, future, _event_set, _values in submissions[4:6]:
            future.set_result(ProjectionCopyBatch(row_count=3, chunks=()))
        await manual

    asyncio.run(invoke())

    assert [lane for lane, *_rest in submissions] == [0, 1, 0, 1, 0, 1]
    assert all(
        worker is leaf_projection._project_initialized_automatic_copy_chunk
        for _lane, worker, _future, _event_set, _values in submissions[:4]
    )
    assert all(
        worker is leaf_projection._project_initialized_manual_copy_chunk
        for _lane, worker, _future, _event_set, _values in submissions[4:]
    )


@pytest.mark.parametrize(
    "source_count",
    [
        FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES,
        FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES * 2,
    ],
)
def test_projection_shards_mechanically_cap_production_and_double_rows(
    source_count: int,
) -> None:
    rows = [(index, {}) for index in range(source_count)]

    shards = leaf_projection._projection_shards(rows, worker_count=4)

    assert max(len(chunk) for _key, chunk in shards) <= leaf_projection.PROJECTION_MAX_SHARD_ROWS
    expected_task_count = sum(
        (len(lane) + leaf_projection.PROJECTION_MAX_SHARD_ROWS - 1)
        // leaf_projection.PROJECTION_MAX_SHARD_ROWS
        for lane in leaf_projection._balanced_chunks(rows, 4)
    )
    assert len(shards) == expected_task_count
    assert sorted(index for _key, chunk in shards for index, _row in chunk) == list(
        range(source_count)
    )


def test_inline_projection_lazily_builds_sequential_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_builder = leaf_projection._projection_engine_from_rows
    builds: list[dict[str, Any]] = []

    def build_authority(**kwargs: Any):
        builds.append(kwargs)
        return real_builder(**kwargs)

    monkeypatch.setattr(leaf_projection, "_projection_worker_count", lambda _count: 1)
    monkeypatch.setattr(
        leaf_projection,
        "_projection_engine_from_rows",
        build_authority,
    )

    async def invoke() -> tuple[dict[int, list[Any]], tuple[ProjectionCopyBatch, ...]]:
        return await leaf_projection._automatic_projection_batches(
            [(index, {**_source_row(), "record_key": f"speed::{index}"}) for index in range(65)],
            project_rows=_project_rows(),
            cost_code_rows=_cost_code_rows(),
            vendor_rows=[],
            contract_rows=[],
            project_identities={},
            output_revision=9,
            sequential_engine=None,
            sequential_vendor_resolver=None,
        )

    projected, batches = asyncio.run(invoke())

    assert len(builds) == 1
    assert len(projected) == 65
    assert batches == ()


def test_empty_projection_batch_skips_sequential_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        leaf_projection,
        "_projection_engine_from_rows",
        lambda **_kwargs: pytest.fail("empty projection rebuilt sequential authority"),
    )

    async def invoke() -> tuple[dict[int, list[Any]], tuple[ProjectionCopyBatch, ...]]:
        return await leaf_projection._automatic_projection_batches(
            [],
            project_rows=_project_rows(),
            cost_code_rows=_cost_code_rows(),
            vendor_rows=[],
            contract_rows=[],
            project_identities={},
            output_revision=9,
            sequential_engine=None,
            sequential_vendor_resolver=None,
        )

    assert asyncio.run(invoke()) == ({}, ())


def test_projection_workers_are_bounded_and_small_scopes_stay_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COSTFLOW_PROJECTION_WORKERS", "99")
    monkeypatch.setattr("business_api.flow_leaf_projection._effective_cpu_count", lambda: 12)

    assert _projection_worker_count(1) == 1
    assert _projection_worker_count(2_000) == 1


def test_projection_authority_key_is_stable_but_changes_with_authority_content() -> None:
    authority = {
        "project_rows": [{"project_id": "project-1", "name": "Alpha"}],
        "cost_code_rows": [{"code": "100", "description": "Labor"}],
        "vendor_rows": [{"vendor_id": "vendor-1", "name": "Acme"}],
        "contract_rows": [{"contract_id": "contract-1", "vendor_id": "vendor-1"}],
        "project_identities": {"project-1": {"name": "Alpha", "project_number": "P-001"}},
    }
    reordered = {
        "project_rows": [{"name": "Alpha", "project_id": "project-1"}],
        "cost_code_rows": [{"description": "Labor", "code": "100"}],
        "vendor_rows": [{"name": "Acme", "vendor_id": "vendor-1"}],
        "contract_rows": [{"vendor_id": "vendor-1", "contract_id": "contract-1"}],
        "project_identities": {"project-1": {"project_number": "P-001", "name": "Alpha"}},
    }
    changed = {
        **authority,
        "vendor_rows": [{"vendor_id": "vendor-1", "name": "Changed"}],
    }

    first_key = leaf_projection._projection_authority_key(**authority)
    assert leaf_projection._projection_authority_key(**reordered) == first_key
    assert leaf_projection._projection_authority_key(**changed) != first_key


def test_projection_lane_pools_are_reused_but_replaced_with_worker_or_authority_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []
    context = _FakeProcessContext()

    class FakePool:
        def __init__(
            self,
            *,
            max_workers: int,
            mp_context: Any,
            initializer: Any,
            initargs: tuple[Any, ...],
        ) -> None:
            self.max_workers = max_workers
            self.mp_context = mp_context
            self.initializer = initializer
            self.initargs = initargs
            self.shutdown_calls: list[tuple[bool, bool]] = []
            created.append(self)

        def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
            self.shutdown_calls.append((wait, cancel_futures))

    monkeypatch.setattr(leaf_projection, "_PROJECTION_POOLS", ())
    monkeypatch.setattr(leaf_projection, "_PROJECTION_POOL_AUTHORITY_KEY", "")
    monkeypatch.setattr(leaf_projection, "_PROJECTION_POOL_WORKERS", 0)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_CANCEL_EVENT", None)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_PROGRESS_VALUES", ())
    monkeypatch.setattr(leaf_projection, "ProcessPoolExecutor", FakePool)
    monkeypatch.setattr(
        leaf_projection.multiprocessing,
        "get_context",
        lambda method: context,
    )

    first = leaf_projection._get_projection_pools(
        4,
        authority_key="authority-a",
        initializer_payload=("authority-a",),
    )
    assert (
        leaf_projection._get_projection_pools(
            4,
            authority_key="authority-a",
            initializer_payload=("authority-a",),
        )
        is first
    )
    second = leaf_projection._get_projection_pools(
        4,
        authority_key="authority-b",
        initializer_payload=("authority-b",),
    )
    third = leaf_projection._get_projection_pools(
        2,
        authority_key="authority-b",
        initializer_payload=("authority-b",),
    )

    assert second is not first
    assert third is not second
    assert len(first) == 4
    assert len(second) == 4
    assert len(third) == 2
    assert len(created) == 10
    assert all(pool.max_workers == 1 for pool in created)
    assert all(pool.mp_context is context for pool in created)
    assert all(pool.initargs[-2] in context.events for pool in created)
    assert all(pool.initargs[-1] in context.values for pool in created)
    assert all(pool.shutdown_calls == [(False, True)] for pool in first)
    assert all(pool.shutdown_calls == [(False, True)] for pool in second)
    leaf_projection._discard_projection_pools(third)
    assert all(pool.shutdown_calls == [(False, True)] for pool in third)


def test_projection_pool_replacement_keeps_old_cache_when_lane_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []
    attempts = 0
    context = _FakeProcessContext()

    class FakePool:
        def __init__(self, **_kwargs: Any) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 4:
                raise RuntimeError("lane creation failed")
            self.shutdown_calls: list[tuple[bool, bool]] = []
            created.append(self)

        def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
            self.shutdown_calls.append((wait, cancel_futures))

    old_pools = (FakePool(), FakePool())
    monkeypatch.setattr(leaf_projection, "_PROJECTION_POOLS", old_pools)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_POOL_AUTHORITY_KEY", "old")
    monkeypatch.setattr(leaf_projection, "_PROJECTION_POOL_WORKERS", 2)
    old_cancel = _FakeEvent()
    old_progress = (_FakeSharedValue(), _FakeSharedValue())
    monkeypatch.setattr(leaf_projection, "_PROJECTION_CANCEL_EVENT", old_cancel)
    monkeypatch.setattr(leaf_projection, "_PROJECTION_PROGRESS_VALUES", old_progress)
    monkeypatch.setattr(leaf_projection, "ProcessPoolExecutor", FakePool)
    monkeypatch.setattr(
        leaf_projection.multiprocessing,
        "get_context",
        lambda method: context,
    )

    with pytest.raises(RuntimeError, match="lane creation failed"):
        leaf_projection._get_projection_pools(
            2,
            authority_key="new",
            initializer_payload=("new",),
        )

    assert leaf_projection._PROJECTION_POOLS is old_pools
    assert leaf_projection._PROJECTION_POOL_WORKERS == 2
    assert leaf_projection._PROJECTION_POOL_AUTHORITY_KEY == "old"
    assert leaf_projection._PROJECTION_CANCEL_EVENT is old_cancel
    assert leaf_projection._PROJECTION_PROGRESS_VALUES is old_progress
    assert all(pool.shutdown_calls == [] for pool in old_pools)
    assert created[-1].shutdown_calls == [(False, True)]


def test_flow_completion_rejects_a_half_output_leaf_manifest() -> None:
    job = {
        "job_id": "job-leaf-half",
        "job_type": "rebuild_split_rows",
        "lease_token": "lease-1",
    }
    result = FlowProjectionResult(
        output_revision=5,
        detail_rows=1,
        rollup_rows=1,
        leaf_rows=3,
    )

    for completion in (complete_flow_job, complete_compute_job):
        cursor = _CompletionCursor(leaf_rows=2)
        with pytest.raises(RuntimeError, match="leaf"):
            asyncio.run(completion(cursor, job, result))
        assert all("status='succeeded'" not in sql.lower() for sql, _params in cursor.calls)


def test_half_leaf_output_rolls_back_and_enters_durable_retry() -> None:
    job = {
        "job_id": "job-leaf-retry",
        "job_type": "rebuild_split_rows",
        "lease_token": "lease-1",
        "attempts": 1,
        "max_attempts": 3,
        "source_key": "speed_lark",
        "source_batch_id": "batch-7",
    }
    cursor = _SequenceCursor(
        [
            job,
            {"job_id": job["job_id"]},
            job,
            {"output_revision": 5, "leaf_rows": 2},
        ]
    )
    connection = _Connection(cursor)

    async def partial_handler(_cur, _job):
        return FlowProjectionResult(
            output_revision=5,
            detail_rows=1,
            rollup_rows=1,
            leaf_rows=3,
        )

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="leaf-worker",
            handlers={"rebuild_split_rows": partial_handler},
        )
    )

    assert connection.rollbacks == 1
    assert connection.commits == 3
    assert result.completed == 0
    assert result.failed == 1
    assert result.items[0].status == "failed"
    assert "partial leaf output manifest" in result.items[0].detail
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "status='failed'" in sql
    assert "status='succeeded'" not in sql


def test_migration_027_is_narrow_leaf_output_and_manifest_count() -> None:
    sql = (
        Path("business_api/sql/027_flow_projection_leaf_rows.sql")
        .read_text(encoding="utf-8")
        .lower()
    )

    assert "business_flow_projection_leaf_rows" in sql
    for column in (
        "record_key text not null",
        "record_id bigint not null",
        "row_id text not null",
        "parent_row_id text",
        "level integer not null",
        "sort_order integer not null",
        "is_leaf boolean not null",
        "is_user_modified boolean not null",
        "output_revision bigint not null",
    ):
        assert column in sql
    assert "add column if not exists leaf_rows" in sql
    assert "revoke all privileges" in sql
    assert "costflow_business" in sql
    assert "vendor" not in sql
    assert "contract" not in sql
    assert "payment" not in sql


def test_business_api_image_pins_the_projection_accelerator() -> None:
    requirements = Path("business_api/requirements.txt").read_text(encoding="utf-8")

    assert "rapidfuzz==3.14.5" in requirements.splitlines()


def test_business_api_image_excludes_retired_release_collectors() -> None:
    dockerfile = Path("business_api/Dockerfile").read_text(encoding="utf-8")

    assert "ARG COSTFLOW_SOURCE_COMMIT" in dockerfile
    assert "COSTFLOW_IMAGE_SOURCE_COMMIT=${COSTFLOW_SOURCE_COMMIT}" in dockerfile
    assert "com.costflow.source.archive-sha256" in dockerfile
    assert "phase9_projection_performance_collect.py" not in dockerfile
    assert "phase9_terminal_credentials.py" not in dockerfile


def test_leaf_projection_rerun_is_deterministic_and_replaces_scope_first() -> None:
    def run_once() -> tuple[list[dict[str, Any]], list[str]]:
        cursor = _Cursor(
            sources=[_source_row()],
            projects=_project_rows(),
            cost_codes=_cost_code_rows(),
        )
        asyncio.run(
            rebuild_flow_projection(
                cursor,
                {
                    "job_id": "job-rerun",
                    "job_type": "rebuild_split_rows",
                    "source_key": "speed_lark",
                    "source_batch_id": "batch-7",
                },
            )
        )
        return (
            _inserted_rows(cursor, "business_flow_projection_leaf_rows"),
            [sql.lower() for sql, _params in cursor.calls],
        )

    first, first_sql = run_once()
    second, second_sql = run_once()

    assert first == second
    for statements in (first_sql, second_sql):
        delete_index = next(
            index
            for index, sql in enumerate(statements)
            if "delete from business_flow_projection_leaf_rows" in sql
        )
        insert_index = next(
            index
            for index, sql in enumerate(statements)
            if "insert into business_flow_projection_leaf_rows" in sql
        )
        assert delete_index < insert_index


def _retirement_source():
    source = {**_source_row(), "record_key": "speed::retained-code", "sw_cost_code": "", "desc_cost_code": "",
              "desc_details": "", "desc_reason": "", "payee": "Cailong Li"}
    projects = [_project_rows()[0]]
    _index, identities = _project_recognition_authority_from_rows(projects)
    payload = ([(0, source)], projects, _cost_code_rows(),
               [{"vendor_id": "vendor-cailong", "vendor_name": "Cailong Li", "scope_cost_codes": "01-00-0020"}],
               [], identities, 9, None, None)
    projected = _project_automatic_chunk(payload)
    leaves = [row for _index, rows in projected for row in rows if row.is_leaf]
    # A supplier default alone never changes recognized flow codes.
    assert {row.recognized_cost_code for row in leaves} == {""}
    from costflow.services.retained_recognition import recognition_input_hash

    source["_retained_recognition"] = {row.row_id: {"project_id": row.recognized_project_id,
        "cost_code": "01-00-0020", "input_hash": recognition_input_hash(source)} for row in leaves}
    return source, payload


def test_total_flow_preserves_migrated_code_without_automatic_supplier_defaults():
    source, payload = _retirement_source()
    source["amount"] = 120
    projected = _project_automatic_chunk(payload)
    leaves = [row for _index, rows in projected for row in rows if row.is_leaf]
    assert {row.recognized_cost_code for row in leaves} == {"01-00-0020"}
    assert {row.recognized_cost_code_state for row in leaves} == {"confirmed"}


def test_rebuild_persists_migrated_code_from_total_flow_authority():
    source, _payload = _retirement_source()
    cursor = _Cursor(sources=[source], projects=[_project_rows()[0]], cost_codes=_cost_code_rows())
    asyncio.run(rebuild_flow_projection(cursor, {"job_id": "retained-code-rebuild", "job_type": "rebuild_split_rows",
        "source_key": source["source_key"], "source_batch_id": source["source_batch_id"]}))
    leaves = [row for row in _inserted_rows(cursor, "business_flow_projection_leaf_rows") if row["is_leaf"]]
    assert {row["recognized_cost_code"] for row in leaves} == {"01-00-0020"}

def test_projection_index_retains_a_numbered_address_as_bond_witness():
    index, _ = _project_recognition_authority_from_rows([
        {"project_id": "A", "project_name": "31 Aspen Ave", "raw_json": {}},
        {"original_name": "31 Aspen Ave", "property_reference": "bond:1234567"},
    ])
    assert index.reference_captions["bond:1234567"] == {"31 Aspen Ave"}

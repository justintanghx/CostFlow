from __future__ import annotations

import asyncio
from typing import Any

import pytest

from business_api import cost_code_projection_jobs as jobs


class _Cursor:
    def __init__(self, *, fetchalls: list[list[dict[str, Any]]] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fetchalls = list(fetchalls or [])
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any]:
        return {"detail_rows": 30_141, "rollup_rows": 12, "leaf_rows": 43_315}

    async def fetchall(self) -> list[dict[str, Any]]:
        return self.fetchalls.pop(0) if self.fetchalls else []


def _job() -> dict[str, Any]:
    return {
        "job_id": "scan-1",
        "job_type": jobs.COST_CODE_SCAN_JOB_TYPE,
        "lease_token": "lease-1",
        "audit_id": "audit-1",
        "operation_id": "operation-1",
        "diagnostics_id": "diagnostics-1",
        "request_scope": {
            "cost_code_dictionary": {
                "revision": 9,
                "content_hash": "candidate-9",
                "rules_version": jobs.COST_CODE_RULES_VERSION,
            },
            "flow_projection_authority": {
                "revision": 4,
                "content_hash": "master-4",
            },
        },
    }


def test_dictionary_snapshot_is_canonical_and_revision_bound() -> None:
    rows = [
        {
            "code": "02",
            "description": "B",
            "desc_zh": "",
            "scope_en": "",
            "scope_zh": "",
            "level": 1,
            "sort_index": 2,
            "revision": 4,
            "is_deleted": 0,
        },
        {
            "code": "01",
            "description": "A",
            "desc_zh": "",
            "scope_en": "",
            "scope_zh": "",
            "level": 1,
            "sort_index": 1,
            "revision": 5,
            "is_deleted": 0,
        },
    ]

    first = jobs.dictionary_snapshot_from_rows(rows)
    second = jobs.dictionary_snapshot_from_rows(list(reversed(rows)))

    assert first == second
    assert first["revision"] == 9
    assert first["rules_version"] == jobs.COST_CODE_RULES_VERSION
    assert len(str(first["content_hash"])) == 64


def test_stale_dictionary_scan_writes_no_authoritative_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = _Cursor()

    async def no_replay(_cur: Any, _job_id: str):
        return None

    async def stage(_cur: Any, *, job: dict[str, Any]) -> int:
        assert job["job_id"] == "scan-1"
        return 30_141

    async def acquire(_cur: Any) -> bool:
        return True

    async def current(_cur: Any) -> dict[str, object]:
        return {
            "revision": 10,
            "content_hash": "newer-10",
            "rules_version": jobs.COST_CODE_RULES_VERSION,
        }

    async def current_master(_cur: Any) -> dict[str, object]:
        return {"revision": 4, "content_hash": "master-4"}

    async def flow_revision(_cur: Any) -> int:
        return 12

    monkeypatch.setattr(jobs, "_replay_result", no_replay)
    monkeypatch.setattr(jobs, "stage_cost_code_projection_candidates", stage)
    monkeypatch.setattr(jobs, "try_lock_cost_code_dictionary", acquire)
    monkeypatch.setattr(jobs, "cost_code_dictionary_snapshot", current)
    monkeypatch.setattr(jobs, "flow_projection_authority_snapshot", current_master)
    monkeypatch.setattr(jobs, "_current_flow_revision", flow_revision)

    result = asyncio.run(jobs.scan_cost_code_projection_changes(cursor, _job()))

    assert result.superseded is True
    assert result.scanned_records == 30_141
    assert result.changed_records == 0
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "business_cost_code_projection_scan_outputs" in sql
    assert "delete from business_flow_projection_leaf_rows" not in sql
    assert "insert into business_flow_projection_leaf_rows" not in sql
    assert "update business_projection_revisions" not in sql
    insert_sql, insert_params = next(
        (statement, params)
        for statement, params in cursor.calls
        if "insert into business_cost_code_projection_scan_outputs" in statement.lower()
    )
    assert insert_sql.count("%s") == len(insert_params)


def test_changed_publish_replaces_only_measured_records_and_queues_scoped_rollup() -> None:
    cursor = _Cursor()
    changes = [
        {
            "source_key": "ramp",
            "record_key": "ramp:2",
            "project_ids": ["p-old", "p-new"],
        },
        {
            "source_key": "speed_lark",
            "record_key": "speed:1",
            "project_ids": ["p-new"],
        },
    ]

    asyncio.run(
        jobs._publish_changed_records(
            cursor,
            job=_job(),
            changes=changes,
            output_revision=13,
        )
    )

    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "delete from business_flow_projection_leaf_rows target" in sql
    assert "using costflow_cost_code_changed_records changed" in sql
    assert "insert into business_flow_projection_leaf_rows" in sql
    assert "from costflow_cost_code_projection_candidates candidate" in sql
    assert "rebuild_split_rows" not in sql
    rollup_params = next(
        params
        for statement, params in cursor.calls
        if "insert into business_compute_jobs" in statement.lower()
    )
    assert jobs.PROJECT_ROLLUP_JOB_TYPE in rollup_params
    assert sorted(jobs._json_list(rollup_params[6])) == ["p-new", "p-old"]


def test_changed_publish_receipt_counts_only_the_leaf_flow_authority() -> None:
    cursor = _Cursor()

    asyncio.run(
        jobs._publish_changed_records(
            cursor,
            job=_job(),
            changes=[
                {
                    "source_key": "ramp",
                    "record_key": "ramp:2",
                    "project_ids": [],
                }
            ],
            output_revision=13,
        )
    )

    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "business_flow_projection_leaf_rows" in sql
    assert "business_flow_projection_rows" not in sql
    assert "business_flow_projection_rollups" not in sql


def test_changed_source_rows_are_revision_locked_and_stale_candidates_are_dropped() -> None:
    cursor = _Cursor(
        fetchalls=[
            [{"source_key": "speed_lark", "record_key": "speed:1"}],
            [{"source_key": "speed_lark", "record_key": "speed:1"}],
        ]
    )
    changes = [
        {
            "source_key": "speed_lark",
            "record_key": "speed:1",
            "project_ids": ["project-1"],
        },
        {
            "source_key": "ramp",
            "record_key": "ramp:2",
            "project_ids": ["project-2"],
        },
    ]

    safe = asyncio.run(jobs._lock_current_changed_records(cursor, changes))

    assert safe == [changes[0]]
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "for update of source" in sql
    assert "source.revision=frozen.revision" in sql
    assert "delete from costflow_cost_code_changed_records" in sql


def test_dictionary_scan_excludes_complete_manual_trees_from_change_detection() -> None:
    cursor = _Cursor(fetchalls=[[]])

    assert asyncio.run(jobs._changed_records(cursor)) == []

    sql = cursor.calls[0][0].lower()
    assert "not exists" in sql
    assert "manual.is_user_modified=true" in sql
    assert "manual.record_key=leaf.record_key" in sql

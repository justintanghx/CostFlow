from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from business_api.jobs import KNOWN_JOB_TYPES
from scripts import phase9_authority_job_receipts as receipts


def _passing_receipt(job_type: str) -> dict[str, object]:
    return {
        "job_type": job_type,
        "passed": True,
        "success": {
            "job_id": f"success-{job_type}",
            "status": "succeeded",
            "attempts": 1,
            "output_revision": 7,
            "lease_verified": True,
            "audit_verified": True,
        },
        "fault_probe": {
            "job_id": f"fault-{job_type}",
            "attempts": 3,
            "max_attempts": 3,
            "retry_verified": True,
            "dead_letter_verified": True,
            "lease_receipts": [
                {"attempt": attempt, "status": "running", "lease_verified": True}
                for attempt in range(1, 4)
            ],
        },
    }


def test_verify_matrix_requires_all_ten_registered_job_types() -> None:
    assert set(receipts.PERSISTED_OUTPUT_HANDLERS) == set(KNOWN_JOB_TYPES)
    rows = [_passing_receipt(job_type) for job_type in sorted(KNOWN_JOB_TYPES)]

    summary = receipts.verify_job_matrix(rows)

    assert summary == {
        "implemented": 10,
        "missing": 0,
        "passed": 10,
        "failed": 0,
        "ready": True,
    }


def test_verify_matrix_fails_closed_for_missing_or_incomplete_receipt() -> None:
    rows = [_passing_receipt(job_type) for job_type in sorted(KNOWN_JOB_TYPES)]
    rows.pop()
    rows[0]["fault_probe"]["dead_letter_verified"] = False  # type: ignore[index]

    summary = receipts.verify_job_matrix(rows)

    assert summary["implemented"] == 9
    assert summary["missing"] == 1
    assert summary["passed"] == 8
    assert summary["failed"] == 1
    assert summary["ready"] is False


def test_collect_matrix_keeps_running_after_one_job_failure(monkeypatch) -> None:
    fixtures = [
        {"job_type": item, "request": {"job_type": item}} for item in sorted(KNOWN_JOB_TYPES)
    ]
    scenario = SimpleNamespace(
        binding={
            "commit": "a" * 40,
        },
        jobs=fixtures,
        project_id="S0014",
    )
    seen: list[str] = []
    fixture_events: list[object] = []

    async def fake_execute(
        _scenario, _http, _connection, fixture, *, run_id, fixture_connection=None
    ):
        assert fixture_connection is not None
        job_type = str(fixture["job_type"])
        seen.append(job_type)
        if len(seen) == 3:
            raise RuntimeError("deterministic terminal red")
        return _passing_receipt(job_type)

    async def capture_fixture_state(_connection, *, run_id, authority_project_id):
        fixture_events.append(("capture", run_id, authority_project_id))
        return {"row_count": 30_685, "content_hash": "a" * 64}

    async def restore_fixture_state(_connection, state, *, run_id):
        fixture_events.append(("restore", run_id, state))
        return {"row_count": 30_685, "content_hash": "a" * 64, "verified": True}

    monkeypatch.setattr(receipts, "_execute_job", fake_execute)
    monkeypatch.setattr(
        receipts, "_capture_job_fixture_state", capture_fixture_state, raising=False
    )
    monkeypatch.setattr(
        receipts, "_restore_job_fixture_state", restore_fixture_state, raising=False
    )
    monkeypatch.setattr(receipts, "_acquire_worker_isolation", _no_op)
    monkeypatch.setattr(receipts, "_release_worker_isolation", _no_op)
    monkeypatch.setattr(receipts, "_prepare_vendor_fixture", _no_op)

    payload = asyncio.run(
        receipts.collect_job_matrix(
            scenario,
            http=object(),
            connection=object(),
            fixture_connection=object(),
            run_id="authority-test",
        )
    )

    assert seen == sorted(KNOWN_JOB_TYPES)
    assert fixture_events == [
        ("capture", "authority-test", "S0014"),
        (
            "restore",
            "authority-test",
            {"row_count": 30_685, "content_hash": "a" * 64},
        ),
    ]
    assert payload["fixture_restoration"] == {
        "row_count": 30_685,
        "content_hash": "a" * 64,
        "verified": True,
    }
    assert len(payload["receipts"]) == 10
    assert payload["summary"] == {
        "implemented": 10,
        "missing": 0,
        "passed": 9,
        "failed": 1,
        "ready": False,
    }
    failure = payload["receipts"][2]
    assert failure["classification"] == "EVIDENCE_METHOD_RED"
    assert failure["error"] == "job_terminal_execution_failed"
    assert failure["errors"][0]["diagnostic_completeness"] == {
        "complete": True,
        "missing": [],
    }
    assert failure["errors"][0]["diagnostic"]["field"] == "job_terminal_completion"
    assert failure["errors"][0]["child_outcome"]["returncode"] is None


def test_collect_matrix_emits_progress_and_bounds_each_job(monkeypatch, capsys) -> None:
    fixtures = [
        {"job_type": item, "request": {"job_type": item}} for item in sorted(KNOWN_JOB_TYPES)
    ]
    scenario = SimpleNamespace(binding={"commit": "a" * 40}, jobs=fixtures)

    async def fake_execute(_scenario, _http, _connection, fixture, *, run_id):
        if fixture is fixtures[0]:
            await asyncio.sleep(0.02)
        return _passing_receipt(str(fixture["job_type"]))

    monkeypatch.setattr(receipts, "_execute_job", fake_execute)
    monkeypatch.setattr(receipts, "_acquire_worker_isolation", _no_op)
    monkeypatch.setattr(receipts, "_release_worker_isolation", _no_op)

    payload = asyncio.run(
        receipts.collect_job_matrix(
            scenario,
            http=object(),
            connection=object(),
            run_id="authority-test",
            job_timeout_seconds=0.001,
        )
    )

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 20
    assert '"phase": "started"' in lines[0]
    assert '"phase": "failed"' in lines[1]
    assert '"phase": "passed"' in lines[-1]
    assert payload["receipts"][0]["error"] == "job_terminal_timeout"
    assert payload["receipts"][0]["classification"] == "EVIDENCE_METHOD_RED"
    assert payload["receipts"][0]["errors"][0]["diagnostic_completeness"]["complete"]
    assert payload["summary"]["passed"] == 9


def test_target_worker_defers_and_restores_other_ready_rows(monkeypatch) -> None:
    events: list[object] = []

    async def fake_defer(_connection, job_id):
        events.append(("defer", job_id))
        return [("older-job", "original-time")]

    async def fake_restore(_connection, rows):
        events.append(("restore", rows))

    async def fake_run(_connection, **kwargs):
        events.append(
            (
                "run",
                kwargs["worker_id"],
                kwargs["target_job_id"],
                kwargs["bypass_terminal_gate"],
            )
        )
        return SimpleNamespace(
            items=[SimpleNamespace(job_id="target", job_type="rebuild_split_rows")]
        )

    monkeypatch.setattr(receipts, "_defer_other_ready", fake_defer)
    monkeypatch.setattr(receipts, "_restore_deferred", fake_restore)
    monkeypatch.setattr(receipts, "run_compute_projection_jobs", fake_run)

    item = asyncio.run(
        receipts._run_target_worker(
            object(),
            job_id="target",
            job_type="rebuild_split_rows",
            worker_id="worker",
            handlers={},
        )
    )

    assert item.job_id == "target"
    assert events == [
        ("defer", "target"),
        ("run", "worker", "target", True),
        ("restore", [("older-job", "original-time")]),
    ]


def test_ai_fixture_reopens_existing_row_with_monotonic_revision() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[object, ...]]] = []
            self.fetches = [
                {"source_key": "speed_lark", "record_key": "row-1", "amount": 10},
                {"revision": 7},
            ]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, sql, params=()):
            self.calls.append((" ".join(sql.split()), tuple(params)))

        async def fetchone(self):
            return self.fetches.pop(0)

    class Connection:
        def __init__(self) -> None:
            self.cursor_value = Cursor()
            self.commits = 0

        def cursor(self):
            return self.cursor_value

        async def commit(self):
            self.commits += 1

    connection = Connection()
    fixture = {
        "job_type": "apply_ai_cost_analysis",
        "request": {"job_type": "apply_ai_cost_analysis", "payload": {}},
    }

    prepared = asyncio.run(
        receipts._prepare_job_fixture(
            connection,
            fixture,
            authority_project_id="S0014",
        )
    )

    insert_sql = next(
        sql
        for sql, _params in connection.cursor_value.calls
        if "insert into ai_cost_analysis" in sql
    )
    assert "revision=ai_cost_analysis.revision+1" in insert_sql
    assert "returning revision" in insert_sql
    assert prepared["request"]["payload"] == {
        "analysis_id": receipts._AI_ANALYSIS_ID,
        "expected_analysis_revision": 7,
    }
    assert prepared["request"]["scope"] == {"project_id": "S0014"}
    assert prepared["request"]["project_ids"] == ["S0014"]
    assert prepared["_terminal_request_scope"] == {
        "source_records": [{"source_key": "speed_lark", "record_key": "row-1"}]
    }
    rows_payload = next(
        params[4]
        for sql, params in connection.cursor_value.calls
        if "insert into ai_cost_analysis" in sql
    )
    assert json.loads(str(rows_payload)) == [{"project": "", "code": "", "amount": 10.0}]
    assert connection.commits == 1


def test_snapshot_fixture_supplies_project_and_authorization_scope() -> None:
    class Connection:
        pass

    fixture = {
        "job_type": "capture_cost_report_snapshot",
        "request": {"job_type": "capture_cost_report_snapshot"},
    }

    prepared = asyncio.run(
        receipts._prepare_job_fixture(
            Connection(),
            fixture,
            authority_project_id="S0014",
        )
    )

    assert prepared["request"] == {
        "job_type": "capture_cost_report_snapshot",
        "scope": {"project_id": "S0014"},
        "project_ids": ["S0014"],
        "payload": {"project_id": "S0014"},
    }


async def _no_op(_connection) -> None:
    return None


def test_vendor_fixture_is_self_contained_before_count_validation() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[object, ...]]] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, sql, params=()):
            self.calls.append((" ".join(sql.split()), tuple(params)))

        async def fetchone(self):
            return {"row_count": 1}

    class Connection:
        def __init__(self) -> None:
            self.cursor_value = Cursor()
            self.commits = 0

        def cursor(self):
            return self.cursor_value

        async def commit(self):
            self.commits += 1

    connection = Connection()
    fixture = {
        "job_type": "rebuild_vendor_resolution",
        "request": {"job_type": "rebuild_vendor_resolution"},
    }

    prepared = asyncio.run(receipts._prepare_job_fixture(connection, fixture))

    sql = "\n".join(statement.lower() for statement, _ in connection.cursor_value.calls)
    assert connection.cursor_value.calls[0][0] == ("set local session_replication_role='replica'")
    assert "insert into cloud_project_master" in sql
    assert "insert into source_transactions" in sql
    assert "insert into business_flow_projection_leaf_rows" in sql
    assert prepared["request"]["source_key"] == receipts._AUTHORITY_SOURCE_KEY
    assert connection.commits == 1


def test_prepare_failure_preserves_stable_tool_adapter_code(monkeypatch) -> None:
    async def fail_prepare(_connection, _fixture, **_kwargs):
        raise receipts.JobTerminalError("job_vendor_source_fixture_invalid")

    monkeypatch.setattr(receipts, "_prepare_job_fixture", fail_prepare)
    fixture = {
        "job_type": "rebuild_vendor_resolution",
        "request": {"job_type": "rebuild_vendor_resolution"},
    }

    async def rollback() -> None:
        return None

    row = asyncio.run(
        receipts._execute_job(
            SimpleNamespace(),
            object(),
            SimpleNamespace(rollback=rollback),
            fixture,
            run_id="authority-test",
        )
    )

    assert row["job_type"] == "rebuild_vendor_resolution"
    assert row["passed"] is False
    assert row["classification"] == "EVIDENCE_METHOD_RED"
    assert row["error"] == "job_vendor_source_fixture_invalid"
    assert row["errors"][0]["diagnostic_completeness"] == {
        "complete": True,
        "missing": [],
    }


def test_execute_job_uses_separate_fixture_owner_connection(monkeypatch) -> None:
    runtime_connection = SimpleNamespace(rollback=lambda: None)
    fixture_connection = SimpleNamespace(rollback=lambda: None)
    seen: list[object] = []

    async def fail_prepare(connection, _fixture, **_kwargs):
        seen.append(connection)
        raise receipts.JobTerminalError("fixture_sentinel")

    async def rollback_runtime() -> None:
        return None

    async def rollback_fixture() -> None:
        return None

    runtime_connection.rollback = rollback_runtime
    fixture_connection.rollback = rollback_fixture
    monkeypatch.setattr(receipts, "_prepare_job_fixture", fail_prepare)

    row = asyncio.run(
        receipts._execute_job(
            SimpleNamespace(),
            object(),
            runtime_connection,
            {
                "job_type": "rebuild_vendor_resolution",
                "request": {"job_type": "rebuild_vendor_resolution"},
            },
            run_id="authority-test",
            fixture_connection=fixture_connection,
        )
    )

    assert seen == [fixture_connection]
    assert row["classification"] == "EVIDENCE_METHOD_RED"
    assert row["errors"][0]["diagnostic_completeness"]["complete"] is True


def test_job_fixture_owner_dsn_must_match_runtime_database(monkeypatch) -> None:
    database = "costflow_semantic_fixture"
    monkeypatch.setenv(
        "COSTFLOW_SEMANTIC_CLEANUP_DSN",
        f"postgresql://supabase_admin:owner@127.0.0.1:5432/{database}",
    )

    cleanup = receipts._cleanup_dsn(
        f"postgresql://costflow_business:runtime@127.0.0.1:5432/{database}"
    )

    assert cleanup.startswith("postgresql://supabase_admin:")


def test_success_failure_records_each_expected_and_actual_predicate(monkeypatch) -> None:
    async def no_op(*_args, **_kwargs) -> None:
        return None

    async def run_worker(*_args, **_kwargs):
        return SimpleNamespace(status="succeeded")

    async def job_row(*_args, **_kwargs):
        return {
            "status": "succeeded",
            "attempts": 1,
            "output_revision": 0,
            "started_at": "started",
            "heartbeat_at": "heartbeat",
            "finished_at": "finished",
            "audit_id": "audit-1",
            "mutation_audit_id": "audit-1",
            "mutation_operation": "start",
            "mutation_entity_type": "compute_job",
            "mutation_entity_id": "job-1",
        }

    monkeypatch.setattr(receipts, "_queue_job", lambda *_args, **_kwargs: "job-1")
    monkeypatch.setattr(receipts, "_prepare_queued_job", no_op)
    monkeypatch.setattr(receipts, "_make_ready", no_op)
    monkeypatch.setattr(receipts, "_run_target_worker", run_worker)
    monkeypatch.setattr(receipts, "_job_row", job_row)
    monkeypatch.setattr(receipts, "_defer_unfinished", no_op)

    with pytest.raises(receipts.JobTerminalError) as caught:
        asyncio.run(
            receipts._success_receipt(
                SimpleNamespace(),
                object(),
                object(),
                {"job_type": "apply_ai_cost_analysis"},
                run_id="authority-test",
            )
        )

    diagnostic = caught.value.diagnostic
    assert diagnostic["item"] == "job:apply_ai_cost_analysis:success"
    assert diagnostic["field"] == "success_receipt_predicates"
    assert diagnostic["expected"]["output_revision_at_least"] == 1
    assert diagnostic["actual"]["output_revision"] == 0
    assert diagnostic["failed_predicates"] == ["output_revision_at_least"]


def test_job_matrix_preserves_early_middle_late_failures(monkeypatch) -> None:
    expected = sorted(KNOWN_JOB_TYPES)
    failures = {
        expected[0]: RuntimeError,
        expected[len(expected) // 2]: LookupError,
        expected[-1]: ValueError,
    }

    async def execute(_scenario, _http, _connection, fixture, *, run_id):
        del run_id
        job_type = fixture["job_type"]
        error_type = failures.get(job_type)
        if error_type is not None:
            raise error_type(f"{job_type} sentinel message")
        return {
            "job_type": job_type,
            "passed": False,
            "classification": "AUTHORITY_VIOLATION",
            "errors": [],
        }

    async def isolation(_connection) -> None:
        return None

    monkeypatch.setattr(receipts, "_execute_job", execute)
    monkeypatch.setattr(receipts, "_acquire_worker_isolation", isolation)
    monkeypatch.setattr(receipts, "_release_worker_isolation", isolation)
    scenario = SimpleNamespace(
        jobs=[{"job_type": job_type} for job_type in expected],
        binding={"commit": "a" * 40},
    )

    result = asyncio.run(
        receipts.collect_job_matrix(
            scenario,
            http=object(),
            connection=object(),
            run_id="real-path-closure",
        )
    )

    assert [row["job_type"] for row in result["receipts"]] == expected
    captured = [row for row in result["receipts"] if row["job_type"] in failures]
    assert [row["errors"][0]["id"] for row in captured] == [
        f"job:{expected[0]}",
        f"job:{expected[len(expected) // 2]}",
        f"job:{expected[-1]}",
    ]
    assert [row["errors"][0]["error_type"] for row in captured] == [
        "RuntimeError",
        "LookupError",
        "ValueError",
    ]
    assert all(
        row["errors"][0]["sanitized_error_message"].endswith("sentinel message") for row in captured
    )

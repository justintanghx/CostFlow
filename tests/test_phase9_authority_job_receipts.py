from __future__ import annotations

import asyncio
from types import SimpleNamespace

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
    scenario = SimpleNamespace(binding={"commit": "a" * 40}, jobs=fixtures)
    seen: list[str] = []

    async def fake_execute(_scenario, _http, _connection, fixture, *, run_id):
        job_type = str(fixture["job_type"])
        seen.append(job_type)
        if len(seen) == 3:
            raise RuntimeError("deterministic terminal red")
        return _passing_receipt(job_type)

    monkeypatch.setattr(receipts, "_execute_job", fake_execute)

    payload = asyncio.run(
        receipts.collect_job_matrix(
            scenario,
            http=object(),
            connection=object(),
            run_id="authority-test",
        )
    )

    assert seen == sorted(KNOWN_JOB_TYPES)
    assert len(payload["receipts"]) == 10
    assert payload["summary"] == {
        "implemented": 10,
        "missing": 0,
        "passed": 9,
        "failed": 1,
        "ready": False,
    }
    failure = payload["receipts"][2]
    assert failure["classification"] == "AUTHORITY_VIOLATION"
    assert failure["error"] == "job_terminal_execution_failed"


def test_collect_matrix_emits_progress_and_bounds_each_job(monkeypatch, capsys) -> None:
    fixtures = [
        {"job_type": item, "request": {"job_type": item}}
        for item in sorted(KNOWN_JOB_TYPES)
    ]
    scenario = SimpleNamespace(binding={"commit": "a" * 40}, jobs=fixtures)

    async def fake_execute(_scenario, _http, _connection, fixture, *, run_id):
        if fixture is fixtures[0]:
            await asyncio.sleep(0.02)
        return _passing_receipt(str(fixture["job_type"]))

    monkeypatch.setattr(receipts, "_execute_job", fake_execute)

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
    assert payload["summary"]["passed"] == 9


def test_target_worker_defers_and_restores_other_ready_rows(monkeypatch) -> None:
    events: list[object] = []

    async def fake_defer(_connection, job_id):
        events.append(("defer", job_id))
        return [("older-job", "original-time")]

    async def fake_restore(_connection, rows):
        events.append(("restore", rows))

    async def fake_run(_connection, **kwargs):
        events.append(("run", kwargs["worker_id"]))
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
        ("run", "worker"),
        ("restore", [("older-job", "original-time")]),
    ]

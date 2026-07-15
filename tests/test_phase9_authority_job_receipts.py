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

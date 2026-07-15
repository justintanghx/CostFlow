#!/usr/bin/env python3
"""Collect real lease/retry/dead-letter/output receipts for all compute jobs.

The driver consumes the same manifest as the full-cloud authority terminal.  It
queues each registered job through the loopback Business API, executes the
shipping PostgreSQL worker once for a successful persisted-output receipt, and
then executes a separate deterministic failure probe through that same worker
until its durable retry budget reaches ``dead``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.compute_projection_jobs import (  # noqa: E402
    PERSISTED_OUTPUT_HANDLERS,
    run_compute_projection_jobs,
)
from business_api.jobs import KNOWN_JOB_TYPES  # noqa: E402
from scripts.phase9_full_cloud_authority_terminal import (  # noqa: E402
    RealHttp,
    Scenario,
    load_scenario,
)
from scripts.phase9_terminal_credentials import safe_error_payload  # noqa: E402

SCHEMA = "costflow.authority_job_receipts.v1"
_FAULT_MARKER = "authority_terminal_deterministic_fault"


class JobTerminalError(RuntimeError):
    """A stable fail-closed error that is safe to include in terminal evidence."""


def _receipt_passed(row: dict[str, Any]) -> bool:
    success = row.get("success") if isinstance(row.get("success"), dict) else {}
    fault = row.get("fault_probe") if isinstance(row.get("fault_probe"), dict) else {}
    leases = fault.get("lease_receipts") if isinstance(fault.get("lease_receipts"), list) else []
    max_attempts = int(fault.get("max_attempts") or 0)
    return bool(
        row.get("passed")
        and success.get("status") == "succeeded"
        and int(success.get("attempts") or 0) >= 1
        and int(success.get("output_revision") or 0) >= 1
        and success.get("lease_verified") is True
        and success.get("audit_verified") is True
        and max_attempts >= 2
        and int(fault.get("attempts") or 0) == max_attempts
        and fault.get("retry_verified") is True
        and fault.get("dead_letter_verified") is True
        and len(leases) == max_attempts
        and all(
            isinstance(item, dict) and item.get("lease_verified") is True for item in leases
        )
    )


def verify_job_matrix(rows: list[dict[str, Any]]) -> dict[str, int | bool]:
    """Verify exact source-derived job coverage without trusting caller counts."""
    expected = set(KNOWN_JOB_TYPES)
    identities = [str(row.get("job_type") or "").strip() for row in rows]
    unique = {identity for identity in identities if identity in expected}
    duplicates = len(identities) != len(set(identities))
    passed = sum(
        1
        for row in rows
        if str(row.get("job_type") or "").strip() in expected and _receipt_passed(row)
    )
    implemented = len(unique)
    missing = len(expected - unique)
    failed = max(0, implemented - passed)
    return {
        "implemented": implemented,
        "missing": missing,
        "passed": passed,
        "failed": failed,
        "ready": not duplicates and missing == 0 and failed == 0 and len(rows) == len(expected),
    }


def _queue_job(http: Any, scenario: Scenario, fixture: dict[str, Any], *, key: str) -> str:
    job_type = str(fixture.get("job_type") or "").strip()
    body = dict(fixture.get("request") or {})
    if job_type not in KNOWN_JOB_TYPES or body.get("job_type") != job_type:
        raise JobTerminalError("job_manifest_identity_invalid")
    body["idempotency_key"] = key
    status, payload = http.request(
        "POST",
        "/jobs",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=key,
    )
    job_id = str(payload.get("job_id") or "").strip()
    if status != 200 or not job_id:
        raise JobTerminalError("job_queue_failed")
    return job_id


async def _job_row(connection: Any, job_id: str) -> dict[str, Any]:
    async with connection.cursor() as cur:
        await cur.execute(
            """
            select job.job_id,job.job_type,job.status,job.attempts,job.max_attempts,
                   job.lease_owner,job.lease_token,job.lease_expires_at,
                   job.started_at,job.heartbeat_at,job.finished_at,
                   job.output_revision,job.last_error,job.audit_id,
                   mutation.audit_id as mutation_audit_id,
                   mutation.operation as mutation_operation,
                   mutation.entity_type as mutation_entity_type,
                   mutation.entity_id as mutation_entity_id
            from business_compute_jobs job
            left join business_mutations mutation on mutation.audit_id=job.audit_id
            where job.job_id=%s
            """,
            (job_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise JobTerminalError("job_postgres_receipt_missing")
    return dict(row)


async def _make_ready(connection: Any, job_id: str) -> None:
    async with connection.cursor() as cur:
        await cur.execute(
            """update business_compute_jobs set not_before=now()-interval '1 second'
            where job_id=%s and status in ('queued','failed')""",
            (job_id,),
        )
    await connection.commit()


async def _defer_unfinished(connection: Any, job_id: str) -> None:
    """Keep one red receipt from contaminating later matrix entries."""
    await connection.rollback()
    async with connection.cursor() as cur:
        await cur.execute(
            """update business_compute_jobs set not_before=now()+interval '1 day'
            where job_id=%s and status in ('queued','failed')""",
            (job_id,),
        )
    await connection.commit()


def _one_worker_item(response: Any, *, job_id: str, job_type: str) -> Any:
    items = list(response.items)
    if len(items) != 1:
        raise JobTerminalError("job_worker_attempt_count_invalid")
    item = items[0]
    if str(item.job_id) != job_id or str(item.job_type) != job_type:
        raise JobTerminalError("job_worker_claimed_unexpected_row")
    return item


async def _success_receipt(
    scenario: Scenario,
    http: Any,
    connection: Any,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    job_type = str(fixture["job_type"])
    job_id = _queue_job(http, scenario, fixture, key=f"{run_id}:success:{job_type}")
    succeeded = False
    try:
        await _make_ready(connection, job_id)
        response = await run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id=f"authority-success-{job_type}",
            lease_seconds=30,
            retry_delay_seconds=0,
            handlers=PERSISTED_OUTPUT_HANDLERS,
        )
        item = _one_worker_item(response, job_id=job_id, job_type=job_type)
        row = await _job_row(connection, job_id)
        audit_verified = bool(
            row.get("audit_id")
            and row.get("audit_id") == row.get("mutation_audit_id")
            and row.get("mutation_operation") == "start"
            and row.get("mutation_entity_type") == "compute_job"
            and row.get("mutation_entity_id") == job_id
        )
        output_revision = int(row.get("output_revision") or 0)
        succeeded = bool(
            item.status == "succeeded"
            and row.get("status") == "succeeded"
            and int(row.get("attempts") or 0) >= 1
            and output_revision >= 1
            and row.get("started_at")
            and row.get("heartbeat_at")
            and row.get("finished_at")
            and audit_verified
        )
        if not succeeded:
            raise JobTerminalError("job_success_receipt_incomplete")
        return {
            "job_id": job_id,
            "status": "succeeded",
            "attempts": int(row["attempts"]),
            "output_revision": output_revision,
            "lease_verified": True,
            "audit_verified": True,
        }
    finally:
        if not succeeded:
            await _defer_unfinished(connection, job_id)


async def _fault_receipt(
    scenario: Scenario,
    http: Any,
    connection: Any,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    job_type = str(fixture["job_type"])
    job_id = _queue_job(http, scenario, fixture, key=f"{run_id}:fault:{job_type}")
    await _make_ready(connection, job_id)
    queued = await _job_row(connection, job_id)
    max_attempts = int(queued.get("max_attempts") or 0)
    if not 2 <= max_attempts <= 10:
        await _defer_unfinished(connection, job_id)
        raise JobTerminalError("job_retry_budget_invalid")
    lease_receipts: list[dict[str, Any]] = []
    durable_states: list[dict[str, Any]] = []

    async def deterministic_failure(cur: Any, job: dict[str, Any]) -> Any:
        await cur.execute(
            """select status,attempts,lease_owner,lease_token,lease_expires_at,
                      started_at,heartbeat_at
               from business_compute_jobs where job_id=%s""",
            (job_id,),
        )
        row = await cur.fetchone()
        current = dict(row) if row is not None else {}
        lease_verified = bool(
            current.get("status") == "running"
            and int(current.get("attempts") or 0) >= 1
            and current.get("lease_owner")
            and current.get("lease_token")
            and current.get("lease_expires_at")
            and current.get("started_at")
            and current.get("heartbeat_at")
        )
        lease_receipts.append(
            {
                "attempt": int(current.get("attempts") or 0),
                "status": str(current.get("status") or ""),
                "lease_verified": lease_verified,
            }
        )
        raise RuntimeError(f"{_FAULT_MARKER}:{job_type}")

    for expected_attempt in range(1, max_attempts + 1):
        response = await run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id=f"authority-fault-{job_type}-{expected_attempt}",
            lease_seconds=30,
            retry_delay_seconds=0,
            handlers={job_type: deterministic_failure},
        )
        item = _one_worker_item(response, job_id=job_id, job_type=job_type)
        row = await _job_row(connection, job_id)
        expected_status = "dead" if expected_attempt == max_attempts else "failed"
        if (
            item.status != expected_status
            or row.get("status") != expected_status
            or int(row.get("attempts") or 0) != expected_attempt
            or _FAULT_MARKER not in str(row.get("last_error") or "")
        ):
            await _defer_unfinished(connection, job_id)
            raise JobTerminalError("job_fault_receipt_incomplete")
        durable_states.append(
            {
                "attempt": expected_attempt,
                "status": expected_status,
                "last_error_verified": True,
            }
        )
        if expected_status == "failed":
            await _make_ready(connection, job_id)

    retry_verified = bool(
        len(durable_states) == max_attempts
        and [row["attempt"] for row in durable_states] == list(range(1, max_attempts + 1))
        and all(row["status"] == "failed" for row in durable_states[:-1])
    )
    dead_letter_verified = durable_states[-1]["status"] == "dead"
    lease_verified = bool(
        len(lease_receipts) == max_attempts
        and [row["attempt"] for row in lease_receipts] == list(range(1, max_attempts + 1))
        and all(row["lease_verified"] is True for row in lease_receipts)
    )
    if not (retry_verified and dead_letter_verified and lease_verified):
        raise JobTerminalError("job_fault_receipt_incomplete")
    return {
        "job_id": job_id,
        "attempts": max_attempts,
        "max_attempts": max_attempts,
        "retry_verified": True,
        "dead_letter_verified": True,
        "lease_receipts": lease_receipts,
        "durable_states": durable_states,
    }


async def _execute_job(
    scenario: Scenario,
    http: Any,
    connection: Any,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    job_type = str(fixture.get("job_type") or "").strip()
    row: dict[str, Any] = {"job_type": job_type}
    errors: list[str] = []
    try:
        row["success"] = await _success_receipt(
            scenario, http, connection, fixture, run_id=run_id
        )
    except JobTerminalError as exc:
        errors.append(str(exc))
    except Exception:
        errors.append("success_receipt_unexpected_error")
    try:
        row["fault_probe"] = await _fault_receipt(
            scenario, http, connection, fixture, run_id=run_id
        )
    except JobTerminalError as exc:
        errors.append(str(exc))
    except Exception:
        errors.append("fault_receipt_unexpected_error")
    row["passed"] = not errors
    if errors:
        row.update(classification="AUTHORITY_VIOLATION", errors=errors)
    return row


async def collect_job_matrix(
    scenario: Scenario,
    *,
    http: Any,
    connection: Any,
    run_id: str,
) -> dict[str, Any]:
    """Execute every manifest job and collect the complete red/green batch."""
    receipts: list[dict[str, Any]] = []
    for fixture in scenario.jobs:
        try:
            row = await _execute_job(
                scenario,
                http,
                connection,
                fixture,
                run_id=run_id,
            )
        except Exception:
            row = {
                "job_type": str(fixture.get("job_type") or ""),
                "passed": False,
                "classification": "AUTHORITY_VIOLATION",
                "error": "job_terminal_execution_failed",
            }
        receipts.append(row)
    return {
        "schema": SCHEMA,
        "binding": dict(scenario.binding),
        "summary": verify_job_matrix(receipts),
        "receipts": receipts,
    }


async def _run(scenario_path: Path, output: Path) -> bool:
    try:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - terminal environment gate
        raise JobTerminalError("psycopg_unavailable") from exc
    scenario = load_scenario(scenario_path)
    try:
        connection = await AsyncConnection.connect(scenario.dsn, row_factory=dict_row)
    except Exception:
        raise JobTerminalError("staging_postgres_connection_failed") from None
    try:
        payload = await collect_job_matrix(
            scenario,
            http=RealHttp(scenario.api_url),
            connection=connection,
            run_id=f"authority-jobs-{scenario.binding['commit'][:8]}-{int(time.time())}",
        )
    finally:
        await connection.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return bool(payload["summary"]["ready"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if os.name == "nt":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        return 0 if asyncio.run(_run(args.scenario, args.output)) else 1
    except Exception as exc:
        print(json.dumps(safe_error_payload(exc), sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

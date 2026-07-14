from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from business_api.diagnostics_retention_scheduler import (
    EXIT_CONFIG,
    EXIT_MIGRATION_NOT_READY,
    EXIT_OK,
    EXIT_RUN_FAILED,
    DiagnosticsRetentionScheduler,
    RetentionExecution,
    RetentionPolicy,
    main,
)


class FakeClock:
    def __init__(self, now: datetime):
        self.current = now
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.current

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)


class FakeWorker:
    def __init__(self, execution=None, error: Exception | None = None):
        self.execution = execution
        self.error = error
        self.run_calls = []
        self.audit_results = []

    async def run_locked(self, **kwargs):
        self.run_calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.execution

    async def record_scheduler_result(self, result):
        self.audit_results.append(result)


class SequenceWorker(FakeWorker):
    def __init__(self, outcomes):
        super().__init__()
        self.outcomes = list(outcomes)

    async def run_locked(self, **kwargs):
        self.run_calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class AuditFailWorker(FakeWorker):
    async def record_scheduler_result(self, result):
        raise RuntimeError("audit table unavailable")


def test_due_retention_run_records_deleted_count_and_daily_next_run():
    now = datetime(2026, 7, 11, 3, 0, tzinfo=UTC)
    clock = FakeClock(now)
    worker = FakeWorker(RetentionExecution(status="succeeded", deleted=7))
    scheduler = DiagnosticsRetentionScheduler(worker, clock=clock)

    result = asyncio.run(scheduler.run_once())

    assert result.status == "succeeded"
    assert result.deleted == 7
    assert result.retention_days == 180
    assert result.next_run_at == now + timedelta(days=1)
    assert len(worker.run_calls) == 1
    assert worker.run_calls[0]["retention_days"] == 180
    assert worker.audit_results == [result]


def test_concurrent_lock_holder_is_audited_as_skip_without_retry_storm():
    now = datetime(2026, 7, 11, 3, 0, tzinfo=UTC)
    worker = FakeWorker(RetentionExecution(status="concurrent_skip", deleted=0))
    scheduler = DiagnosticsRetentionScheduler(worker, clock=FakeClock(now))

    result = asyncio.run(scheduler.run_once())

    assert result.status == "concurrent_skip"
    assert result.deleted == 0
    assert result.next_run_at == now + timedelta(days=1)
    assert len(worker.run_calls) == 1
    assert worker.audit_results == [result]


def test_failure_uses_bounded_retry_schedule_and_never_emits_exception_secret():
    now = datetime(2026, 7, 11, 3, 0, tzinfo=UTC)
    worker = FakeWorker(error=RuntimeError("postgresql://user:secret@db/private"))
    policy = RetentionPolicy(
        retry_seconds=300,
        max_run_seconds=20,
        statement_timeout_ms=15_000,
    )
    scheduler = DiagnosticsRetentionScheduler(worker, policy=policy, clock=FakeClock(now))

    result = asyncio.run(scheduler.run_once())
    public_output = json.dumps(result.to_public_dict(), sort_keys=True)

    assert result.status == "failed"
    assert result.error_code == "retention_execution_failed"
    assert result.next_run_at == now + timedelta(seconds=300)
    assert "secret" not in public_output
    assert "postgresql" not in public_output
    assert worker.audit_results == [result]


def test_fake_process_clock_waits_retry_delay_then_runs_next_due_tick():
    now = datetime(2026, 7, 11, 3, 0, tzinfo=UTC)
    clock = FakeClock(now)
    worker = SequenceWorker(
        [
            RuntimeError("temporary database failure"),
            RetentionExecution(status="succeeded", deleted=2),
        ]
    )
    scheduler = DiagnosticsRetentionScheduler(worker, clock=clock)

    results = asyncio.run(scheduler.run_cycles(max_cycles=2))

    assert [result.status for result in results] == ["failed", "succeeded"]
    assert clock.sleeps == [300.0]
    assert len(worker.run_calls) == 2
    assert len(worker.audit_results) == 2


def test_cli_default_is_no_open_dry_run_and_output_is_sanitized(capsys):
    secret_dsn = "postgresql://user:secret@db/private"

    exit_code = main([], environ={"PHASE9_SHADOW_DB_DSN": secret_dsn})

    assert exit_code == EXIT_OK
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload == {
        "status": "dry_run_no_open",
        "apply": False,
        "retention_days": 180,
    }
    assert "secret" not in output
    assert "postgresql" not in output


def test_cli_returns_actionable_migration_failure_and_production_guard(capsys):
    migration_worker = FakeWorker(RetentionExecution(status="migration_not_ready", deleted=0))

    migration_exit = main(
        ["--apply"], worker=migration_worker, clock=FakeClock(datetime(2026, 7, 11, tzinfo=UTC))
    )
    production_exit = main(
        ["--apply", "--target", "prod"],
        worker=FakeWorker(RetentionExecution(status="succeeded", deleted=0)),
        clock=FakeClock(datetime(2026, 7, 11, tzinfo=UTC)),
    )

    assert migration_exit == EXIT_MIGRATION_NOT_READY
    assert production_exit == EXIT_CONFIG
    outputs = capsys.readouterr().out.strip().splitlines()
    assert json.loads(outputs[0])["error_code"] == "migration_not_ready"
    assert json.loads(outputs[1])["error_code"] == "production_confirmation_required"


def test_migration_not_ready_exit_survives_unavailable_audit_table(capsys):
    worker = AuditFailWorker(RetentionExecution(status="migration_not_ready", deleted=0))

    exit_code = main(
        ["--apply"],
        worker=worker,
        clock=FakeClock(datetime(2026, 7, 11, tzinfo=UTC)),
    )

    assert exit_code == EXIT_MIGRATION_NOT_READY
    assert json.loads(capsys.readouterr().out)["error_code"] == "migration_not_ready"


def test_cli_failure_exit_and_output_do_not_include_worker_exception(capsys):
    worker = FakeWorker(error=RuntimeError("password=secret-value"))

    exit_code = main(
        ["--apply"],
        worker=worker,
        clock=FakeClock(datetime(2026, 7, 11, tzinfo=UTC)),
    )

    assert exit_code == EXIT_RUN_FAILED
    output = capsys.readouterr().out
    assert json.loads(output)["error_code"] == "retention_execution_failed"
    assert "secret-value" not in output
    assert "password=" not in output


def test_production_compose_contains_bounded_daily_180_day_retention_worker():
    path = Path("business_api/docker-compose.snippet.yml")
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    service = payload["services"]["diagnostics_retention"]

    assert service["command"][:3] == [
        "python",
        "-m",
        "business_api.diagnostics_retention_scheduler",
    ]
    assert "--loop" in service["command"]
    target_index = service["command"].index("--target")
    interval_index = service["command"].index("--interval-seconds")
    assert service["command"][target_index + 1] == "prod"
    assert service["command"][interval_index + 1] == "86400"
    assert "--i-understand-production" in service["command"]
    assert service["environment"]["PHASE9_PROD_DB_DSN"] == "${BUSINESS_DB_DSN}"
    assert service["deploy"]["resources"]["limits"]["memory"] == "256M"
    assert service["restart"] == "unless-stopped"

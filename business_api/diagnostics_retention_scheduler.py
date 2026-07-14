"""Bounded scheduler for the Postgres diagnostics retention contract."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

RETENTION_DAYS = 180
ADVISORY_LOCK_KEY = 4_328_733_210_180
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_MIGRATION_NOT_READY = 3
EXIT_RUN_FAILED = 4
TARGET_DSN_ENV = {
    "shadow": "PHASE9_SHADOW_DB_DSN",
    "staging": "PHASE9_STAGING_DB_DSN",
    "prod": "PHASE9_PROD_DB_DSN",
}


class SchedulerClock(Protocol):
    def now(self) -> datetime: ...

    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class RetentionWorker(Protocol):
    async def run_locked(self, **kwargs: Any) -> RetentionExecution: ...

    async def record_scheduler_result(self, result: RetentionRunResult) -> None: ...


@dataclass(frozen=True)
class RetentionPolicy:
    retention_days: int = RETENTION_DAYS
    interval_seconds: int = 86_400
    retry_seconds: int = 300
    max_run_seconds: int = 60
    statement_timeout_ms: int = 55_000
    advisory_lock_key: int = ADVISORY_LOCK_KEY

    def __post_init__(self) -> None:
        if self.retention_days != RETENTION_DAYS:
            raise ValueError("migration 021 retention boundary is fixed at 180 days")
        if not 300 <= self.interval_seconds <= 604_800:
            raise ValueError("interval_seconds must be between 300 and 604800")
        if not 30 <= self.retry_seconds <= 3_600:
            raise ValueError("retry_seconds must be between 30 and 3600")
        if not 5 <= self.max_run_seconds <= 300:
            raise ValueError("max_run_seconds must be between 5 and 300")
        if not 1_000 <= self.statement_timeout_ms < self.max_run_seconds * 1_000:
            raise ValueError("statement_timeout_ms must be positive and below the runner deadline")


@dataclass(frozen=True)
class RetentionExecution:
    status: str
    deleted: int = 0


@dataclass(frozen=True)
class RetentionRunResult:
    status: str
    deleted: int
    retention_days: int
    dry_run: bool
    started_at: datetime
    finished_at: datetime
    next_run_at: datetime
    error_code: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "deleted": self.deleted,
            "retention_days": self.retention_days,
            "dry_run": self.dry_run,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "next_run_at": self.next_run_at.isoformat(),
            "error_code": self.error_code,
        }


class DiagnosticsRetentionScheduler:
    def __init__(
        self,
        worker: RetentionWorker,
        *,
        policy: RetentionPolicy | None = None,
        clock: SchedulerClock | None = None,
    ) -> None:
        self._worker = worker
        self._policy = policy or RetentionPolicy()
        self._clock = clock or SystemClock()

    async def run_once(self, *, dry_run: bool = False) -> RetentionRunResult:
        started_at = self._clock.now()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._policy.max_run_seconds
        try:
            execution = await asyncio.wait_for(
                self._worker.run_locked(
                    now=started_at,
                    dry_run=dry_run,
                    retention_days=self._policy.retention_days,
                    advisory_lock_key=self._policy.advisory_lock_key,
                    statement_timeout_ms=self._policy.statement_timeout_ms,
                ),
                timeout=self._policy.max_run_seconds,
            )
            failed = execution.status in {"failed", "migration_not_ready"}
            result = RetentionRunResult(
                status=execution.status,
                deleted=max(0, int(execution.deleted)),
                retention_days=self._policy.retention_days,
                dry_run=dry_run,
                started_at=started_at,
                finished_at=self._clock.now(),
                next_run_at=started_at
                + timedelta(
                    seconds=(
                        self._policy.retry_seconds if failed else self._policy.interval_seconds
                    )
                ),
                error_code=("migration_not_ready" if execution.status == "migration_not_ready" else ""),
            )
        except Exception:
            result = RetentionRunResult(
                status="failed",
                deleted=0,
                retention_days=self._policy.retention_days,
                dry_run=dry_run,
                started_at=started_at,
                finished_at=self._clock.now(),
                next_run_at=started_at + timedelta(seconds=self._policy.retry_seconds),
                error_code="retention_execution_failed",
            )
        try:
            remaining = max(0.001, deadline - loop.time())
            await asyncio.wait_for(
                self._worker.record_scheduler_result(result),
                timeout=remaining,
            )
        except Exception:
            if result.status != "migration_not_ready":
                result = replace(
                    result,
                    status="failed",
                    error_code="retention_audit_failed",
                    next_run_at=started_at + timedelta(seconds=self._policy.retry_seconds),
                )
        return result

    async def run_forever(self) -> None:
        while True:
            result = await self.run_once()
            _emit(result.to_public_dict())
            delay = max(0.0, (result.next_run_at - self._clock.now()).total_seconds())
            await self._clock.sleep(delay)

    async def run_cycles(self, *, max_cycles: int) -> tuple[RetentionRunResult, ...]:
        if max_cycles < 1:
            raise ValueError("max_cycles must be positive")
        results: list[RetentionRunResult] = []
        for index in range(max_cycles):
            result = await self.run_once()
            results.append(result)
            if index + 1 < max_cycles:
                delay = max(
                    0.0,
                    (result.next_run_at - self._clock.now()).total_seconds(),
                )
                await self._clock.sleep(delay)
        return tuple(results)


def _build_worker(dsn: str) -> RetentionWorker:
    from .postgres_diagnostics_store import DiagnosticsRetentionWorker
    from .postgres_pool import AsyncPostgresPool

    pool = AsyncPostgresPool(
        dsn,
        min_size=1,
        max_size=2,
        timeout_seconds=5,
        name="costflow-diagnostics-retention",
    )
    return DiagnosticsRetentionWorker(pool.acquire)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _exit_code(result: RetentionRunResult) -> int:
    if result.status == "migration_not_ready":
        return EXIT_MIGRATION_NOT_READY
    if result.status == "failed":
        return EXIT_RUN_FAILED
    return EXIT_OK


def main(
    argv: list[str] | None = None,
    *,
    worker: RetentionWorker | None = None,
    clock: SchedulerClock | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--target", choices=tuple(TARGET_DSN_ENV), default="shadow")
    parser.add_argument("--i-understand-production", action="store_true")
    parser.add_argument("--interval-seconds", type=int, default=86_400)
    parser.add_argument("--retry-seconds", type=int, default=300)
    parser.add_argument("--max-run-seconds", type=int, default=60)
    parser.add_argument("--statement-timeout-ms", type=int, default=55_000)
    args = parser.parse_args(argv)

    if not args.apply:
        _emit(
            {
                "status": "dry_run_no_open",
                "apply": False,
                "retention_days": RETENTION_DAYS,
            }
        )
        return EXIT_OK
    if args.target == "prod" and not args.i_understand_production:
        _emit({"status": "blocked", "error_code": "production_confirmation_required"})
        return EXIT_CONFIG
    try:
        policy = RetentionPolicy(
            interval_seconds=args.interval_seconds,
            retry_seconds=args.retry_seconds,
            max_run_seconds=args.max_run_seconds,
            statement_timeout_ms=args.statement_timeout_ms,
        )
    except ValueError:
        _emit({"status": "blocked", "error_code": "invalid_scheduler_policy"})
        return EXIT_CONFIG
    if worker is None:
        values = os.environ if environ is None else environ
        dsn = str(values.get(TARGET_DSN_ENV[args.target]) or "").strip()
        if not dsn:
            _emit({"status": "blocked", "error_code": "target_dsn_missing"})
            return EXIT_CONFIG
        worker = _build_worker(dsn)
    scheduler = DiagnosticsRetentionScheduler(worker, policy=policy, clock=clock)
    if args.loop:
        asyncio.run(scheduler.run_forever())
        return EXIT_OK
    result = asyncio.run(scheduler.run_once())
    _emit(result.to_public_dict())
    return _exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())

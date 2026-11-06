"""Durable cancellation and real-stage progress for PostgreSQL compute jobs."""

from __future__ import annotations

from collections.abc import Sequence
from contextvars import ContextVar, Token
from time import monotonic
from typing import Any, Protocol


class ComputeJobCancelled(Exception):
    """Raised at a safe handler boundary after a durable cancel request."""


class JobRuntimeControl(Protocol):
    async def checkpoint(
        self,
        job: dict[str, Any],
        *,
        stage: str,
        current: int,
        total: int,
    ) -> bool: ...

    async def observe_cancellation(self, job: dict[str, Any]) -> bool: ...

    async def finalize_cancelled(self, job: dict[str, Any]) -> None: ...


_RUNTIME_CONTROL: ContextVar[JobRuntimeControl | None] = ContextVar(
    "costflow_job_runtime_control",
    default=None,
)


def bind_job_runtime_control(control: JobRuntimeControl | None) -> Token:
    """Bind control to the current orchestrator task without polluting job payloads."""
    return _RUNTIME_CONTROL.set(control)


def reset_job_runtime_control(token: Token) -> None:
    _RUNTIME_CONTROL.reset(token)


async def checkpoint_job(
    job: dict[str, Any],
    *,
    stage: str,
    current: int,
    total: int,
) -> None:
    """Persist a real handler boundary and fail closed if cancellation was requested."""
    control = _RUNTIME_CONTROL.get()
    if control is None:
        return
    cancelled = await control.checkpoint(
        job,
        stage=str(stage or "running").strip() or "running",
        current=max(0, int(current)),
        total=max(1, int(total)),
    )
    if cancelled:
        raise ComputeJobCancelled("compute job cancellation requested")


async def finalize_expired_cancellations(
    cur: Any,
    *,
    target_job_ids: Sequence[str] = (),
) -> None:
    """Finish abandoned cancel requests in the caller's transaction.

    A renewed or unknown lease still belongs to its worker. Skip locked rows
    rather than waiting for a concurrent heartbeat or terminal publication.
    Cancellation requests, audit identity and existing errors remain intact.
    """
    clean_targets = tuple(str(job_id or "").strip() for job_id in target_job_ids)
    target_clause = "and job_id=any(%s::text[])" if clean_targets else ""
    params: tuple[Any, ...] = (list(clean_targets),) if clean_targets else ()
    await cur.execute(
        f"""
        with expired as (
          select job_id from business_compute_jobs
          where cancel_requested_at is not null
            and status in ('leased','running')
            and lease_expires_at<=clock_timestamp()
            {target_clause}
          for update skip locked
        )
        update business_compute_jobs job
        set status='cancelled',cancelled_at=clock_timestamp(),finished_at=clock_timestamp(),
            progress_stage='cancelled',progress_updated_at=clock_timestamp(),
            lease_owner=null,lease_token=null,lease_expires_at=null,
            heartbeat_at=clock_timestamp()
        from expired
        where job.job_id=expired.job_id and job.cancel_requested_at is not null
          and job.status in ('leased','running')
          and job.lease_expires_at<=clock_timestamp()
        """,
        params,
    )


class PostgresJobRuntimeControl:
    """Use a separate pooled connection so control writes never join domain output."""

    def __init__(self, pool: Any, *, lease_seconds: int = 60) -> None:
        self._pool = pool
        self._lease_seconds = max(1, int(lease_seconds))
        self._cancel_requested_jobs: set[tuple[str, str]] = set()
        self._finalized_jobs: set[tuple[str, str]] = set()
        self._renew_after: dict[tuple[str, str], float] = {}

    @staticmethod
    def _identity(job: dict[str, Any]) -> tuple[str, str]:
        return (
            str(job.get("job_id") or ""),
            str(job.get("lease_token") or ""),
        )

    async def checkpoint(
        self,
        job: dict[str, Any],
        *,
        stage: str,
        current: int,
        total: int,
    ) -> bool:
        identity = self._identity(job)
        if identity in self._cancel_requested_jobs or identity in self._finalized_jobs:
            return True
        renewal_started = monotonic()
        connection = await self._pool.acquire()
        async with connection as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    update business_compute_jobs
                    set progress_stage=%s, progress_current=%s, progress_total=%s,
                        progress_updated_at=now(), heartbeat_at=now(),
                        lease_expires_at=now() + (%s * interval '1 second')
                    where job_id=%s and status in ('leased','running') and lease_token=%s
                    returning cancel_requested_at
                    """,
                    (
                        stage,
                        max(0, int(current)),
                        max(1, int(total)),
                        self._lease_seconds,
                        str(job.get("job_id") or ""),
                        str(job.get("lease_token") or ""),
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        if row is None:
            raise RuntimeError("compute job lease was lost before progress checkpoint")
        self._renew_after[identity] = renewal_started + self._lease_seconds / 3
        cancelled = row.get("cancel_requested_at") is not None
        if cancelled:
            self._cancel_requested_jobs.add(identity)
        return cancelled

    async def observe_cancellation(self, job: dict[str, Any]) -> bool:
        """Observe a request without publishing terminal state before rollback."""
        identity = self._identity(job)
        if identity in self._cancel_requested_jobs or identity in self._finalized_jobs:
            return True
        renewal_started = monotonic()
        renew = renewal_started >= self._renew_after.get(identity, 0)
        connection = await self._pool.acquire()
        async with connection as conn:
            async with conn.cursor() as cur:
                if renew:
                    await cur.execute(
                        """
                        update business_compute_jobs
                        set heartbeat_at=now(),
                            lease_expires_at=now() + (%s * interval '1 second')
                        where job_id=%s and status in ('leased','running')
                          and lease_token=%s
                        returning status,cancel_requested_at,lease_token
                        """,
                        (self._lease_seconds, *identity),
                    )
                else:
                    # Cancellation and lease ownership are read on every tick;
                    # only the physical renewal is spaced within the lease.
                    await cur.execute(
                        "select status,cancel_requested_at,lease_token from business_compute_jobs "
                        "where job_id=%s and status in ('leased','running') and lease_token=%s",
                        identity,
                    )
                current = await cur.fetchone()
            await conn.commit()
        if current is not None and current.get("cancel_requested_at") is not None:
            self._cancel_requested_jobs.add(identity)
            return True
        if (
            current is not None
            and current.get("status") in {"leased", "running"}
            and str(current.get("lease_token") or "") == identity[1]
            and current.get("cancel_requested_at") is None
        ):
            if renew:
                self._renew_after[identity] = renewal_started + self._lease_seconds / 3
            return False
        raise RuntimeError("compute job lease was lost while observing cancellation")

    async def finalize_cancelled(self, job: dict[str, Any]) -> None:
        identity = self._identity(job)
        if identity in self._finalized_jobs:
            return
        connection = await self._pool.acquire()
        async with connection as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    update business_compute_jobs
                    set status='cancelled', cancelled_at=now(), finished_at=now(),
                        progress_stage='cancelled', progress_updated_at=now(),
                        lease_owner=null, lease_token=null, lease_expires_at=null,
                        heartbeat_at=now(), last_error=null
                    where job_id=%s and status in ('leased','running')
                      and lease_token=%s and cancel_requested_at is not null
                    """,
                    identity,
                )
                updated = cur.rowcount
            await conn.commit()
        if updated != 1:
            raise RuntimeError("compute job cancellation could not be finalized")
        self._cancel_requested_jobs.add(identity)
        self._finalized_jobs.add(identity)

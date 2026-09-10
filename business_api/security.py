"""Security helpers for the CostFlow business API."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class LockoutDecision:
    locked: bool
    retry_after_seconds: int = 0
    failure_count: int | None = None
    remaining_attempts: int | None = None

    def login_status(self):
        return {key: value for key, value in {
            "failure_count": self.failure_count, "remaining_attempts": self.remaining_attempts,
            "retry_after_seconds": self.retry_after_seconds,
        }.items() if value is not None}


@dataclass
class _LoginBucket:
    failure_count: int = 0
    window_started_at: float = 0.0
    lock_until: float = 0.0
    lock_count: int = 0


class LoginLockoutStore:
    """In-memory username/IP login failure lockout state."""

    def __init__(
        self,
        *,
        failure_limit: int,
        lockout_seconds: int,
        escalation_seconds: int,
        escalation_after_locks: int,
        window_seconds: int,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._failure_limit = max(1, int(failure_limit))
        self._lockout_seconds = max(1, int(lockout_seconds))
        self._escalation_seconds = max(self._lockout_seconds, int(escalation_seconds))
        self._escalation_after_locks = max(1, int(escalation_after_locks))
        self._window_seconds = max(1, int(window_seconds))
        self._clock = clock or time.monotonic
        self._buckets: dict[str, _LoginBucket] = {}

    def check(self, *, username: str, ip_address: str) -> LockoutDecision:
        now = self._clock()
        retry_after = max(
            (
                max(0, int(bucket.lock_until - now))
                for key, bucket in self._buckets.items()
                if key in self._keys(username=username, ip_address=ip_address)
                and bucket.lock_until > now
            ),
            default=0,
        )
        return LockoutDecision(retry_after > 0, retry_after,
                               self._failure_limit if retry_after else None, 0 if retry_after else None)

    def record_failure(self, *, username: str, ip_address: str) -> LockoutDecision:
        now = self._clock()
        decisions: list[LockoutDecision] = []
        for key in self._keys(username=username, ip_address=ip_address):
            bucket = self._buckets.setdefault(key, _LoginBucket())
            decisions.append(self._record_bucket_failure(bucket, now=now))
        retry_after = max((decision.retry_after_seconds for decision in decisions), default=0)
        failures = max((decision.failure_count or 0 for decision in decisions), default=0)
        return LockoutDecision(retry_after > 0, retry_after, failures, max(0, self._failure_limit - failures))

    def record_success(self, *, username: str, ip_address: str) -> None:
        for key in self._keys(username=username, ip_address=ip_address):
            self._buckets.pop(key, None)

    def _record_bucket_failure(self, bucket: _LoginBucket, *, now: float) -> LockoutDecision:
        if bucket.lock_until > now:
            return LockoutDecision(True, int(bucket.lock_until - now), self._failure_limit, 0)
        if bucket.window_started_at <= 0 or now - bucket.window_started_at > self._window_seconds:
            bucket.window_started_at = now
            bucket.failure_count = 0
        bucket.failure_count += 1
        if bucket.failure_count < self._failure_limit:
            return LockoutDecision(False, 0, bucket.failure_count, self._failure_limit - bucket.failure_count)
        bucket.failure_count = 0
        bucket.window_started_at = now
        bucket.lock_count += 1
        duration = (
            self._escalation_seconds
            if bucket.lock_count >= self._escalation_after_locks
            else self._lockout_seconds
        )
        bucket.lock_until = now + duration
        return LockoutDecision(True, int(duration), self._failure_limit, 0)

    @staticmethod
    def _keys(*, username: str, ip_address: str) -> tuple[str, ...]:
        normalized_user = str(username or "").strip().lower()
        normalized_ip = str(ip_address or "").strip()
        keys: list[str] = []
        if normalized_user:
            keys.append(f"user:{normalized_user}")
        if normalized_ip:
            keys.append(f"ip:{normalized_ip}")
        return tuple(keys or ("anonymous",))

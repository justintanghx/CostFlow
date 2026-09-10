"""Durable login, forced-password-change, and session-security state."""

from __future__ import annotations

from dataclasses import dataclass, field

from .postgres_pool import AsyncPostgresPool
from .security import LockoutDecision, LoginLockoutStore


class AccountSecurityStore:
    async def check_lock(self, *, username: str, ip_address: str) -> LockoutDecision:
        raise NotImplementedError

    async def record_failure(self, *, username: str, ip_address: str) -> LockoutDecision:
        raise NotImplementedError

    async def record_success(self, *, username: str, ip_address: str) -> None:
        raise NotImplementedError

    async def requires_password_change(self, *, user_id: str, token_flag: bool) -> bool:
        raise NotImplementedError

    async def begin_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        token_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> bool:
        """Enter fail-closed state and return the force flag to restore on rejection."""
        raise NotImplementedError

    async def abort_password_change(
        self,
        *,
        user_id: str,
        restore_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        """Restore a known pre-write state after the authority rejected the write."""
        raise NotImplementedError

    async def complete_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        raise NotImplementedError


@dataclass
class InMemoryAccountSecurityStore(AccountSecurityStore):
    lockout: LoginLockoutStore

    async def check_lock(self, *, username: str, ip_address: str) -> LockoutDecision:
        return self.lockout.check(username=username, ip_address=ip_address)

    async def record_failure(self, *, username: str, ip_address: str) -> LockoutDecision:
        return self.lockout.record_failure(username=username, ip_address=ip_address)

    async def record_success(self, *, username: str, ip_address: str) -> None:
        self.lockout.record_success(username=username, ip_address=ip_address)

    async def requires_password_change(self, *, user_id: str, token_flag: bool) -> bool:
        del user_id
        return token_flag

    async def begin_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        token_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> bool:
        del user_id, current_session_id, operation_id, diagnostics_id
        return bool(token_force_password_change)

    async def abort_password_change(
        self,
        *,
        user_id: str,
        restore_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        del user_id, restore_force_password_change, operation_id, diagnostics_id

    async def complete_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        del user_id, current_session_id, operation_id, diagnostics_id


@dataclass(frozen=True)
class PostgresAccountSecurityStore(AccountSecurityStore):
    dsn: str
    failure_limit: int
    lockout_seconds: int
    escalation_seconds: int
    escalation_after_locks: int
    window_seconds: int
    connection_pool: AsyncPostgresPool | None = None
    _pool: AsyncPostgresPool = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_pool", self.connection_pool or AsyncPostgresPool(self.dsn))

    async def check_lock(self, *, username: str, ip_address: str) -> LockoutDecision:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select greatest(0, ceil(extract(epoch from max(lock_until) - now())))::integer as retry_after
                    from business_login_lockouts
                    where (scope_type = 'username' and scope_key = %s)
                       or (scope_type = 'ip' and scope_key = %s)
                    """,
                    (_username(username), _ip(ip_address)),
                )
                row = await cur.fetchone()
        retry_after = int((row or {}).get("retry_after") or 0)
        return LockoutDecision(retry_after > 0, retry_after,
                               self.failure_limit if retry_after else None, 0 if retry_after else None)

    async def record_failure(self, *, username: str, ip_address: str) -> LockoutDecision:
        scopes = _scopes(username, ip_address)
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                retry_after = 0
                failures = 0
                for scope_type, scope_key in scopes:
                    await cur.execute(
                        """
                        insert into business_login_lockouts(scope_type, scope_key, window_started_at)
                        values (%s, %s, now())
                        on conflict(scope_type, scope_key) do nothing
                        """,
                        (scope_type, scope_key),
                    )
                    await cur.execute(
                        """
                        select failure_count, lock_count, lock_until, window_started_at
                        from business_login_lockouts
                        where scope_type = %s and scope_key = %s for update
                        """,
                        (scope_type, scope_key),
                    )
                    row = await cur.fetchone()
                    await cur.execute(
                        "select greatest(0, ceil(extract(epoch from %s - now())))::integer as retry_after",
                        (row["lock_until"],),
                    )
                    locked = await cur.fetchone()
                    if int((locked or {}).get("retry_after") or 0) > 0:
                        retry_after = max(retry_after, int(locked["retry_after"]))
                        failures = max(failures, self.failure_limit)
                        continue
                    await cur.execute(
                        """
                        update business_login_lockouts
                        set failure_count = case
                              when window_started_at < now() - (%s * interval '1 second') then 1
                              else failure_count + 1 end,
                            window_started_at = case
                              when window_started_at < now() - (%s * interval '1 second') then now()
                              else window_started_at end,
                            updated_at = now()
                        where scope_type = %s and scope_key = %s
                        returning failure_count, lock_count
                        """,
                        (self.window_seconds, self.window_seconds, scope_type, scope_key),
                    )
                    updated = await cur.fetchone()
                    failures = max(failures, min(self.failure_limit, int(updated["failure_count"])))
                    if int(updated["failure_count"]) >= self.failure_limit:
                        duration = (
                            self.escalation_seconds
                            if int(updated["lock_count"]) + 1 >= self.escalation_after_locks
                            else self.lockout_seconds
                        )
                        await cur.execute(
                            """
                            update business_login_lockouts
                            set failure_count = 0, lock_count = lock_count + 1,
                                lock_until = now() + (%s * interval '1 second'), updated_at = now()
                            where scope_type = %s and scope_key = %s
                            """,
                            (duration, scope_type, scope_key),
                        )
                        retry_after = max(retry_after, duration)
        return LockoutDecision(retry_after > 0, retry_after, failures, max(0, self.failure_limit - failures))

    async def record_success(self, *, username: str, ip_address: str) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                for scope_type, scope_key in _scopes(username, ip_address):
                    await cur.execute(
                        "delete from business_login_lockouts where scope_type = %s and scope_key = %s",
                        (scope_type, scope_key),
                    )

    async def requires_password_change(self, *, user_id: str, token_flag: bool) -> bool:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select force_password_change from business_user_security where user_id = %s",
                    (user_id,),
                )
                row = await cur.fetchone()
        return bool(token_flag or (row or {}).get("force_password_change"))

    async def begin_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        token_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> bool:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select force_password_change from business_user_security "
                    "where user_id = %s for update",
                    (user_id,),
                )
                row = await cur.fetchone()
                restore_force = bool(
                    token_force_password_change
                    or (row or {}).get("force_password_change")
                )
                await cur.execute(
                    """
                    insert into business_user_security(user_id, force_password_change, updated_at)
                    values (%s, true, now())
                    on conflict(user_id) do update
                    set force_password_change = true, updated_at = now()
                    """,
                    (user_id,),
                )
                await cur.execute(
                    """
                    update cloud_sessions set revoked_at = now()
                    where user_id = %s and session_id <> %s and revoked_at is null
                    """,
                    (user_id, current_session_id),
                )
                await cur.execute(
                    """
                    insert into business_auth_audit(user_id, event_type, operation_id, diagnostics_id)
                    values (%s, 'password_change_started', %s, %s)
                    """,
                    (user_id, operation_id, diagnostics_id),
                )
        return restore_force

    async def abort_password_change(
        self,
        *,
        user_id: str,
        restore_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    update business_user_security
                    set force_password_change = %s, updated_at = now()
                    where user_id = %s
                    """,
                    (restore_force_password_change, user_id),
                )
                await cur.execute(
                    """
                    insert into business_auth_audit(user_id, event_type, operation_id, diagnostics_id)
                    values (%s, 'password_change_rejected', %s, %s)
                    """,
                    (user_id, operation_id, diagnostics_id),
                )

    async def complete_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    insert into business_user_security(user_id, force_password_change, updated_at)
                    values (%s, false, now())
                    on conflict(user_id) do update set force_password_change = false, updated_at = now()
                    """,
                    (user_id,),
                )
                await cur.execute(
                    """
                    update cloud_sessions set revoked_at = now()
                    where user_id = %s and session_id <> %s and revoked_at is null
                    """,
                    (user_id, current_session_id),
                )
                await cur.execute(
                    """
                    insert into business_auth_audit(user_id, event_type, operation_id, diagnostics_id)
                    values (%s, 'password_changed', %s, %s)
                    """,
                    (user_id, operation_id, diagnostics_id),
                )


def _username(value: str) -> str:
    return str(value or "").strip().lower()


def _ip(value: str) -> str:
    return str(value or "").strip()


def _scopes(username: str, ip_address: str) -> tuple[tuple[str, str], ...]:
    scopes = tuple(
        (kind, value)
        for kind, value in (("username", _username(username)), ("ip", _ip(ip_address)))
        if value
    )
    return scopes or (("anonymous", "anonymous"),)

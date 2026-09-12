"""Active-session enforcement for business_api requests."""

from __future__ import annotations

from dataclasses import dataclass, field

from .models import UserContext
from .postgres_pool import AsyncPostgresPool


class SessionCheckError(Exception):
    """Raised when a request does not have a usable live session."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class SessionChecker:
    async def require_active(self, *, user: UserContext, session_id: str) -> None:
        raise NotImplementedError

    async def end_session(self, *, user: UserContext, session_id: str) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class NoopSessionChecker(SessionChecker):
    async def require_active(self, *, user: UserContext, session_id: str) -> None:
        return None

    async def end_session(self, *, user: UserContext, session_id: str) -> None:
        return None


@dataclass(frozen=True)
class PostgresSessionChecker(SessionChecker):
    dsn: str
    enabled: bool = True
    connection_pool: AsyncPostgresPool | None = None
    _pool: AsyncPostgresPool = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_pool", self.connection_pool or AsyncPostgresPool(self.dsn))

    async def require_active(self, *, user: UserContext, session_id: str) -> None:
        if not self.enabled:
            return None
        clean_session_id = str(session_id or "").strip()
        if not clean_session_id:
            raise SessionCheckError(
                "actor_session_id_required",
                "X-CostFlow-Actor-Session-Id is required",
            )
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select revoked_at
                    from cloud_sessions
                    where session_id = %s and user_id = %s
                    limit 1
                    """,
                    (clean_session_id, user.user_id),
                )
                row = await cur.fetchone()
        if row is None:
            raise SessionCheckError("session_unknown", "session is not active")
        if row.get("revoked_at"):
            raise SessionCheckError(
                "session_revoked",
                "session was revoked by an administrator",
            )

    async def end_session(self, *, user: UserContext, session_id: str) -> None:
        clean_session_id = str(session_id or "").strip()
        if not clean_session_id:
            raise SessionCheckError(
                "actor_session_id_required",
                "X-CostFlow-Actor-Session-Id is required",
            )
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    update cloud_sessions
                    set revoked_at = coalesce(revoked_at, now())
                    where session_id = %s and user_id = %s and revoked_at is null
                    """,
                    (clean_session_id, user.user_id),
                )
                if cur.rowcount != 1:
                    raise SessionCheckError("session_unknown", "session is not active")

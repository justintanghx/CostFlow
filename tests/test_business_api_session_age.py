from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from business_api.models import UserContext
from business_api.sessions import PostgresSessionChecker, SessionCheckError


class _Cursor:
    def __init__(self, row):
        self.row = row
        self.sql = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def execute(self, sql, params):
        self.sql = str(sql)
        self.params = params

    async def fetchone(self):
        return self.row


class _Connection:
    cursor_instance = None

    def __init__(self, row) -> None:
        self.row = row

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    def cursor(self):
        self.__class__.cursor_instance = _Cursor(self.row)
        return self.__class__.cursor_instance


class _Pool:
    def __init__(self, row) -> None:
        self.row = row

    def connection(self) -> _Connection:
        return _Connection(self.row)


def _run(coro):
    return asyncio.run(coro)


def _checker(row) -> PostgresSessionChecker:
    _Connection.cursor_instance = None
    return PostgresSessionChecker("postgresql://test", connection_pool=_Pool(row))


def test_postgres_session_checker_accepts_session_within_absolute_age() -> None:
    checker = _checker(
        {"revoked_at": None, "login_at": datetime.now(UTC) - timedelta(days=6)},
    )

    _run(
        checker.require_active(
            user=UserContext(user_id="user-1"),
            session_id="session-1",
        )
    )

    assert "revoked_at" in _Connection.cursor_instance.sql


def test_postgres_session_checker_accepts_active_session_over_seven_days() -> None:
    checker = _checker(
        {"revoked_at": None, "login_at": datetime.now(UTC) - timedelta(days=8)},
    )

    _run(
        checker.require_active(
            user=UserContext(user_id="user-1"),
            session_id="session-1",
        )
    )


def test_old_revoked_session_is_still_rejected() -> None:
    checker = _checker({"revoked_at": datetime.now(UTC), "login_at": "2000-01-01"})
    with pytest.raises(SessionCheckError, match="revoked"):
        _run(checker.require_active(user=UserContext(user_id="user-1"), session_id="session-1"))


def test_postgres_session_checker_keeps_session_unknown_stable() -> None:
    checker = _checker(None)

    with pytest.raises(SessionCheckError) as exc:
        _run(
            checker.require_active(
                user=UserContext(user_id="user-1"),
                session_id="missing-session",
            )
        )

    assert exc.value.code == "session_unknown"

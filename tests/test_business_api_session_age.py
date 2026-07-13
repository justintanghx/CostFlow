from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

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
    row = None
    cursor_instance = None

    @classmethod
    async def connect(cls, dsn, row_factory=None):
        del dsn, row_factory
        return cls()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    def cursor(self):
        self.__class__.cursor_instance = _Cursor(self.__class__.row)
        return self.__class__.cursor_instance


def _run(coro):
    return asyncio.run(coro)


def _install_fake_psycopg(monkeypatch, row) -> None:
    _Connection.row = row
    _Connection.cursor_instance = None
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(AsyncConnection=_Connection))
    monkeypatch.setitem(sys.modules, "psycopg.rows", SimpleNamespace(dict_row=object()))


def test_postgres_session_checker_accepts_session_within_absolute_age(monkeypatch) -> None:
    _install_fake_psycopg(
        monkeypatch,
        {"revoked_at": None, "login_at": datetime.now(UTC) - timedelta(days=6)},
    )

    _run(
        PostgresSessionChecker("postgresql://test").require_active(
            user=UserContext(user_id="user-1"),
            session_id="session-1",
        )
    )

    assert "login_at" in _Connection.cursor_instance.sql


def test_postgres_session_checker_rejects_session_over_seven_days(monkeypatch) -> None:
    _install_fake_psycopg(
        monkeypatch,
        {"revoked_at": None, "login_at": datetime.now(UTC) - timedelta(days=8)},
    )

    with pytest.raises(SessionCheckError) as exc:
        _run(
            PostgresSessionChecker("postgresql://test").require_active(
                user=UserContext(user_id="user-1"),
                session_id="session-1",
            )
        )

    assert exc.value.code == "session_expired"
    assert exc.value.message == "session exceeded the seven day absolute age limit"


def test_postgres_session_checker_keeps_session_unknown_stable(monkeypatch) -> None:
    _install_fake_psycopg(monkeypatch, None)

    with pytest.raises(SessionCheckError) as exc:
        _run(
            PostgresSessionChecker("postgresql://test").require_active(
                user=UserContext(user_id="user-1"),
                session_id="missing-session",
            )
        )

    assert exc.value.code == "session_unknown"

"""G2b login-security acceptance without external authentication services."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from business_api.account_security import AccountSecurityStore, InMemoryAccountSecurityStore
from business_api.app import _client_ip, create_app
from business_api.auth import AuthError
from business_api.config import Settings
from business_api.models import TokenResponse, UserContext
from business_api.security import LoginLockoutStore
from business_api.sessions import NoopSessionChecker


class ForcedAuth:
    def __init__(self) -> None:
        self.changed: list[tuple[str, str, str]] = []

    async def sign_in(self, username: str, password: str) -> TokenResponse:
        return TokenResponse(access_token="token", username=username)

    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(user_id="user-1", force_password_change=token == "forced")

    async def change_password(
        self,
        token: str,
        current_password: str,
        new_password: str,
    ) -> None:
        self.changed.append((token, current_password, new_password))


class RecordingSecurity(AccountSecurityStore):
    def __init__(self) -> None:
        self.completed: list[tuple[str, str, str, str]] = []

    async def check_lock(self, *, username: str, ip_address: str):
        return LoginLockoutStore(
            failure_limit=1,
            lockout_seconds=1,
            escalation_seconds=1,
            escalation_after_locks=1,
            window_seconds=1,
        ).check(username=username, ip_address=ip_address)

    async def record_failure(self, *, username: str, ip_address: str):
        return await self.check_lock(username=username, ip_address=ip_address)

    async def record_success(self, *, username: str, ip_address: str) -> None:
        del username, ip_address

    async def requires_password_change(self, *, user_id: str, token_flag: bool) -> bool:
        del user_id
        return token_flag

    async def complete_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        self.completed.append((user_id, current_session_id, operation_id, diagnostics_id))


def _app(
    security: AccountSecurityStore | None = None,
) -> tuple[TestClient, ForcedAuth, RecordingSecurity]:
    auth = ForcedAuth()
    store = security or RecordingSecurity()
    app = create_app(
        Settings(supabase_anon_key="test"),
        auth_backend=auth,
        session_checker=NoopSessionChecker(),
        account_security=store,
    )
    return TestClient(app), auth, store  # type: ignore[return-value]


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-CostFlow-Client-Version": "2.2.1",
        "X-CostFlow-Actor-Session-Id": "session-current",
    }


def test_forced_password_change_only_allows_password_change_and_logout() -> None:
    client, auth, store = _app()

    denied = client.get("/impact/manifest", headers=_headers("forced"))
    changed = client.post(
        "/auth/password",
        headers=_headers("forced"),
        json={
            "current_password": "current-password",
            "new_password": "Replacement1!",
        },
    )
    logout = client.post("/auth/logout", headers=_headers("forced"))

    assert denied.status_code == 403
    assert denied.json()["code"] == "password_change_required"
    assert changed.status_code == 200
    assert logout.status_code == 200
    assert auth.changed == [("forced", "current-password", "Replacement1!")]
    assert store.completed[0][:2] == ("user-1", "session-current")


def test_password_change_preserves_stable_mfa_error_code() -> None:
    class RejectingAuth(ForcedAuth):
        async def change_password(self, token, current_password, new_password) -> None:
            del token, current_password, new_password
            raise AuthError(
                "upstream provider text must never reach the desktop",
                code="mfa_aal2_required",
                status_code=403,
            )

    auth = RejectingAuth()
    app = create_app(
        Settings(supabase_anon_key="test"),
        auth_backend=auth,
        session_checker=NoopSessionChecker(),
        account_security=RecordingSecurity(),
    )
    response = TestClient(app).post(
        "/auth/password",
        headers=_headers("forced"),
        json={"current_password": "Current1!", "new_password": "Replacement1!"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_aal2_required"
    assert response.json()["message"] == "password change was rejected"
    assert "upstream" not in response.text


def test_untrusted_forwarded_header_uses_direct_client_address() -> None:
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/auth/login",
            "headers": [(b"x-forwarded-for", b"203.0.113.8")],
            "client": ("198.51.100.4", 80),
        }
    )
    assert _client_ip(request, Settings()) == "198.51.100.4"
    assert _client_ip(request, Settings(trusted_proxy_ips=("198.51.100.4",))) == "203.0.113.8"


def test_in_memory_lockout_concurrent_failures_lock_shared_subject() -> None:
    store = InMemoryAccountSecurityStore(
        LoginLockoutStore(
            failure_limit=3,
            lockout_seconds=60,
            escalation_seconds=60,
            escalation_after_locks=2,
            window_seconds=60,
        )
    )

    async def run() -> None:
        decisions = await asyncio.gather(
            *(store.record_failure(username="alice", ip_address="127.0.0.1") for _ in range(3))
        )
        assert any(decision.locked for decision in decisions)
        assert (await store.check_lock(username="alice", ip_address="127.0.0.1")).locked

    asyncio.run(run())


def test_production_rejects_in_memory_account_security_store() -> None:
    with pytest.raises(RuntimeError, match="PostgresAccountSecurityStore"):
        create_app(
            Settings(
                runtime_environment="production",
                business_db_dsn="postgresql://costflow_business@db/costflow",
            ),
            account_security=InMemoryAccountSecurityStore(
                LoginLockoutStore(
                    failure_limit=1,
                    lockout_seconds=1,
                    escalation_seconds=1,
                    escalation_after_locks=1,
                    window_seconds=1,
                )
            ),
        )


def test_auth_security_migration_catalog_has_durable_lockout_session_and_audit_state() -> None:
    migration = Path("business_api/sql/015_auth_security_state.sql").read_text(encoding="utf-8")
    for required in (
        "business_login_lockouts",
        "business_user_security",
        "business_auth_audit",
        "force_password_change",
        "costflow_business",
    ):
        assert required in migration


def test_production_readiness_requires_auth_security_migration() -> None:
    from business_api.app import _require_postgres_ready

    source = Path(_require_postgres_ready.__code__.co_filename).read_text(encoding="utf-8")
    for required in ("business_login_lockouts", "business_user_security", "business_auth_audit"):
        assert required in source

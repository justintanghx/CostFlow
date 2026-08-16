"""G2b login-security acceptance without external authentication services."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from business_api.account_security import AccountSecurityStore, InMemoryAccountSecurityStore
from business_api.app import _client_ip, create_app
from business_api.auth import AuthBackendUnavailable, AuthError, PasswordChangeAuthorization
from business_api.config import Settings
from business_api.models import TokenResponse, UserContext
from business_api.security import LoginLockoutStore
from business_api.sessions import NoopSessionChecker


class ForcedAuth:
    def __init__(self) -> None:
        self.changed: list[tuple[str, str, str]] = []
        self.verified: list[tuple[str, str, str]] = []

    async def sign_in(self, username: str, password: str) -> TokenResponse:
        return TokenResponse(access_token="token", username=username)

    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(user_id="user-1", force_password_change=token == "forced")

    async def verify_password_change(
        self,
        token: str,
        current_password: str,
        new_password: str,
    ) -> PasswordChangeAuthorization:
        self.verified.append((token, current_password, new_password))
        return PasswordChangeAuthorization(user_id="user-1", user_metadata={})

    async def apply_password_change(
        self,
        token: str,
        new_password: str,
        authorization: PasswordChangeAuthorization,
    ) -> None:
        assert authorization.user_id == "user-1"
        current_password = self.verified[-1][1]
        self.changed.append((token, current_password, new_password))


class RecordingSecurity(AccountSecurityStore):
    def __init__(self) -> None:
        self.begun: list[tuple[str, str, bool, str, str]] = []
        self.aborted: list[tuple[str, bool, str, str]] = []
        self.completed: list[tuple[str, str, str, str]] = []
        self.fail_complete = False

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

    async def begin_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        token_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> bool:
        self.begun.append(
            (
                user_id,
                current_session_id,
                token_force_password_change,
                operation_id,
                diagnostics_id,
            )
        )
        return bool(token_force_password_change)

    async def abort_password_change(
        self,
        *,
        user_id: str,
        restore_force_password_change: bool,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        self.aborted.append(
            (user_id, restore_force_password_change, operation_id, diagnostics_id)
        )

    async def complete_password_change(
        self,
        *,
        user_id: str,
        current_session_id: str,
        operation_id: str,
        diagnostics_id: str,
    ) -> None:
        if self.fail_complete:
            raise RuntimeError("security completion failed")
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
    assert auth.verified == [("forced", "current-password", "Replacement1!")]
    assert auth.changed == [("forced", "current-password", "Replacement1!")]
    assert store.begun[0][:3] == ("user-1", "session-current", True)
    assert store.completed[0][:2] == ("user-1", "session-current")


def test_password_change_preserves_stable_mfa_error_code() -> None:
    class RejectingAuth(ForcedAuth):
        async def verify_password_change(self, token, current_password, new_password):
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


def test_password_change_known_authority_rejection_restores_security_state() -> None:
    class RejectingApplyAuth(ForcedAuth):
        async def apply_password_change(self, token, new_password, authorization) -> None:
            del token, new_password, authorization
            raise AuthError("provider detail", code="current_password_invalid", status_code=400)

    auth = RejectingApplyAuth()
    store = RecordingSecurity()
    app = create_app(
        Settings(supabase_anon_key="test"),
        auth_backend=auth,
        session_checker=NoopSessionChecker(),
        account_security=store,
    )

    response = TestClient(app).post(
        "/auth/password",
        headers=_headers("forced"),
        json={"current_password": "Current1!", "new_password": "Replacement1!"},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "current_password_invalid"
    assert len(store.begun) == 1
    assert store.aborted[0][0:2] == ("user-1", True)
    assert store.completed == []


def test_password_change_ambiguous_authority_failure_stays_fail_closed() -> None:
    class UnavailableApplyAuth(ForcedAuth):
        async def apply_password_change(self, token, new_password, authorization) -> None:
            del token, new_password, authorization
            raise AuthBackendUnavailable("connection ended")

    auth = UnavailableApplyAuth()
    store = RecordingSecurity()
    app = create_app(
        Settings(supabase_anon_key="test"),
        auth_backend=auth,
        session_checker=NoopSessionChecker(),
        account_security=store,
    )

    response = TestClient(app).post(
        "/auth/password",
        headers=_headers("forced"),
        json={"current_password": "Current1!", "new_password": "Replacement1!"},
    )

    assert response.status_code == 503
    assert response.json()["code"] == "password_change_outcome_unknown"
    assert len(store.begun) == 1
    assert store.aborted == []
    assert store.completed == []


def test_password_change_reports_known_changed_when_security_completion_fails() -> None:
    store = RecordingSecurity()
    store.fail_complete = True
    client, auth, _ = _app(store)

    response = client.post(
        "/auth/password",
        headers=_headers("forced"),
        json={"current_password": "Current1!", "new_password": "Replacement1!"},
    )

    assert response.status_code == 503
    assert response.json()["code"] == "password_changed_security_pending"
    assert auth.changed == [("forced", "Current1!", "Replacement1!")]
    assert len(store.begun) == 1
    assert store.aborted == []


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

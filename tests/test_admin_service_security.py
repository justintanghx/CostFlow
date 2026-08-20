from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from admin_service.app import (
    _validate_recent_aal2,
    app,
    operator_break_glass_password,
    require_sensitive_admin,
    require_user,
    validate_password_policy,
)


def _jwt(**claims) -> str:
    def enc(payload: dict) -> str:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


def test_admin_service_docs_are_disabled_by_default() -> None:
    client = TestClient(app)

    docs = client.get("/docs")
    openapi = client.get("/openapi.json")

    assert docs.status_code == 404
    assert openapi.status_code == 404


def test_admin_service_public_account_requests_are_disabled_for_phase9a() -> None:
    client = TestClient(app)

    response = client.post(
        "/account-requests",
        json={"username": "newuser", "display_name": "New User"},
    )

    assert response.status_code == 404


def test_admin_service_password_policy_accepts_strong_password() -> None:
    validate_password_policy("alice", "S3cure!9")


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("alice", "short1!"),
        ("alice", "lowercase123"),
        ("alice", "alllowercase"),
        ("alice", "Alice2026!"),
        ("alice", "costflow123"),
    ],
)
def test_admin_service_password_policy_rejects_weak_passwords(
    username: str,
    password: str,
) -> None:
    with pytest.raises(HTTPException) as exc:
        validate_password_policy(username, password)

    assert exc.value.status_code == 400


def test_admin_service_sensitive_step_up_accepts_recent_aal2() -> None:
    token = _jwt(aal="aal2", iat=1000)

    _validate_recent_aal2(f"Bearer {token}", now=1200)


@pytest.mark.parametrize(
    ("claims", "now"),
    [
        ({"aal": "aal1", "iat": 1000}, 1200),
        ({"aal": "aal2", "iat": 1000}, 4000),
        ({"aal": "aal2"}, 1200),
    ],
)
def test_admin_service_sensitive_step_up_rejects_missing_stale_or_aal1(
    claims: dict,
    now: int,
) -> None:
    token = _jwt(**claims)

    with pytest.raises(HTTPException) as exc:
        _validate_recent_aal2(f"Bearer {token}", now=now)

    assert exc.value.status_code == 403


def test_admin_service_sensitive_write_routes_require_recent_mfa() -> None:
    routes = {
        (route.path, ",".join(sorted(route.methods or []))): route
        for route in app.routes
        if getattr(route, "path", "").startswith(("/admin/", "/account-requests", "/sessions"))
    }
    sensitive = [
        ("/admin/users", "POST"),
        ("/admin/users/{user_id}/password", "POST"),
        ("/admin/users/{user_id}/role", "POST"),
        ("/admin/users/{user_id}/active", "POST"),
        ("/admin/users/{user_id}/profile", "POST"),
        ("/admin/users/{user_id}/permission-profile", "POST"),
        ("/account-requests/{req_id}/approve", "POST"),
        ("/account-requests/{req_id}/reject", "POST"),
        ("/sessions/{session_id}/force-offline", "POST"),
    ]

    for path, method in sensitive:
        route = next(
            item
            for (route_path, methods), item in routes.items()
            if route_path == path and method in methods
        )
        dependency_calls = {dep.call for dep in route.dependant.dependencies}
        assert require_sensitive_admin in dependency_calls


class _RestResponse:
    def __init__(self, status_code: int, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


class _RevokedSessionRestClient:
    def __init__(self, *args, **kwargs) -> None:
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        return _RestResponse(
            200, [{"session_id": "sid-1", "revoked_at": "2026-07-08T00:00:00+00:00"}]
        )

    async def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        raise AssertionError("revoked sessions must not be heartbeated back online")


class _PatchRecordingRestClient:
    calls = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def patch(self, url, **kwargs):
        self.__class__.calls.append(("patch", url, kwargs))
        return _RestResponse(204, {})


class _HeartbeatRestClient:
    """PostgREST double for the public session-ready contract."""

    existing_payload = []

    def __init__(self, *args, **kwargs) -> None:
        self.get_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def get(self, url, **kwargs):
        self.get_count += 1
        if self.get_count == 1:
            return _RestResponse(200, list(self.existing_payload))
        return _RestResponse(200, [])

    async def post(self, url, **kwargs):
        return _RestResponse(201, {})


def test_session_heartbeat_rejects_revoked_session(monkeypatch) -> None:
    from admin_service import app as admin_app

    admin_app.app.dependency_overrides[require_user] = lambda: {
        "user_id": "user-1",
        "username": "alice",
    }
    monkeypatch.setattr(admin_app.httpx, "AsyncClient", _RevokedSessionRestClient)
    try:
        client = TestClient(app)
        response = client.post(
            "/sessions/heartbeat",
            json={
                "session_id": "sid-1",
                "device_name": "desktop",
                "machine_id": "machine-1",
                "app_version": "2.2.0",
            },
        )
    finally:
        admin_app.app.dependency_overrides.clear()

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "session_revoked"


def test_session_heartbeat_returns_explicit_active_ready_contract(monkeypatch) -> None:
    from admin_service import app as admin_app

    _HeartbeatRestClient.existing_payload = []
    admin_app.app.dependency_overrides[require_user] = lambda: {
        "user_id": "user-1",
        "username": "alice",
        "org_id": "local",
        "project_ids": ["project-1"],
    }
    monkeypatch.setattr(admin_app.httpx, "AsyncClient", _HeartbeatRestClient)
    try:
        response = TestClient(app).post(
            "/sessions/heartbeat",
            json={
                "session_id": "sid-ready",
                "device_name": "desktop",
                "machine_id": "machine-1",
                "app_version": "2.2.2",
            },
        )
    finally:
        admin_app.app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["active"] is True
    assert response.json()["user_id"] == "user-1"
    assert response.json()["org_id"] == "local"
    assert response.json()["project_ids"] == ["project-1"]


def test_session_heartbeat_rejects_absolute_age_over_seven_days(monkeypatch) -> None:
    from admin_service import app as admin_app

    _HeartbeatRestClient.existing_payload = [
        {
            "session_id": "sid-old",
            "revoked_at": None,
            "login_at": "2000-01-01T00:00:00+00:00",
        }
    ]
    admin_app.app.dependency_overrides[require_user] = lambda: {
        "user_id": "user-1",
        "username": "alice",
    }
    monkeypatch.setattr(admin_app.httpx, "AsyncClient", _HeartbeatRestClient)
    try:
        response = TestClient(app).post(
            "/sessions/heartbeat",
            json={
                "session_id": "sid-old",
                "device_name": "desktop",
                "machine_id": "machine-1",
                "app_version": "2.2.2",
            },
        )
    finally:
        admin_app.app.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["detail"] == {
        "code": "session_expired",
        "message": "session exceeded the seven day absolute age limit",
    }


def test_force_offline_revokes_session_instead_of_deleting(monkeypatch) -> None:
    from admin_service import app as admin_app

    _PatchRecordingRestClient.calls = []
    admin_app.app.dependency_overrides[require_sensitive_admin] = lambda: {
        "user_id": "admin-1",
        "username": "root",
    }
    monkeypatch.setattr(admin_app.httpx, "AsyncClient", _PatchRecordingRestClient)
    try:
        client = TestClient(app)
        response = client.post("/sessions/sid-1/force-offline")
    finally:
        admin_app.app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert len(_PatchRecordingRestClient.calls) == 1
    method, _url, kwargs = _PatchRecordingRestClient.calls[0]
    assert method == "patch"
    assert kwargs["params"] == {"session_id": "eq.sid-1"}
    payload = kwargs["json"]
    assert payload["revoked_at"]
    assert payload["revoked_by"] == "admin-1"
    assert payload["revoked_reason"] == "admin_force_offline"


class _OperatorRecoveryClient:
    calls = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def get(self, url, **kwargs):
        self.__class__.calls.append(("get", url, kwargs))
        return _RestResponse(
            200,
            {
                "users": [
                    {
                        "id": "admin-1",
                        "email": "justin@costflow.local",
                        "user_metadata": {"username": "justin", "display_name": "Justin"},
                        "app_metadata": {"role": "super_admin"},
                    }
                ]
            },
        )

    async def post(self, url, **kwargs):
        self.__class__.calls.append(("post", url, kwargs))
        return _RestResponse(201, {})

    async def patch(self, url, **kwargs):
        self.__class__.calls.append(("patch", url, kwargs))
        return _RestResponse(204, {})

    async def put(self, url, **kwargs):
        self.__class__.calls.append(("put", url, kwargs))
        return _RestResponse(200, {})


def test_operator_break_glass_is_local_only_audited_and_forces_next_change(monkeypatch) -> None:
    from admin_service import app as admin_app

    _OperatorRecoveryClient.calls = []
    monkeypatch.setattr(admin_app, "SERVICE_ROLE_KEY", "service-role-test")
    monkeypatch.setattr(admin_app.httpx, "AsyncClient", _OperatorRecoveryClient)

    result = asyncio.run(
        operator_break_glass_password(
            username="justin",
            temporary_password="TempPass1!",
            operator="windows-admin",
            reason="sole administrator recovery",
        )
    )

    assert result["ok"] is True
    assert "TempPass1!" not in json.dumps(result)
    put = next(call for call in _OperatorRecoveryClient.calls if call[0] == "put")
    assert put[2]["json"]["password"] == "TempPass1!"
    assert put[2]["json"]["user_metadata"]["force_password_change"] is True
    assert put[2]["json"]["user_metadata"]["break_glass_recovery"] is True
    patch = next(call for call in _OperatorRecoveryClient.calls if call[0] == "patch")
    assert patch[2]["json"]["revoked_reason"] == "operator_break_glass_password"
    audit_payloads = [
        call[2]["json"]
        for call in _OperatorRecoveryClient.calls
        if call[0] == "post"
        and ("business_diagnostics_events" in call[1] or "business_auth_audit" in call[1])
    ]
    assert len(audit_payloads) == 3
    assert "TempPass1!" not in json.dumps(audit_payloads)
    assert not any(
        getattr(route, "path", "") == "/operator/break-glass-password" for route in app.routes
    )


def test_session_revocation_sql_is_deployable() -> None:
    sql = Path("admin_service/session_revocation.sql").read_text(encoding="utf-8").lower()
    schema_sql = Path("admin_service/schema.sql").read_text(encoding="utf-8").lower()

    assert "alter table public.cloud_sessions" in sql
    assert "add column if not exists revoked_at timestamptz" in sql
    assert "add column if not exists revoked_by text not null default ''" in sql
    assert "add column if not exists revoked_reason text not null default ''" in sql
    assert "idx_cloud_sessions_revoked" in sql
    for contract_sql in (schema_sql, sql):
        assert "grant usage on schema public to service_role" in contract_sql
        assert (
            "grant all privileges on table public.cloud_sessions to service_role"
        ) in contract_sql
        assert (
            "revoke all privileges on table public.cloud_sessions from costflow_business"
        ) in contract_sql
        assert (
            "grant select (session_id, user_id, revoked_at, login_at) "
            "on table public.cloud_sessions to costflow_business"
        ) in contract_sql
        assert (
            "grant update (revoked_at) on table public.cloud_sessions to costflow_business"
        ) in contract_sql
        assert "costflow_business_session_select" in contract_sql
        assert "for select to costflow_business" in contract_sql
        assert "costflow_business_session_update" in contract_sql
        assert "for update to costflow_business" in contract_sql
        assert "grant insert" not in contract_sql
        assert "grant delete" not in contract_sql

from __future__ import annotations

import base64
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from admin_service.app import (
    _validate_recent_aal2,
    app,
    require_sensitive_admin,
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

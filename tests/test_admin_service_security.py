from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from admin_service.app import app, validate_password_policy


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

"""Temporary upstream authentication failures must not become token revocations."""

from __future__ import annotations

import asyncio
import importlib

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from business_api.app import _require_user
from business_api.auth import SupabaseAuthBackend
from business_api.config import Settings


@pytest.mark.parametrize("service", ["admin", "business"])
@pytest.mark.parametrize("upstream_status", [408, 425, 429, 502, 503, 401, 403])
def test_session_http_authority_distinguishes_retryable_upstream_from_rejection(
    monkeypatch, service, upstream_status,
):
    original_client = httpx.AsyncClient

    def respond(request):
        assert request.url.path.endswith("/user")
        return httpx.Response(upstream_status, json={"message": "upstream response"})

    def client_factory(**kwargs):
        return original_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    backend = None
    if service == "admin":
        admin = importlib.import_module("admin_service.app")
        monkeypatch.setattr(admin, "SERVICE_ROLE_KEY", "local-service-key")
        app = admin.app
        path = "/sessions/heartbeat"
    else:
        backend = SupabaseAuthBackend(Settings(supabase_anon_key="local-anon-key"))
        app = FastAPI()
        app.state.auth_backend = backend

        @app.post("/read", dependencies=[Depends(_require_user)])
        def read():
            pytest.fail("unverified upstream response must not reach the business handler")

        path = "/read"
    try:
        response = TestClient(app).post(
            path, headers={"Authorization": "Bearer local-token"}, json={"session_id": "local-session"},
        )
        transient = upstream_status not in {401, 403}
        assert response.status_code == (503 if transient else 401)
        assert response.json()["detail"]["code"] == (
            "auth_backend_unavailable" if transient else "invalid_token"
        )
    finally:
        if backend is not None:
            asyncio.run(backend.close())

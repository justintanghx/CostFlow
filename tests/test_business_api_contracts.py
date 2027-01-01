from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from business_api import create_app
from business_api.auth import AuthError, SupabaseAuthBackend
from business_api.config import Settings
from business_api.models import ComputeJobStartRequest, QueuedJob, TokenResponse, UserContext
from business_api.permissions import (
    PermissionRule,
    check_business_permission,
    mutation_action,
)
from business_api.repository import (
    ComputeJobNotFound,
    InMemoryBusinessRepository,
    StoredComputeJob,
)
from business_api.security import LoginLockoutStore
from business_api.sessions import SessionCheckError
from costflow.constants import SOURCE_SPEED_LARK
from costflow.db import MasterDataMirrorDAO, open_db
from costflow.integrations.source_ingestion import SOURCE_TO_EXPECTED_SHEETS


class FakeAuthBackend:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        if username == "bad" or password == "bad":
            from business_api.auth import AuthError

            raise AuthError("bad credentials")
        return TokenResponse(
            access_token=f"token-{username}",
            refresh_token="refresh",
            user_id=f"user-{username}",
            username=username,
            role="editor",
            display_name=f"Display {username}",
            project_ids=["project-1"],
            force_password_change=username == "legacy",
            password_policy_version="phase9a-strong-v1",
        )

    async def user_from_bearer(self, token: str) -> UserContext:
        if token == "admin-token":
            return UserContext(
                user_id="admin-1",
                role="admin",
                display_name="Admin",
                project_ids=["project-1"],
            )
        if token == "guest-token":
            return UserContext(
                user_id="guest-1",
                role="guest",
                display_name="Guest",
                project_ids=[],
            )
        if token != "valid-token":
            from business_api.auth import AuthError

            raise AuthError("invalid")
        return UserContext(
            user_id="user-1",
            role="editor",
            display_name="Tester",
            project_ids=["project-1"],
        )


class FakeSessionChecker:
    def __init__(self, *, revoked: bool = False) -> None:
        self.revoked = revoked
        self.calls: list[tuple[str, str]] = []

    async def require_active(self, *, user: UserContext, session_id: str) -> None:
        self.calls.append((user.user_id, session_id))
        if self.revoked:
            raise SessionCheckError("session_revoked", "session was revoked")


class _RecordingAuthHttpClient:
    instances = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.get_tokens = []
        self.post_calls = 0
        self.post_payloads = []
        self.put_calls = 0
        self.put_payloads = []
        self.user_factors = []
        self.closed = False
        self.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        await self.aclose()

    async def get(self, _url, *, headers):
        token = str(headers["Authorization"]).removeprefix("Bearer ")
        self.get_tokens.append(token)
        status_code = {"bad-401": 401, "bad-403": 403}.get(token, 200)
        payload = {
            "id": f"user-{token}",
            "email": "tester@costflow.local",
            "app_metadata": {
                "role": "editor",
                "org_id": "local",
                "project_ids": ["project-1"],
            },
            "user_metadata": {
                "display_name": token,
                "username": "tester",
                "break_glass_recovery": True,
            },
            "factors": list(self.user_factors),
        }
        return SimpleNamespace(status_code=status_code, json=lambda: payload)

    async def post(self, _url, *, headers, json):
        del headers
        self.post_calls += 1
        self.post_payloads.append(dict(json))
        payload = {
            "access_token": "signed-in-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
            "user": {
                "id": "user-login",
                "app_metadata": {
                    "role": "editor",
                    "org_id": "local",
                    "project_ids": ["project-1"],
                },
                "user_metadata": {"display_name": "Login"},
            },
        }
        return SimpleNamespace(status_code=200, json=lambda: payload)

    async def put(self, _url, *, headers, json):
        del headers
        self.put_calls += 1
        self.put_payloads.append(dict(json))
        return SimpleNamespace(status_code=200)

    async def aclose(self):
        self.closed = True


def test_supabase_auth_reuses_transport_without_caching_introspection(monkeypatch):
    _RecordingAuthHttpClient.instances = []
    monkeypatch.setattr(
        "business_api.auth.httpx.AsyncClient",
        _RecordingAuthHttpClient,
    )
    backend = SupabaseAuthBackend(_settings())

    async def exercise():
        await backend.user_from_bearer("token-1")
        await backend.user_from_bearer("token-1")
        await asyncio.gather(
            backend.user_from_bearer("token-2"),
            backend.user_from_bearer("token-2"),
        )
        for token in ("bad-401", "bad-403"):
            with pytest.raises(AuthError, match=f"token rejected \\({token[-3:]}\\)"):
                await backend.user_from_bearer(token)
        await backend.sign_in("tester", "password")
        await backend.change_password("token-1", "Current1!", "N3wPass!")
        await backend.close()

    asyncio.run(exercise())

    [client] = _RecordingAuthHttpClient.instances
    assert client.get_tokens == [
        "token-1",
        "token-1",
        "token-2",
        "token-2",
        "bad-401",
        "bad-403",
        "token-1",
    ]
    assert client.post_calls == 2
    assert client.post_payloads[-1] == {
        "email": "tester@costflow.local",
        "password": "Current1!",
    }
    assert client.put_calls == 1
    assert client.put_payloads == [
        {
            "password": "N3wPass!",
            "data": {
                "display_name": "token-1",
                "username": "tester",
                "force_password_change": False,
                "password_policy_version": "phase9a-strong-v1",
            },
        }
    ]
    assert client.closed is True


def test_supabase_password_change_requires_aal2_for_verified_mfa(monkeypatch):
    import base64
    import json

    _RecordingAuthHttpClient.instances = []
    monkeypatch.setattr("business_api.auth.httpx.AsyncClient", _RecordingAuthHttpClient)
    backend = SupabaseAuthBackend(_settings())
    backend._client.user_factors = [
        {"id": "factor-1", "factor_type": "totp", "status": "verified"}
    ]

    def token(aal: str) -> str:
        payload = base64.urlsafe_b64encode(json.dumps({"aal": aal}).encode()).decode().rstrip("=")
        return f"header.{payload}.signature"

    async def exercise():
        with pytest.raises(AuthError) as caught:
            await backend.change_password(token("aal1"), "Current1!", "N3wPass!")
        assert caught.value.code == "mfa_aal2_required"
        assert caught.value.status_code == 403
        await backend.change_password(token("aal2"), "Current1!", "N3wPass!")

    asyncio.run(exercise())

    client = backend._client
    assert client.post_calls == 2
    assert client.put_calls == 1


def test_business_api_shutdown_closes_owned_auth_transport(monkeypatch):
    _RecordingAuthHttpClient.instances = []
    monkeypatch.setattr(
        "business_api.auth.httpx.AsyncClient",
        _RecordingAuthHttpClient,
    )
    app = create_app(_settings())

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    [auth_client] = _RecordingAuthHttpClient.instances
    assert auth_client.closed is True


def test_mutation_queued_job_contract_preserves_live_worker_status() -> None:
    statuses = (
        "queued",
        "leased",
        "running",
        "succeeded",
        "failed",
        "dead",
        "done",
        "cancelled",
    )

    assert [
        QueuedJob(
            job_id=f"job-{status}",
            job_type="recalculate_project_rollups",
            status=status,
            cache_scopes=["project_cost_summary"],
        ).status
        for status in statuses
    ] == list(statuses)


def test_job_owner_can_cancel_queued_work_through_authenticated_api() -> None:
    client = _client()
    started = client.post(
        "/jobs",
        headers=_headers(),
        json={
            "job_type": "recalculate_project_rollups",
            "scope": {"project_id": "project-1"},
            "project_ids": ["project-1"],
            "idempotency_key": "cancel-api-job-1",
            "client_job_id": "cancel-api-client-job-1",
        },
    )
    assert started.status_code == 200

    cancelled = client.post(
        f"/jobs/{started.json()['job_id']}/cancel",
        headers=_headers(),
    )

    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["progress_stage"] == "cancelled"
    assert cancelled.json()["cancel_requested_at"]
    assert cancelled.json()["cancelled_at"]


def test_job_cancel_hides_same_scope_job_from_non_owner() -> None:
    repository = InMemoryBusinessRepository()
    owner = UserContext(user_id="owner-1", project_ids=["project-1"])
    other = UserContext(user_id="other-1", project_ids=["project-1"])
    started = asyncio.run(
        repository.queue_compute_job(
            ComputeJobStartRequest(
                job_type="recalculate_project_rollups",
                project_ids=["project-1"],
                idempotency_key="owner-only-cancel-1",
            ),
            user=owner,
            operation_id="op-owner",
            diagnostics_id="diag-owner",
        )
    )

    with pytest.raises(ComputeJobNotFound):
        asyncio.run(repository.cancel_compute_job(started.job_id, user=other))

    with pytest.raises(ComputeJobNotFound):
        asyncio.run(
            repository.cancel_compute_job(
                started.job_id,
                user=UserContext(user_id="owner-1", project_ids=["project-2"]),
            )
        )


def test_source_scoped_job_owner_can_poll_and_cancel_without_project_ids() -> None:
    repository = InMemoryBusinessRepository()
    owner = UserContext(user_id="source-owner", project_ids=[])
    repository.jobs.append(
        StoredComputeJob(
            job_id="source-job-1",
            audit_id="source-audit-1",
            operation_id="source-operation-1",
            diagnostics_id="source-diagnostics-1",
            job_type="fingerprint_source_rows",
            status="running",
            source_key="speed_lark",
            owner_user_id=owner.user_id,
        )
    )

    observed = asyncio.run(repository.get_compute_job("source-job-1", user=owner))
    listed = asyncio.run(repository.list_compute_jobs(user=owner))
    requested = asyncio.run(repository.cancel_compute_job("source-job-1", user=owner))

    assert observed.status == "running"
    assert [item.job_id for item in listed.items] == ["source-job-1"]
    assert requested.status == "running"
    assert requested.cancel_requested_at


def _client() -> TestClient:
    return TestClient(_app())


def _settings(**overrides):
    values = {
        "api_version": "0.1.0",
        "min_client_version": "2.2.0",
        "supabase_url": "http://kong:8000",
        "supabase_anon_key": "anon",
    }
    values.update(overrides)
    return Settings(**values)


def _app(**settings_overrides):
    settings = _settings(**settings_overrides)
    return create_app(settings, auth_backend=FakeAuthBackend())


def _app_with_session_checker(checker):
    return create_app(
        _settings(),
        auth_backend=FakeAuthBackend(),
        session_checker=checker,
    )


def _legacy_settings():
    return Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
    )


def _headers(version: str = "2.2.0") -> dict[str, str]:
    return {
        "Authorization": "Bearer valid-token",
        "X-CostFlow-Client-Version": version,
        "X-CostFlow-Operation-Id": "op-test",
        "X-CostFlow-Diagnostics-Id": "diag-test",
        "X-CostFlow-Actor-Session-Id": "actor-session-test",
    }


def _admin_headers(version: str = "2.2.0") -> dict[str, str]:
    return {
        "Authorization": "Bearer admin-token",
        "X-CostFlow-Client-Version": version,
        "X-CostFlow-Operation-Id": "op-test",
        "X-CostFlow-Diagnostics-Id": "diag-test",
        "X-CostFlow-Actor-Session-Id": "actor-session-admin",
    }


def test_business_api_health_and_version_are_public() -> None:
    client = _client()

    health = client.get("/health")
    version = client.get("/meta/version")

    assert health.status_code == 200
    assert health.json()["ok"] is True
    assert version.status_code == 200
    assert version.json()["min_client_version"] == "2.2.0"

    warm_started = threading.Event()
    release_warm = threading.Event()

    class BlockingWarmProvider:
        def open(self) -> None:
            return None

        def warm_flow_projection(self, *, event_sequence: int) -> None:
            assert event_sequence == 0
            warm_started.set()
            release_warm.wait(timeout=2.0)

        def close(self) -> None:
            return None

    warm_app = create_app(_settings(), read_model_provider=BlockingWarmProvider())
    startup_started = time.perf_counter()
    try:
        with TestClient(warm_app) as live_client:
            assert time.perf_counter() - startup_started < 1.0
            assert not warm_started.is_set()
            assert warm_app.state.flow_projection_warm_task is None
            assert live_client.get("/health").status_code == 200
            release_warm.set()
    finally:
        release_warm.set()


def test_business_api_docs_are_disabled_by_default() -> None:
    client = _client()

    docs = client.get("/docs")
    openapi = client.get("/openapi.json")

    assert docs.status_code == 404
    assert openapi.status_code == 404


def test_business_api_rejects_revoked_actor_session_for_reads() -> None:
    checker = FakeSessionChecker(revoked=True)
    client = TestClient(_app_with_session_checker(checker))

    response = client.get("/read-models/projects", headers=_headers())

    assert response.status_code == 401
    assert response.json()["code"] == "session_revoked"
    assert checker.calls == [("user-1", "actor-session-test")]


def test_business_api_docs_can_be_enabled_for_local_debug_only() -> None:
    client = TestClient(_app(enable_docs=True))

    docs = client.get("/docs")
    openapi = client.get("/openapi.json")

    assert docs.status_code == 200
    assert openapi.status_code == 200


@pytest.mark.parametrize("http_version", ["1.1", "2"])
def test_business_api_unhandled_errors_use_uniform_redacted_response(http_version) -> None:
    app = _app()

    @app.middleware("http")
    async def negotiated_protocol(request, call_next):
        request.scope["http_version"] = http_version
        return await call_next(request)

    @app.get("/phase9-test-unhandled-error")
    async def _phase9_test_unhandled_error():
        raise RuntimeError("SERVICE_ROLE_KEY leaked from C:\\secret\\internal.py")

    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/phase9-test-unhandled-error", headers=_headers())

    assert response.status_code == 500
    assert response.headers.get("connection") == ("close" if http_version == "1.1" else None)
    body = response.json()
    assert body["code"] == "internal_error"
    assert body["message"] == "internal server error"
    assert body["retryable"] is True
    assert body["operation_id"] == "op-test"
    assert body["diagnostics_id"] == "diag-test"
    leaked = json.dumps(body)
    assert "SERVICE_ROLE_KEY" not in leaked
    assert "C:\\secret" not in leaked
    assert "RuntimeError" not in leaked


def test_business_api_rejects_large_request_body_before_auth() -> None:
    client = TestClient(_app(max_request_body_bytes=64))

    response = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "x" * 256},
    )

    assert response.status_code == 413
    assert response.json()["code"] == "request_body_too_large"


def test_business_api_rejects_missing_or_old_client_version() -> None:
    client = _client()

    missing = client.get("/impact/manifest", headers={"Authorization": "Bearer valid-token"})
    old = client.get("/impact/manifest", headers=_headers("2.1.99"))

    assert missing.status_code == 426
    assert missing.json()["code"] == "client_version_required"
    assert old.status_code == 426
    assert old.json()["code"] == "client_version_unsupported"


def test_business_api_auth_me_and_request_ids() -> None:
    client = _client()

    response = client.get("/auth/me", headers=_headers())

    assert response.status_code == 200
    assert response.json()["user_id"] == "user-1"
    assert response.json()["org_id"] == "local"
    assert response.json()["project_ids"] == ["project-1"]
    assert response.headers["X-CostFlow-Operation-Id"] == "op-test"
    assert response.headers["X-CostFlow-Diagnostics-Id"] == "diag-test"


def test_business_api_login_uses_injected_auth_backend() -> None:
    client = _client()

    response = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "secret"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["access_token"] == "token-alice"
    assert body["user_id"] == "user-alice"
    assert body["username"] == "alice"
    assert body["role"] == "editor"
    assert body["org_id"] == "local"
    assert body["project_ids"] == ["project-1"]
    assert body["force_password_change"] is False
    assert body["password_policy_version"] == "phase9a-strong-v1"


def test_business_api_logout_records_auth_diagnostic() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    client = TestClient(app)

    response = client.post("/auth/logout", headers=_headers())

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    event = repo.diagnostics[0]
    assert event.component == "auth.login"
    assert event.context["outcome"] == "logout"


def test_business_api_login_failures_are_generic_and_temporarily_locked() -> None:
    client = TestClient(
        _app(
            login_failure_limit=2,
            login_lockout_seconds=900,
            login_lockout_escalation_seconds=3600,
        )
    )

    first = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "bad"},
    )
    second = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "bad"},
    )
    locked = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "secret"},
    )

    assert first.status_code == 401
    assert first.json()["message"] == "username or password is incorrect"
    assert first.json()["login_status"] == {"failure_count": 1, "remaining_attempts": 1, "retry_after_seconds": 0}
    assert second.status_code == 429
    assert second.json()["code"] == "login_temporarily_locked"
    assert second.headers["Retry-After"] == "900"
    assert second.json()["login_status"] == {"failure_count": 2, "remaining_attempts": 0, "retry_after_seconds": 900}
    assert locked.status_code == 429


def test_login_feedback_does_not_disclose_account_existence() -> None:
    responses = []
    for username, password in (("bad", "anything"), ("alice", "bad")):
        client = TestClient(_app(login_failure_limit=2))
        result = client.post(
            "/auth/login", headers={"X-CostFlow-Client-Version": "2.2.0"},
            json={"username": username, "password": password},
        )
        body = result.json()
        for identifier in ("operation_id", "diagnostics_id"):
            assert body.pop(identifier)
        responses.append((result.status_code, body))
    assert responses[0] == responses[1]


def test_login_backend_outage_does_not_count_as_incorrect_password() -> None:
    from business_api.auth import AuthBackendUnavailable

    class UnavailableBackend(FakeAuthBackend):
        async def sign_in(self, username, password):
            raise AuthBackendUnavailable("temporary test outage")

    app = _app(login_failure_limit=2)
    app.state.auth_backend = UnavailableBackend()
    client = TestClient(app)
    kwargs = {
        "headers": {"X-CostFlow-Client-Version": "2.2.0"},
        "json": {"username": "alice", "password": "bad"},
    }
    outage = client.post("/auth/login", **kwargs)
    assert outage.status_code == 503
    assert "login_status" not in outage.json()
    app.state.auth_backend = FakeAuthBackend()
    rejected = client.post("/auth/login", **kwargs)
    assert rejected.status_code == 401
    assert rejected.json()["login_status"]["failure_count"] == 1
    assert rejected.json()["login_status"]["remaining_attempts"] == 1


def test_business_api_login_lockout_escalates_repeated_failures() -> None:
    app = _app(
        login_failure_limit=1,
        login_lockout_seconds=900,
        login_lockout_escalation_seconds=3600,
        login_lockout_escalation_after_locks=2,
    )
    now = 1000.0
    app.state.login_lockout = LoginLockoutStore(
        failure_limit=1,
        lockout_seconds=900,
        escalation_seconds=3600,
        escalation_after_locks=2,
        window_seconds=900,
        clock=lambda: now,
    )
    client = TestClient(app)

    first = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "bad"},
    )
    now += 901
    second = client.post(
        "/auth/login",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
        json={"username": "alice", "password": "bad"},
    )

    assert first.status_code == 429
    assert first.headers["Retry-After"] == "900"
    assert second.status_code == 429
    assert second.headers["Retry-After"] == "3600"


def test_business_api_impact_manifest_and_mutation_dry_run() -> None:
    client = _client()

    manifest = client.get("/impact/manifest", headers=_headers())
    dry_run = client.post(
        "/mutations/validate",
        headers=_admin_headers(),
        json={
            "operation": "import",
            "entity_type": "source_rows",
            "base_revision": 12,
            "payload": {"source": "payment_lark"},
            "client_mutation_id": "client-1",
        },
    )

    assert manifest.status_code == 200
    assert any(rule["entity_type"] == "source_rows" for rule in manifest.json()["rules"])
    assert dry_run.status_code == 200
    body = dry_run.json()
    assert body["accepted"] is True
    assert body["queued"] is True
    assert "rebuild_split_rows" in body["impacted"]["compute_jobs"]


def test_business_api_unknown_mutation_requires_manual_review() -> None:
    client = _client()

    response = client.post(
        "/mutations/validate",
        headers=_admin_headers(),
        json={
            "operation": "delete",
            "entity_type": "unknown",
            "base_revision": 1,
            "payload": {},
            "client_mutation_id": "client-2",
        },
    )

    assert response.status_code == 200
    assert response.json()["accepted"] is False
    assert response.json()["impacted"]["compute_jobs"] == ["manual_review_required"]


def test_business_api_commit_mutation_increments_revision_and_queues_jobs() -> None:
    client = _client()

    response = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"latest_progress": "framing"},
            "client_mutation_id": "client-3",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["revision"] == 1
    assert body["operation_id"] == "op-test"
    assert body["diagnostics_id"] == "diag-test"
    assert body["queued_jobs"][0]["job_type"] == "recalculate_project_rollups"

    queue_status = client.get("/compute/queue/status", headers=_headers())

    assert queue_status.status_code == 200
    assert queue_status.json()["counts"]["queued"] == 1
    assert queue_status.json()["max_worker_count"] == 2

    jobs = client.get("/jobs", headers=_admin_headers())

    assert jobs.status_code == 200
    assert jobs.json()["items"][0]["job_type"] == "recalculate_project_rollups"
    assert jobs.json()["items"][0]["status"] == "queued"
    assert jobs.json()["items"][0]["audit_id"] == body["audit_id"]
    assert jobs.json()["items"][0]["project_ids"] == ["project-1"]

    job_id = jobs.json()["items"][0]["job_id"]
    job = client.get(f"/jobs/{job_id}", headers=_admin_headers())

    assert job.status_code == 200
    assert job.json()["job_id"] == job_id
    assert job.json()["operation_id"] == "op-test"


def test_recoverable_mutations_lists_latest_delete_and_restore_removes_it() -> None:
    client = _client()
    delete = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "delete",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "expected_revision": 0,
            "payload": {"project_id": "project-1", "project_name": "Project One"},
            "client_mutation_id": "recoverable-delete-1",
        },
    )
    assert delete.status_code == 200

    listed = client.get("/mutations/recoverable", headers=_admin_headers())
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    item = listed.json()["items"][0]
    assert item["entity_type"] == "project_master"
    assert item["entity_id"] == "project-1"
    assert item["expected_revision"] == delete.json()["revision"]

    restore = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "restore",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "expected_revision": item["expected_revision"],
            "payload": item["payload"],
            "client_mutation_id": "recoverable-restore-1",
        },
    )
    assert restore.status_code == 200
    assert client.get("/mutations/recoverable", headers=_admin_headers()).json()["items"] == []


def test_recoverable_mutations_are_not_exposed_to_guest() -> None:
    client = _client()
    created = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "delete",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "expected_revision": 0,
            "payload": {"project_id": "project-1"},
            "client_mutation_id": "guest-hidden-delete-1",
        },
    )
    assert created.status_code == 200
    response = client.get(
        "/mutations/recoverable",
        headers=_headers() | {"Authorization": "Bearer guest-token"},
    )
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_business_api_compute_job_run_once_requires_admin() -> None:
    client = _client()

    response = client.post("/jobs/run-once", headers=_headers())

    assert response.status_code == 403
    assert response.json()["code"] == "admin_access_required"


def test_business_api_compute_job_run_once_waits_for_new_work() -> None:
    client = _client()

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        pending_run = executor.submit(
            client.post,
            "/jobs/run-once?max_jobs=1&wait_ms=1000",
            headers=_admin_headers(),
        )
        time.sleep(0.15)
        assert not pending_run.done()

        created = client.post(
            "/mutations",
            headers=_admin_headers(),
            json={
                "operation": "upsert",
                "entity_type": "project_profile",
                "entity_id": "project-1",
                "base_revision": 0,
                "payload": {"latest_progress": "framing"},
                "client_mutation_id": "client-long-poll-job-1",
            },
        )
        run = pending_run.result(timeout=2)

    assert created.status_code == 200
    assert run.status_code == 200
    assert run.json()["attempted"] == 1
    assert run.json()["items"][0]["job_id"] == created.json()["queued_jobs"][0]["job_id"]


def test_business_api_compute_job_run_once_marks_known_jobs_done_only_with_output() -> None:
    client = _client()
    create = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"latest_progress": "framing"},
            "client_mutation_id": "client-run-job-1",
        },
    )
    assert create.status_code == 200
    job_id = create.json()["queued_jobs"][0]["job_id"]

    run = client.post("/jobs/run-once", headers=_admin_headers())
    status = client.get("/compute/queue/status", headers=_admin_headers())
    job = client.get(f"/jobs/{job_id}", headers=_admin_headers())

    assert run.status_code == 200
    assert run.json()["attempted"] == 1
    assert run.json()["completed"] == 0
    assert run.json()["failed"] == 1
    assert run.json()["items"][0]["status"] == "failed"
    assert status.status_code == 200
    assert status.json()["counts"]["queued"] == 0
    assert status.json()["counts"]["failed"] == 1
    assert job.status_code == 200
    assert job.json()["status"] == "failed"


def test_business_api_compute_job_run_once_fences_exact_target_ids() -> None:
    client = _client()
    job_ids: list[str] = []
    for index in (1, 2):
        created = client.post(
            "/mutations",
            headers=_admin_headers(),
            json={
                "operation": "upsert",
                "entity_type": "project_profile",
                "entity_id": f"project-{index}",
                "base_revision": 0,
                "payload": {"latest_progress": f"phase-{index}"},
                "client_mutation_id": f"client-target-job-{index}",
            },
        )
        assert created.status_code == 200
        job_ids.append(created.json()["queued_jobs"][0]["job_id"])

    run = client.post(
        (f"/jobs/run-once?max_jobs=1&job_ids={job_ids[0]}"),
        headers=_admin_headers(),
    )
    listed = client.get("/jobs?limit=10", headers=_admin_headers())

    assert run.status_code == 200
    assert run.json()["attempted"] == 1
    assert {row["job_id"] for row in run.json()["items"]} == {job_ids[0]}
    statuses = {row["job_id"]: row["status"] for row in listed.json()["items"]}
    assert statuses[job_ids[0]] == "failed"
    assert statuses[job_ids[1]] == "queued"

    duplicate = client.post(
        (f"/jobs/run-once?max_jobs=2&job_ids={job_ids[1]}&job_ids={job_ids[1]}"),
        headers=_admin_headers(),
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["code"] == "compute_job_target_set_invalid"


def test_business_api_commit_mutation_requires_actor_session_id() -> None:
    client = _client()
    headers = dict(_admin_headers())
    headers.pop("X-CostFlow-Actor-Session-Id")

    response = client.post(
        "/mutations",
        headers=headers,
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"field_key": "project_info_project_name", "new_value": "Alpha"},
            "client_mutation_id": "client-missing-actor",
        },
    )

    assert response.status_code == 400
    assert response.json()["code"] == "actor_session_id_required"


def test_business_api_commit_mutation_rejects_mismatched_idempotency_key() -> None:
    client = _client()
    headers = _admin_headers() | {"Idempotency-Key": "different-key"}

    response = client.post(
        "/mutations",
        headers=headers,
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"field_key": "project_info_project_name", "new_value": "Alpha"},
            "client_mutation_id": "client-idempotency-key",
        },
    )

    assert response.status_code == 400
    assert response.json()["code"] == "idempotency_key_mismatch"


def test_business_api_commit_mutation_rejects_forbidden_project_idor() -> None:
    client = _client()

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-2",
            "base_revision": 0,
            "payload": {"latest_progress": "should not write"},
            "client_mutation_id": "client-forbidden-project",
        },
    )

    assert response.status_code == 403
    assert response.json()["code"] == "project_access_denied"


def test_cost_code_override_cannot_hide_canonical_project_with_payload_scope() -> None:
    client = _client()

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "cost_code_override",
            "entity_id": "project-2:01-10-0000:unincurred",
            "base_revision": 0,
            "payload": {
                "project_id": "project-1",
                "project_ids": ["project-1"],
                "cost_code": "01-10-0000",
                "field_key": "unincurred",
                "cost_code_level": 2,
                "new_value": "25",
            },
            "client_mutation_id": "client-cost-code-idor",
        },
    )

    assert response.status_code == 403
    assert response.json()["code"] == "project_access_denied"


def test_business_api_commit_mutation_rejects_guest_with_empty_edit_scope() -> None:
    app = _app()
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers() | {"Authorization": "Bearer guest-token"},
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"latest_progress": "should not write"},
            "client_mutation_id": "client-edit-scope-denied",
        },
    )

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "project_access_denied"
    assert "missing project access" in body["message"]


def test_business_api_commit_mutation_respects_project_type_edit_scope_allow() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    repo.user_permission_rules[("user-1", "edit_scope")] = [
        PermissionRule(
            action="edit_scope", effect="allow", scope_type="project_type", scope_value="Spec"
        )
    ]
    repo.project_types["project-1"] = "Spec"
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"latest_progress": "allowed by type"},
            "client_mutation_id": "client-edit-scope-type-allow",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1


def test_business_api_commit_mutation_respects_cost_owner_edit_scope_allow() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    repo.user_permission_rules[("user-1", "edit_scope")] = [
        PermissionRule(
            action="edit_scope",
            effect="allow",
            scope_type="cost_owner",
            scope_value="Owner A",
        )
    ]
    repo.project_cost_owners["project-1"] = "Owner A"
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"latest_progress": "allowed by owner"},
            "client_mutation_id": "client-edit-scope-owner-allow",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1


def test_business_api_permission_model_denies_editor_management_actions() -> None:
    repo = InMemoryBusinessRepository()
    user = UserContext(
        user_id="user-1",
        role="editor",
        display_name="Tester",
        project_ids=["project-1"],
    )

    decision = asyncio.run(
        check_business_permission(
            repo,
            user,
            action="manage_users",
            project_ids=[],
        )
    )

    assert decision.allowed is False
    assert "management actions" in decision.reason


def test_flow_amount_permission_is_reserved_for_administrators() -> None:
    repo = InMemoryBusinessRepository()
    action = mutation_action("upsert", "flow_amount_override")
    editor = UserContext(user_id="editor", role="editor", project_ids=["project-1"])
    admin = UserContext(user_id="admin", role="admin", project_ids=["project-1"])

    assert not asyncio.run(
        check_business_permission(repo, editor, action=action, project_ids=["project-1"])
    ).allowed
    assert asyncio.run(
        check_business_permission(repo, admin, action=action, project_ids=["project-1"])
    ).allowed


def test_flow_amount_mutation_endpoint_rejects_editor_and_accepts_admin() -> None:
    client = _client()
    request = {
        "operation": "upsert",
        "entity_type": "flow_amount_override",
        "entity_id": "920001",
        "base_revision": 0,
        "expected_revision": 0,
        "field_key": "flow_amount",
        "payload": {
            "record_id": 920001,
            "project_id": "project-1",
            "field_key": "amount",
            "new_value": "125.00",
        },
        "client_mutation_id": "flow-amount-permission",
    }

    denied = client.post("/mutations", headers=_headers(), json=request)
    accepted = client.post(
        "/mutations",
        headers=_admin_headers() | {"Idempotency-Key": "flow-amount-permission"},
        json=request,
    )

    assert denied.status_code == 403
    assert denied.json()["code"] == "business_permission_denied"
    assert accepted.status_code == 200


def test_business_api_commit_mutation_is_idempotent_for_duplicate_submit() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    client = TestClient(app)
    payload = {
        "operation": "upsert",
        "entity_type": "project_master",
        "entity_id": "project-1",
        "base_revision": 0,
        "payload": {"field_key": "project_info_project_name", "new_value": "Alpha"},
        "client_mutation_id": "client-idempotent-1",
    }
    headers = _admin_headers() | {"Idempotency-Key": "client-idempotent-1"}

    first = client.post("/mutations", headers=headers, json=payload)
    second = client.post("/mutations", headers=headers, json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["audit_id"] == first.json()["audit_id"]
    assert second.json()["revision"] == first.json()["revision"] == 1
    assert len(repo.mutations) == 1
    assert repo.mutations[0].actor_session_id == "actor-session-admin"
    assert repo.mutations[0].idempotency_key == "client-idempotent-1"


def test_business_api_rejects_idempotency_key_reuse_for_different_payload() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    client = TestClient(app)
    payload = {
        "operation": "upsert",
        "entity_type": "project_master",
        "entity_id": "project-1",
        "base_revision": 0,
        "payload": {"field_key": "project_info_project_name", "new_value": "Alpha"},
        "client_mutation_id": "client-idempotent-reuse",
    }
    headers = _admin_headers() | {"Idempotency-Key": "client-idempotent-reuse"}

    first = client.post("/mutations", headers=headers, json=payload)
    replay_with_different_payload = client.post(
        "/mutations",
        headers=headers,
        json=payload
        | {
            "payload": {
                "field_key": "project_info_project_name",
                "new_value": "Attacker replacement",
            }
        },
    )

    assert first.status_code == 200
    assert replay_with_different_payload.status_code == 409
    assert replay_with_different_payload.json()["code"] == "idempotency_key_reused"
    assert len(repo.mutations) == 1


def test_business_api_job_detail_returns_404_for_unknown_job() -> None:
    client = _client()

    response = client.get("/jobs/job-missing", headers=_admin_headers())

    assert response.status_code == 404
    assert response.json()["code"] == "compute_job_not_found"


def test_business_api_project_scoped_user_can_list_and_read_project_jobs() -> None:
    client = _client()

    mutation = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"field_key": "project_info_project_name", "new_value": "Alpha"},
            "client_mutation_id": "client-project-job-1",
        },
    )

    assert mutation.status_code == 200

    listed = client.get("/jobs", headers=_headers())

    assert listed.status_code == 200
    assert {item["project_ids"][0] for item in listed.json()["items"]} == {"project-1"}

    job_id = listed.json()["items"][0]["job_id"]
    detail = client.get(f"/jobs/{job_id}", headers=_headers())

    assert detail.status_code == 200
    assert detail.json()["project_ids"] == ["project-1"]


def test_business_api_jobs_hide_global_jobs_from_project_scoped_users() -> None:
    client = _client()

    mutation = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "vendor_master",
            "entity_id": "vendor-1",
            "base_revision": 0,
            "payload": {"field_key": "supplier_name", "new_value": "Acme"},
            "client_mutation_id": "client-global-job-1",
        },
    )

    assert mutation.status_code == 200

    listed = client.get("/jobs", headers=_headers())

    assert listed.status_code == 200
    assert listed.json()["items"] == []

    admin_jobs = client.get("/jobs", headers=_admin_headers())

    assert admin_jobs.status_code == 200
    job_id = admin_jobs.json()["items"][0]["job_id"]

    detail = client.get(f"/jobs/{job_id}", headers=_headers())

    assert detail.status_code == 404
    assert detail.json()["code"] == "compute_job_not_found"


def test_business_api_jobs_support_project_filter() -> None:
    client = _client()
    first = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {"field_key": "project_info_project_name", "new_value": "Alpha"},
            "client_mutation_id": "client-project-job-filter-1",
        },
    )
    second = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-2",
            "base_revision": 0,
            "payload": {"field_key": "project_info_project_name", "new_value": "Beta"},
            "client_mutation_id": "client-project-job-filter-2",
        },
    )

    assert first.status_code == 200
    assert second.status_code == 200

    filtered = client.get("/jobs?project_ids=project-1", headers=_admin_headers())

    assert filtered.status_code == 200
    assert filtered.json()["items"]
    assert {tuple(item["project_ids"]) for item in filtered.json()["items"]} == {("project-1",)}


def test_business_api_commit_mutation_rejects_stale_base_revision() -> None:
    client = _client()
    payload = {
        "operation": "upsert",
        "entity_type": "vendor_master",
        "entity_id": "vendor-1",
        "base_revision": 0,
        "payload": {"name": "Vendor A"},
        "client_mutation_id": "client-4",
    }

    first = client.post("/mutations", headers=_headers(), json=payload)
    second = client.post(
        "/mutations", headers=_headers(), json=payload | {"client_mutation_id": "client-5"}
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["code"] == "revision_conflict"


def test_business_api_commit_unknown_mutation_is_not_persisted() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "delete",
            "entity_type": "unknown",
            "base_revision": 0,
            "payload": {},
            "client_mutation_id": "client-6",
        },
    )

    assert response.status_code == 400
    assert response.json()["code"] == "unknown_impact_rule"
    assert repo.mutations == []


def test_business_api_sqlite_bridge_project_mutation_updates_read_models(tmp_path) -> None:
    from business_api.app import _compact_runtime_payload

    db_path = str(tmp_path / "business-api-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "field_key": "project_info_project_name",
                "new_value": "Alpha Prime",
            },
            "client_mutation_id": "client-sqlite-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1

    jobs = client.get("/jobs", headers=_admin_headers())

    assert jobs.status_code == 200
    assert {item["job_type"] for item in jobs.json()["items"]} == {
        "rebuild_project_resolution",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    }
    assert {item["audit_id"] for item in jobs.json()["items"]} == {response.json()["audit_id"]}
    assert {tuple(item["project_ids"]) for item in jobs.json()["items"]} == {("project-1",)}

    job_id = jobs.json()["items"][0]["job_id"]
    job = client.get(f"/jobs/{job_id}", headers=_admin_headers())

    assert job.status_code == 200
    assert job.json()["job_id"] == job_id
    assert job.json()["project_ids"] == ["project-1"]

    project_jobs = client.get("/jobs", headers=_headers())

    assert project_jobs.status_code == 200
    assert {tuple(item["project_ids"]) for item in project_jobs.json()["items"]} == {("project-1",)}

    project_job = client.get(f"/jobs/{job_id}", headers=_headers())

    assert project_job.status_code == 200
    assert project_job.json()["job_id"] == job_id

    projects = client.get("/read-models/projects", headers=_headers())

    assert projects.status_code == 200
    assert projects.json()["payload"][0]["project_name"] == "Alpha Prime"
    assert projects.json()["payload"][0]["revision"] == 1

    identity = {
        "row_key": "row-1",
        "entity_type": "cell_state",
        "entity_id": "row-1",
        "row_revision": "1",
        "field_revisions": {"split_amount": "1"},
        "editable_fields": ["split_amount"],
        "field_mutations": {},
        "row_actions": [],
    }
    cost_code = _compact_runtime_payload(
        "cost_code",
        {"rows": [{**identity, "values": {"split_amount": 1, "unused": "drop"}}]},
    )
    payment = _compact_runtime_payload(
        "payment",
        {
            "rows": [{**identity, "values": {"split_amount": 1, "unused": "drop"}}],
            "presentation": {"widget_payload": {"schema_version": "payment_widget.v1"}},
        },
    )
    cost_summary = _compact_runtime_payload(
        "cost_summary",
        {
            "rows": [
                {
                    **identity,
                    "values": {
                        "summary_dynamic_cost": 1,
                        "financial_by_cost_code": [{"cost_code": "01-100"}],
                    },
                }
            ]
        },
    )
    assert cost_code["wire_shape"] == "cost_code_sparse_display.v1"
    assert cost_code["rows"][0]["values"] == {"split_amount": 1}
    assert payment["wire_shape"] == "payment_identity_widget.v1"
    assert payment["rows"][0]["values"] == {"split_amount": 1}
    assert payment["presentation"]["widget_payload"] == {"schema_version": "payment_widget.v1"}
    assert cost_summary["rows"][0]["values"] == {"summary_dynamic_cost": 1}
    assert "wire_shape" not in cost_summary

    stale = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "field_key": "project_info_project_name",
                "new_value": "Alpha Again",
            },
            "client_mutation_id": "client-sqlite-2",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"


def test_business_api_sqlite_bridge_vendor_mutation_updates_read_models(tmp_path) -> None:
    db_path = str(tmp_path / "business-api-vendor-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_vendor("local", "vendor-1", "Acme Co", vendor_number="V-001")
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "vendor_master",
            "entity_id": "vendor-1",
            "base_revision": 0,
            "payload": {
                "field_key": "supplier_name",
                "new_value": "Acme Prime",
            },
            "client_mutation_id": "client-vendor-sqlite-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1

    vendors = client.get("/read-models/vendors", headers=_admin_headers())

    assert vendors.status_code == 200
    assert vendors.json()["payload"][0]["vendor_name"] == "Acme Prime"
    assert vendors.json()["payload"][0]["revision"] == 1

    stale = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "vendor_master",
            "entity_id": "vendor-1",
            "base_revision": 0,
            "payload": {
                "field_key": "supplier_name",
                "new_value": "Acme Again",
            },
            "client_mutation_id": "client-vendor-sqlite-2",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"


def test_business_api_sqlite_bridge_custom_cell_mutation_updates_view_cache_rows(tmp_path) -> None:
    db_path = str(tmp_path / "business-api-custom-cell-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project_info", "custom_note", "Note", "text", 1, "1", "1"),
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "custom_cell_value",
            "entity_id": "project_info:project-1:custom_note",
            "base_revision": 0,
            "payload": {
                "view_key": "project_info",
                "row_key": "project-1",
                "column_key": "custom_note",
                "project_id": "project-1",
                "new_value": "Checked",
            },
            "client_mutation_id": "client-custom-cell-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1

    saved = db.fetchone(
        """
        SELECT value, revision
        FROM cloud_custom_cell_values
        WHERE org_id='local' AND view_key='project_info' AND row_key='project-1'
          AND column_key='custom_note'
        """
    )
    assert saved is not None
    assert saved["value"] == "Checked"
    assert int(saved["revision"]) == 1

    project_info = client.get("/read-models/project-info", headers=_headers())

    assert project_info.status_code == 200
    assert project_info.json()["payload"]["entity_revisions"] == {
        "project-1": 0,
        "project_info:project-1:custom_note": 1,
    }

    stale = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "custom_cell_value",
            "entity_id": "project_info:project-1:custom_note",
            "base_revision": 0,
            "payload": {
                "view_key": "project_info",
                "row_key": "project-1",
                "column_key": "custom_note",
                "project_id": "project-1",
                "new_value": "Again",
            },
            "client_mutation_id": "client-custom-cell-2",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"


def test_business_api_sqlite_bridge_custom_column_mutation_updates_view_cache_rows(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-custom-column-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    created = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "project_info:custom_note",
            "base_revision": 0,
            "payload": {
                "view_key": "project_info",
                "column_key": "custom_note",
                "label": "Note",
                "value_type": "text",
                "order_index": 1,
                "created_by": "user-1",
            },
            "client_mutation_id": "client-custom-column-1",
        },
    )

    assert created.status_code == 200
    assert created.json()["revision"] == 1

    saved = db.fetchone(
        """
        SELECT label, value_type, order_index, revision, is_deleted
        FROM cloud_custom_columns
        WHERE org_id='local' AND view_key='project_info' AND column_key='custom_note'
        """
    )
    assert saved is not None
    assert saved["label"] == "Note"
    assert saved["value_type"] == "text"
    assert int(saved["order_index"]) == 1
    assert int(saved["revision"]) == 1
    assert int(saved["is_deleted"]) == 0

    project_info = client.get("/read-models/project-info", headers=_headers())

    assert project_info.status_code == 200
    assert [item["column_key"] for item in project_info.json()["payload"]["custom_columns"]] == [
        "custom_note"
    ]
    assert [
        item["column_key"] for item in project_info.json()["payload"]["all_custom_columns"]
    ] == ["custom_note"]
    assert project_info.json()["payload"]["all_custom_columns"][0]["revision"] == 1

    deleted = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "project_info:custom_note",
            "base_revision": 1,
            "payload": {
                "view_key": "project_info",
                "column_key": "custom_note",
                "is_deleted": 1,
            },
            "client_mutation_id": "client-custom-column-2",
        },
    )

    assert deleted.status_code == 200
    assert deleted.json()["revision"] == 2

    project_info = client.get("/read-models/project-info", headers=_headers())

    assert project_info.status_code == 200
    assert project_info.json()["payload"]["custom_columns"] == []
    deleted_row = project_info.json()["payload"]["all_custom_columns"][0]
    assert deleted_row["column_key"] == "custom_note"
    assert deleted_row["is_deleted"] == 1
    assert deleted_row["revision"] == 2

    stale = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "project_info:custom_note",
            "base_revision": 1,
            "payload": {
                "view_key": "project_info",
                "column_key": "custom_note",
                "label": "Again",
                "value_type": "text",
                "order_index": 2,
            },
            "client_mutation_id": "client-custom-column-3",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"


def test_business_api_sqlite_bridge_project_profile_mutation_updates_project_info(tmp_path) -> None:
    db_path = str(tmp_path / "business-api-project-profile-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, cost_owner, created_at, updated_at, revision, is_deleted
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project-1", "Owner A", "1", "1", 3, 0),
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "field_key": "cost_owner",
                "new_value": "Owner B",
            },
            "client_mutation_id": "client-project-profile-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1

    project_info = client.get("/read-models/project-info", headers=_headers())

    assert project_info.status_code == 200
    assert project_info.json()["payload"]["rows"][0]["values"]["project_cost_owner"] == "Owner B"
    assert project_info.json()["payload"]["entity_revisions"] == {"project-1": 1}

    stale = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "field_key": "cost_owner",
                "new_value": "Owner C",
            },
            "client_mutation_id": "client-project-profile-2",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"


def test_business_api_sqlite_bridge_rejects_project_pending_amount_override(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-project-cost-override-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at, revision, is_deleted
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project-1", "是", "1", "1", 1, 0),
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_cost_override",
            "entity_id": "project-1:override_pending_cost",
            "base_revision": 0,
            "payload": {
                "project_id": "project-1",
                "field_key": "override_pending_cost",
                "new_value": "700",
                "default_value_at_edit": "500",
                "reason": "risk",
            },
            "client_mutation_id": "client-project-override-1",
        },
    )

    assert response.status_code == 400
    assert response.json()["code"] == "unsupported_field"
    stored = db.fetchone(
        """SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='project-1'
          AND field_key='override_pending_cost'"""
    )
    assert stored is None


def test_business_api_sqlite_bridge_contract_row_override_mutation_persists_force_empty_state(
    tmp_path,
) -> None:
    from costflow.db import ContractLedgerDAO

    db_path = str(tmp_path / "business-api-contract-row-override-bridge.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    contract_id = ContractLedgerDAO(db).upsert_contract(
        "local",
        contract_name="Base Contract",
        project_id="project-1",
        vendor_name="Acme Co",
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "contract_row_override",
            "entity_id": "leaf-1",
            "base_revision": 0,
            "payload": {
                "row_id": "leaf-1",
                "project_id": "project-1",
                "contract_ids": [contract_id],
                "source_window": "flow",
            },
            "client_mutation_id": "client-contract-row-override-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1
    assert [job["job_type"] for job in response.json()["queued_jobs"]] == [
        "recalculate_contract_rollups",
        "recalculate_project_rollups",
    ]

    stored = db.fetchone(
        """
        SELECT contract_ids_json, is_deleted, raw_json
        FROM cloud_contract_row_overrides
        WHERE org_id='local' AND row_id='leaf-1'
        """
    )
    assert stored is not None
    assert json.loads(stored["contract_ids_json"]) == [contract_id]
    assert int(stored["is_deleted"]) == 0
    assert json.loads(stored["raw_json"]) == {
        "row_id": "leaf-1",
        "project_id": "project-1",
        "contract_ids": [contract_id],
        "source_window": "flow",
    }

    cleared = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "contract_row_override",
            "entity_id": "leaf-1",
            "base_revision": 1,
            "payload": {
                "row_id": "leaf-1",
                "project_id": "project-1",
                "contract_ids": [],
                "source_window": "flow",
            },
            "client_mutation_id": "client-contract-row-override-2",
        },
    )

    assert cleared.status_code == 200
    assert cleared.json()["revision"] == 2

    cleared_row = db.fetchone(
        """
        SELECT contract_ids_json, is_deleted
        FROM cloud_contract_row_overrides
        WHERE org_id='local' AND row_id='leaf-1'
        """
    )
    assert cleared_row is not None
    assert json.loads(cleared_row["contract_ids_json"]) == []
    assert int(cleared_row["is_deleted"]) == 0

    stale = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "contract_row_override",
            "entity_id": "leaf-1",
            "base_revision": 0,
            "payload": {
                "row_id": "leaf-1",
                "project_id": "project-1",
                "contract_ids": [],
                "source_window": "flow",
            },
            "client_mutation_id": "client-contract-row-override-3",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"


def test_business_api_sqlite_bridge_off_process_cost_mutation_persists_and_soft_deletes(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-off-process-bridge.db")
    db = open_db(db_path)
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "off_process_cost",
            "entity_id": "opc-1",
            "base_revision": 0,
            "payload": {
                "row_id": "opc-1",
                "project_id": "project-1",
                "project_name": "Alpha",
                "cost_code": "03-32",
                "amount": "1500",
                "cost_item": "Permit",
                "cost_desc": "City permit",
                "vendor_id": "vendor-1",
                "payee": "Acme Co",
                "pay_date": "20260701",
                "include_in_dynamic": "是",
                "source_window": "off_process_cost",
            },
            "client_mutation_id": "client-off-process-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1
    assert [job["job_type"] for job in response.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]

    stored = db.fetchone(
        """
        SELECT project_id, project_name, cost_code, amount, cost_item, cost_desc,
               vendor_id, payee, pay_date, include_in_dynamic, is_deleted, raw_json
        FROM cloud_off_process_cost
        WHERE org_id='local' AND id='opc-1'
        """
    )
    assert stored is not None
    assert stored["project_id"] == "project-1"
    assert stored["project_name"] == "Alpha"
    assert stored["cost_code"] == "03-32"
    assert stored["amount"] == "1500"
    assert stored["cost_item"] == "Permit"
    assert stored["cost_desc"] == "City permit"
    assert stored["vendor_id"] == "vendor-1"
    assert stored["payee"] == "Acme Co"
    assert stored["pay_date"] == "20260701"
    assert stored["include_in_dynamic"] == "是"
    assert int(stored["is_deleted"]) == 0
    assert json.loads(stored["raw_json"]) == {
        "row_id": "opc-1",
        "project_id": "project-1",
        "project_name": "Alpha",
        "cost_code": "03-32",
        "amount": "1500",
        "cost_item": "Permit",
        "cost_desc": "City permit",
        "vendor_id": "vendor-1",
        "payee": "Acme Co",
        "pay_date": "20260701",
        "include_in_dynamic": "是",
        "source_window": "off_process_cost",
    }

    deleted = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "off_process_cost",
            "entity_id": "opc-1",
            "base_revision": 1,
            "payload": {
                "row_id": "opc-1",
                "project_id": "project-1",
                "is_deleted": True,
                "source_window": "off_process_cost",
            },
            "client_mutation_id": "client-off-process-2",
        },
    )

    assert deleted.status_code == 200
    assert deleted.json()["revision"] == 2
    deleted_row = db.fetchone(
        """
        SELECT is_deleted, revision
        FROM cloud_off_process_cost
        WHERE org_id='local' AND id='opc-1'
        """
    )
    assert deleted_row is not None
    assert int(deleted_row["is_deleted"]) == 1
    assert int(deleted_row["revision"]) == 2


def test_business_api_sqlite_bridge_project_budget_version_mutation_persists_current_version(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-project-budget-version.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    first = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "project_id": "project-1",
                "version": {
                    "version_id": "budget-v1",
                    "imported_at": "1",
                    "imported_by": "tester",
                    "budget_amount": 3000.0,
                    "source_file_name": "budget-alpha.xlsx",
                    "source_sheet_name": "Alpha Sheet",
                    "header_row_number": 1,
                    "summary_row_index": 2,
                    "original_columns": ["Cost Code", "Budget"],
                    "snapshot": {
                        "values": [
                            ["Cost Code", "Budget"],
                            ["01-00-0010", "1000"],
                            ["", "3000"],
                        ],
                        "styles": {},
                        "merges": [],
                        "col_widths": [18.0, 14.0],
                        "freeze_row": 1,
                        "freeze_col": 0,
                        "outline": [0, 0, 0],
                        "n_rows": 3,
                        "n_cols": 2,
                    },
                    "column_label_map": {"0": "cost_code", "1": "budget"},
                    "recognized": {"1": {"cost_code": "01-00-0010 Framing", "desc_zh": "Framing"}},
                    "tab_alias": "Alpha",
                },
                "source_window": "project_budget_import",
            },
            "client_mutation_id": "client-project-budget-version-1",
        },
    )

    assert first.status_code == 200
    assert first.json()["revision"] == 1
    assert [job["job_type"] for job in first.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert first.json()["queued_jobs"][0]["project_ids"] == ["project-1"]

    current = db.fetchone(
        """
        SELECT version_id, imported_by, budget_amount, source_file_name, source_sheet_name,
               header_row_number, summary_row_index, is_current, revision
        FROM cloud_project_budget_versions
        WHERE org_id='local' AND project_id='project-1' AND is_current=1
        """
    )
    assert current is not None
    assert current["version_id"] == "budget-v1"
    assert current["imported_by"] == "tester"
    assert float(current["budget_amount"]) == 3000.0
    assert current["source_file_name"] == "budget-alpha.xlsx"
    assert current["source_sheet_name"] == "Alpha Sheet"
    assert int(current["header_row_number"]) == 1
    assert int(current["summary_row_index"]) == 2
    assert int(current["is_current"]) == 1
    assert int(current["revision"]) == 1

    tab = db.fetchone(
        """
        SELECT tab_alias, is_deleted, revision
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-1'
        """
    )
    assert tab is not None
    assert tab["tab_alias"] == "Alpha"
    assert int(tab["is_deleted"]) == 0
    assert int(tab["revision"]) == 1

    revision_row = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    assert revision_row is not None
    assert int(revision_row["revision"]) == 1

    second = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 1,
            "payload": {
                "project_id": "project-1",
                "version": {
                    "version_id": "budget-v2",
                    "imported_at": "2",
                    "imported_by": "tester",
                    "budget_amount": 3600.0,
                    "source_file_name": "budget-alpha-v2.xlsx",
                    "source_sheet_name": "Alpha Sheet",
                    "header_row_number": 1,
                    "summary_row_index": 2,
                    "original_columns": ["Cost Code", "Budget"],
                    "snapshot": {
                        "values": [
                            ["Cost Code", "Budget"],
                            ["01-00-0010", "1600"],
                            ["", "3600"],
                        ],
                        "styles": {},
                        "merges": [],
                        "col_widths": [18.0, 14.0],
                        "freeze_row": 1,
                        "freeze_col": 0,
                        "outline": [0, 0, 0],
                        "n_rows": 3,
                        "n_cols": 2,
                    },
                    "column_label_map": {"0": "cost_code", "1": "budget"},
                    "recognized": {"1": {"cost_code": "01-00-0010 Framing", "desc_zh": "Framing"}},
                    "tab_alias": "Alpha Updated",
                },
                "source_window": "project_budget_import",
            },
            "client_mutation_id": "client-project-budget-version-2",
        },
    )

    assert second.status_code == 200
    assert second.json()["revision"] == 2

    versions = db.fetchall(
        """
        SELECT version_id, is_current
        FROM cloud_project_budget_versions
        WHERE org_id='local' AND project_id='project-1'
        ORDER BY created_at, version_id
        """
    )
    assert [(row["version_id"], int(row["is_current"])) for row in versions] == [
        ("budget-v1", 0),
        ("budget-v2", 1),
    ]
    tab = db.fetchone(
        """
        SELECT tab_alias, revision
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-1'
        """
    )
    assert tab is not None
    assert tab["tab_alias"] == "Alpha Updated"
    assert int(tab["revision"]) == 2

    third = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "set_current",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 2,
            "payload": {
                "project_id": "project-1",
                "version_id": "budget-v1",
                "source_window": "project_budget_history",
            },
            "client_mutation_id": "client-project-budget-version-3",
        },
    )

    assert third.status_code == 200
    assert third.json()["revision"] == 3
    assert [job["job_type"] for job in third.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert third.json()["queued_jobs"][0]["project_ids"] == ["project-1"]

    versions = db.fetchall(
        """
        SELECT version_id, is_current, revision
        FROM cloud_project_budget_versions
        WHERE org_id='local' AND project_id='project-1'
        ORDER BY created_at, version_id
        """
    )
    assert [
        (row["version_id"], int(row["is_current"]), int(row["revision"])) for row in versions
    ] == [
        ("budget-v1", 1, 2),
        ("budget-v2", 0, 2),
    ]
    revision_row = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    assert revision_row is not None
    assert int(revision_row["revision"]) == 3

    fourth = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "soft_delete",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 3,
            "payload": {
                "project_id": "project-1",
                "source_window": "project_budget_tab_menu",
            },
            "client_mutation_id": "client-project-budget-version-4",
        },
    )

    assert fourth.status_code == 200
    assert fourth.json()["revision"] == 4
    assert [job["job_type"] for job in fourth.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert fourth.json()["queued_jobs"][0]["project_ids"] == ["project-1"]
    tab = db.fetchone(
        """
        SELECT is_deleted, revision
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-1'
        """
    )
    assert tab is not None
    assert int(tab["is_deleted"]) == 1
    assert int(tab["revision"]) == 3
    revision_row = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    assert revision_row is not None
    assert int(revision_row["revision"]) == 4

    fifth = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "restore",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 4,
            "payload": {
                "project_id": "project-1",
                "source_window": "project_budget_restore",
            },
            "client_mutation_id": "client-project-budget-version-5",
        },
    )

    assert fifth.status_code == 200
    assert fifth.json()["revision"] == 5
    assert [job["job_type"] for job in fifth.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert fifth.json()["queued_jobs"][0]["project_ids"] == ["project-1"]
    tab = db.fetchone(
        """
        SELECT is_deleted, revision
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-1'
        """
    )
    assert tab is not None
    assert int(tab["is_deleted"]) == 0
    assert int(tab["revision"]) == 4
    revision_row = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    assert revision_row is not None
    assert int(revision_row["revision"]) == 5

    sixth = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "update_current",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 5,
            "payload": {
                "project_id": "project-1",
                "snapshot": {
                    "values": [
                        ["Cost Code", "Budget"],
                        ["01-00-0010", "1700"],
                        ["", "3700"],
                    ],
                    "styles": {},
                    "merges": [],
                    "col_widths": [18.0, 14.0],
                    "freeze_row": 1,
                    "freeze_col": 0,
                    "outline": [0, 0, 0],
                    "n_rows": 3,
                    "n_cols": 2,
                },
                "recognized": {
                    "1": {
                        "cost_code": "01-00-0010 Structural",
                        "desc_zh": "Structural",
                    }
                },
                "column_label_map": {"0": "cost_code", "1": "budget"},
                "summary_row_index": 1,
                "summary_row_manual": True,
                "budget_amount": 1700.0,
                "source_window": "project_budget_sheet",
            },
            "client_mutation_id": "client-project-budget-version-6",
        },
    )

    assert sixth.status_code == 200
    assert sixth.json()["revision"] == 6
    assert [job["job_type"] for job in sixth.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert sixth.json()["queued_jobs"][0]["project_ids"] == ["project-1"]
    current = db.fetchone(
        """
        SELECT snapshot_json, recognized_json, column_label_map_json, summary_row_index,
               summary_row_manual, budget_amount, revision
        FROM cloud_project_budget_versions
        WHERE org_id='local' AND project_id='project-1' AND is_current=1
        """
    )
    assert current is not None
    assert json.loads(current["snapshot_json"])["values"][1][1] == "1700"
    assert json.loads(current["recognized_json"])["1"]["cost_code"] == "01-00-0010 Structural"
    assert json.loads(current["column_label_map_json"]) == {"0": "cost_code", "1": "budget"}
    assert int(current["summary_row_index"]) == 1
    assert int(current["summary_row_manual"]) == 1
    assert float(current["budget_amount"]) == 1700.0
    assert int(current["revision"]) == 3
    revision_row = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    assert revision_row is not None
    assert int(revision_row["revision"]) == 6

    db.execute(
        """
        INSERT INTO cloud_budget_rows(
            id,
            org_id,
            project_id,
            scope_cost_code,
            budget_amount,
            updated_at,
            revision,
            is_deleted
        ) VALUES('budget-row-1','local','project-1','01-00-0010',1700.0,'1',1,0)
        """
    )

    seventh = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "hard_delete",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 6,
            "payload": {
                "project_id": "project-1",
                "source_window": "project_budget_tab_menu",
            },
            "client_mutation_id": "client-project-budget-version-7",
        },
    )

    assert seventh.status_code == 200
    assert seventh.json()["revision"] == 7
    assert [job["job_type"] for job in seventh.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert seventh.json()["queued_jobs"][0]["project_ids"] == ["project-1"]
    for table in (
        "cloud_project_budget_versions",
        "cloud_project_budget_tabs",
        "cloud_budget_rows",
    ):
        active = db.fetchone(
            f"SELECT COUNT(*) AS c FROM {table} "
            "WHERE org_id='local' AND project_id='project-1' "
            "AND COALESCE(is_deleted,0)=0"
        )
        assert active is not None
        assert int(active["c"]) == 0
    tombstone_tab = db.fetchone(
        """
        SELECT is_deleted
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-1'
        """
    )
    tombstone_row = db.fetchone(
        """
        SELECT is_deleted
        FROM cloud_budget_rows
        WHERE id='budget-row-1'
        """
    )
    deleted_versions = db.fetchall(
        """
        SELECT version_id
        FROM cloud_project_budget_versions
        WHERE org_id='local' AND project_id='project-1' AND is_deleted=1
        ORDER BY version_id
        """
    )
    assert tombstone_tab is not None
    assert int(tombstone_tab["is_deleted"]) == 1
    assert tombstone_row is not None
    assert int(tombstone_row["is_deleted"]) == 1
    assert [str(row["version_id"]) for row in deleted_versions] == ["budget-v1", "budget-v2"]
    revision_row = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    assert revision_row is not None
    assert int(revision_row["revision"]) == 7


def test_business_api_sqlite_bridge_project_budget_rename_moves_rows_and_guarded_revisions(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-project-budget-rename.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    MasterDataMirrorDAO(db).upsert_project("local", "project-2", "Beta", "", project_number="P-002")
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    seeded = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "project_id": "project-1",
                "version": {
                    "version_id": "budget-v1",
                    "imported_at": "1",
                    "imported_by": "tester",
                    "budget_amount": 3000.0,
                    "source_file_name": "budget-alpha.xlsx",
                    "source_sheet_name": "Alpha Sheet",
                    "header_row_number": 1,
                    "summary_row_index": 2,
                    "original_columns": ["Cost Code", "Budget"],
                    "snapshot": {
                        "values": [
                            ["Cost Code", "Budget"],
                            ["01-00-0010", "1000"],
                            ["", "3000"],
                        ],
                        "styles": {},
                        "merges": [],
                        "col_widths": [18.0, 14.0],
                        "freeze_row": 1,
                        "freeze_col": 0,
                        "outline": [0, 0, 0],
                        "n_rows": 3,
                        "n_cols": 2,
                    },
                    "column_label_map": {"0": "cost_code", "1": "budget"},
                    "recognized": {"1": {"cost_code": "01-00-0010 Framing", "desc_zh": "Framing"}},
                    "tab_alias": "Alpha",
                },
                "source_window": "project_budget_import",
            },
            "client_mutation_id": "client-project-budget-rename-seed-1",
        },
    )

    assert seeded.status_code == 200
    db.execute(
        """
        INSERT INTO cloud_budget_rows(
            id,
            org_id,
            project_id,
            scope_cost_code,
            budget_amount,
            updated_at,
            revision,
            is_deleted
        ) VALUES('budget-row-rename-1','local','project-1','01-00-0010',1700.0,'1',1,0)
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_budget_tabs(
            org_id,
            project_id,
            tab_alias,
            is_deleted,
            updated_at,
            revision
        ) VALUES('local','project-2','Deleted Beta',1,'1',99)
        """
    )
    db.execute(
        """
        INSERT INTO business_revisions(entity_key, revision, updated_at)
        VALUES('project_budget_version:project-2',5,'1')
        ON CONFLICT(entity_key) DO UPDATE SET
            revision=excluded.revision,
            updated_at=excluded.updated_at
        """
    )

    renamed = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "rename",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 1,
            "guard_revisions": {"project_budget_version:project-2": 5},
            "payload": {
                "project_id": "project-1",
                "new_project_id": "project-2",
                "new_alias": "Beta",
                "source_window": "project_budget_tab_menu",
            },
            "client_mutation_id": "client-project-budget-rename-1",
        },
    )

    assert renamed.status_code == 200
    assert renamed.json()["revision"] == 2
    assert [job["job_type"] for job in renamed.json()["queued_jobs"]] == [
        "recalculate_project_rollups"
    ]
    assert renamed.json()["queued_jobs"][0]["project_ids"] == ["project-1", "project-2"]

    active_versions = db.fetchall(
        """
        SELECT project_id, version_id, is_deleted
        FROM cloud_project_budget_versions
        WHERE org_id='local' AND COALESCE(is_deleted,0)=0
        ORDER BY project_id, version_id
        """
    )
    assert [
        (str(row["project_id"]), str(row["version_id"]), int(row["is_deleted"]))
        for row in active_versions
    ] == [("project-2", "budget-v1", 0)]

    moved_tab = db.fetchone(
        """
        SELECT project_id, tab_alias, is_deleted, revision
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-2'
        """
    )
    assert moved_tab is not None
    assert moved_tab["project_id"] == "project-2"
    assert moved_tab["tab_alias"] == "Beta"
    assert int(moved_tab["is_deleted"]) == 0
    assert int(moved_tab["revision"]) == 100

    old_tab_tombstone = db.fetchone(
        """
        SELECT is_deleted
        FROM cloud_project_budget_tabs
        WHERE org_id='local' AND project_id='project-1'
        """
    )
    assert old_tab_tombstone is not None
    assert int(old_tab_tombstone["is_deleted"]) == 1

    moved_row = db.fetchone(
        """
        SELECT project_id, revision, is_deleted
        FROM cloud_budget_rows
        WHERE id='budget-row-rename-1'
        """
    )
    assert moved_row is not None
    assert moved_row["project_id"] == "project-2"
    assert int(moved_row["revision"]) == 2
    assert int(moved_row["is_deleted"]) == 0

    old_revision = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-1'
        """
    )
    new_revision = db.fetchone(
        """
        SELECT revision
        FROM business_revisions
        WHERE entity_key='project_budget_version:project-2'
        """
    )
    assert old_revision is not None
    assert new_revision is not None
    assert int(old_revision["revision"]) == 2
    assert int(new_revision["revision"]) == 6

    mutation_row = db.fetchone(
        """
        SELECT guard_revisions_json
        FROM business_mutations
        WHERE audit_id=?
        """,
        (renamed.json()["audit_id"],),
    )
    assert mutation_row is not None
    assert json.loads(mutation_row["guard_revisions_json"]) == {
        "project_budget_version:project-2": 5
    }


def test_business_api_sqlite_bridge_project_budget_rename_rejects_non_empty_target(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-project-budget-rename-target.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    MasterDataMirrorDAO(db).upsert_project("local", "project-2", "Beta", "", project_number="P-002")
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    for project_id in ("project-1", "project-2"):
        response = client.post(
            "/mutations",
            headers=_admin_headers(),
            json={
                "operation": "upsert",
                "entity_type": "project_budget_version",
                "entity_id": project_id,
                "base_revision": 0,
                "payload": {
                    "project_id": project_id,
                    "version": {
                        "version_id": f"{project_id}-budget-v1",
                        "imported_at": "1",
                        "imported_by": "tester",
                        "budget_amount": 1000.0,
                        "source_file_name": f"{project_id}.xlsx",
                        "source_sheet_name": "Budget",
                        "header_row_number": 1,
                        "summary_row_index": 1,
                        "original_columns": ["Cost Code", "Budget"],
                        "snapshot": {
                            "values": [["Cost Code", "Budget"], ["01-00-0010", "1000"]],
                            "styles": {},
                            "merges": [],
                            "col_widths": [18.0, 14.0],
                            "freeze_row": 1,
                            "freeze_col": 0,
                            "outline": [0, 0],
                            "n_rows": 2,
                            "n_cols": 2,
                        },
                        "column_label_map": {"0": "cost_code", "1": "budget"},
                        "recognized": {},
                        "tab_alias": project_id,
                    },
                    "source_window": "project_budget_import",
                },
                "client_mutation_id": f"client-project-budget-rename-seed-{project_id}",
            },
        )
        assert response.status_code == 200

    rejected = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "rename",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 1,
            "guard_revisions": {"project_budget_version:project-2": 1},
            "payload": {
                "project_id": "project-1",
                "new_project_id": "project-2",
                "new_alias": "Beta",
                "source_window": "project_budget_tab_menu",
            },
            "client_mutation_id": "client-project-budget-rename-target-1",
        },
    )

    assert rejected.status_code == 409
    assert rejected.json()["code"] == "budget_target_not_empty"


def test_business_api_sqlite_bridge_project_budget_rename_rejects_stale_target_guard(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-project-budget-rename-stale-target.db")
    db = open_db(db_path)
    MasterDataMirrorDAO(db).upsert_project(
        "local", "project-1", "Alpha", "", project_number="P-001"
    )
    MasterDataMirrorDAO(db).upsert_project("local", "project-2", "Beta", "", project_number="P-002")
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    seeded = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "upsert",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 0,
            "payload": {
                "project_id": "project-1",
                "version": {
                    "version_id": "budget-v1",
                    "imported_at": "1",
                    "imported_by": "tester",
                    "budget_amount": 3000.0,
                    "source_file_name": "budget-alpha.xlsx",
                    "source_sheet_name": "Alpha Sheet",
                    "header_row_number": 1,
                    "summary_row_index": 2,
                    "original_columns": ["Cost Code", "Budget"],
                    "snapshot": {
                        "values": [
                            ["Cost Code", "Budget"],
                            ["01-00-0010", "1000"],
                            ["", "3000"],
                        ],
                        "styles": {},
                        "merges": [],
                        "col_widths": [18.0, 14.0],
                        "freeze_row": 1,
                        "freeze_col": 0,
                        "outline": [0, 0, 0],
                        "n_rows": 3,
                        "n_cols": 2,
                    },
                    "column_label_map": {"0": "cost_code", "1": "budget"},
                    "recognized": {"1": {"cost_code": "01-00-0010 Framing", "desc_zh": "Framing"}},
                    "tab_alias": "Alpha",
                },
                "source_window": "project_budget_import",
            },
            "client_mutation_id": "client-project-budget-rename-stale-seed-1",
        },
    )

    assert seeded.status_code == 200
    db.execute(
        """
        INSERT INTO business_revisions(entity_key, revision, updated_at)
        VALUES('project_budget_version:project-2',4,'1')
        ON CONFLICT(entity_key) DO UPDATE SET
            revision=excluded.revision,
            updated_at=excluded.updated_at
        """
    )

    stale = client.post(
        "/mutations",
        headers=_admin_headers(),
        json={
            "operation": "rename",
            "entity_type": "project_budget_version",
            "entity_id": "project-1",
            "base_revision": 1,
            "guard_revisions": {"project_budget_version:project-2": 3},
            "payload": {
                "project_id": "project-1",
                "new_project_id": "project-2",
                "new_alias": "Beta",
                "source_window": "project_budget_tab_menu",
            },
            "client_mutation_id": "client-project-budget-rename-stale-1",
        },
    )

    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"
    assert "project_budget_version:project-2" in stale.json()["message"]


def test_business_api_sqlite_bridge_vendor_create_accepts_explicit_uid(tmp_path) -> None:
    db_path = str(tmp_path / "business-api-vendor-create.db")
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    response = client.post(
        "/mutations",
        headers=_headers(),
        json={
            "operation": "upsert",
            "entity_type": "vendor_master",
            "entity_id": "vendor-created",
            "base_revision": 0,
            "payload": {
                "field_key": "vendor_id",
                "new_value": "V-009",
                "vendor_number": "V-009",
            },
            "client_mutation_id": "client-vendor-create-1",
        },
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 1

    vendors = client.get("/read-models/vendors", headers=_admin_headers())

    assert vendors.status_code == 200
    assert vendors.json()["payload"] == [
        {
            "vendor_uid": "vendor-created",
            "vendor_number": "V-009",
            "vendor_name": "",
            "payee_name": "",
            "scope_of_work": "",
            "scope_cost_codes": "",
            "revision": 1,
        }
    ]


def test_business_api_accepts_redacted_client_diagnostics() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    client = TestClient(app)

    response = client.post(
        "/diagnostics/client-errors",
        headers=_headers(),
        json={
            "severity": "error",
            "component": "desktop.sync",
            "message": "sync failed after retry",
            "context": {"table": "project_profile", "row_id": "redacted"},
            "redacted": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["diagnostics_id"] == "diag-test"
    assert repo.diagnostics[0].context_keys == ("row_id", "table")


def test_business_api_records_login_failures_as_diagnostics() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    client = TestClient(app)

    response = client.post(
        "/auth/login",
        headers={
            "X-CostFlow-Client-Version": "2.2.0",
            "X-CostFlow-Operation-Id": "op-login",
            "X-CostFlow-Diagnostics-Id": "diag-login",
        },
        json={"username": "bad", "password": "bad"},
    )

    assert response.status_code == 401
    event = repo.diagnostics[0]
    assert event.component == "auth.login"
    assert event.severity == "warning"
    assert event.operation_id == "op-login"
    assert event.diagnostics_id == "diag-login"
    assert event.context["outcome"] == "rejected"
    assert "password" not in event.context


def test_business_api_admin_lists_client_diagnostics_and_editor_is_denied() -> None:
    app = _app()
    client = TestClient(app)

    create = client.post(
        "/diagnostics/client-errors",
        headers=_headers(),
        json={
            "severity": "error",
            "component": "desktop.business_api",
            "message": "request failed",
            "context": {"machine_id": "machine-1", "app_version": "2.2.0"},
            "redacted": True,
        },
    )
    assert create.status_code == 200

    denied = client.get("/diagnostics/client-events", headers=_headers())
    assert denied.status_code == 403
    assert denied.json()["code"] == "admin_access_required"

    listed = client.get(
        "/diagnostics/client-events?machine_id=machine-1",
        headers=_admin_headers(),
    )

    assert listed.status_code == 200
    body = listed.json()
    assert body["items"][0]["component"] == "desktop.business_api"
    assert body["items"][0]["context"]["app_version"] == "2.2.0"


def test_business_api_report_snapshot_roundtrip() -> None:
    client = _client()

    payload = {
        "report_type": "dynamic",
        "title": "Project 1 Dynamic Report",
        "client_snapshot_id": "report-snapshot-roundtrip-1",
        "scope_type": "project",
        "scope_key": "project-1",
        "project_ids": ["project-1"],
        "generated_at": "2026-07-05 10:30",
        "source_snapshot_versions": {"cost_snapshot:project-1:current": "snap-001"},
        "payload": {"title": "Project 1 Dynamic Report", "projects": []},
    }
    create = client.post("/reports/generate-snapshot", headers=_headers(), json=payload)
    duplicate = client.post("/reports/generate-snapshot", headers=_headers(), json=payload)

    assert create.status_code == 200
    assert duplicate.status_code == 200
    body = create.json()
    assert duplicate.json()["report_id"] == body["report_id"]
    assert body["snapshot_version"].startswith("report_snapshot:")
    assert body["generated_by"] == "Tester"

    fetch = client.get(f"/reports/{body['report_id']}", headers=_headers())

    assert fetch.status_code == 200
    assert fetch.json()["title"] == "Project 1 Dynamic Report"
    assert fetch.json()["source_snapshot_versions"] == {
        "cost_snapshot:project-1:current": "snap-001"
    }


def test_business_api_report_snapshot_list_supports_filters_and_paging() -> None:
    client = _client()
    for index, report_type in enumerate(("dynamic", "post_eval"), start=1):
        response = client.post(
            "/reports/generate-snapshot",
            headers=_headers(),
            json={
                "report_type": report_type,
                "title": f"Report {index}",
                "client_snapshot_id": f"report-list-{index}",
                "scope_type": "project",
                "scope_key": "project-1",
                "project_ids": ["project-1"],
                "generated_at": f"2026-07-05 10:3{index}",
                "payload": {"title": f"Report {index}"},
            },
        )
        assert response.status_code == 200

    listed = client.get(
        "/reports?report_type=dynamic&project_ids=project-1&limit=1&offset=0",
        headers=_headers(),
    )

    assert listed.status_code == 200
    body = listed.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["report_type"] == "dynamic"
    assert body["items"][0]["title"] == "Report 1"
    assert body["limit"] == 1
    assert body["has_more"] is False


def test_business_api_report_snapshot_list_allows_non_hidden_cross_project_read() -> None:
    client = _client()

    response = client.get("/reports?project_ids=project-2", headers=_headers())

    assert response.status_code == 200
    assert response.json()["items"] == []


def test_business_api_report_snapshot_enforces_project_access() -> None:
    client = _client()

    response = client.post(
        "/reports/generate-snapshot",
        headers=_headers(),
        json={
            "report_type": "dynamic",
            "title": "Denied Report",
            "client_snapshot_id": "report-denied-1",
            "project_ids": ["project-2"],
            "payload": {"title": "Denied Report"},
        },
    )

    assert response.status_code == 403
    assert response.json()["code"] == "project_access_denied"


def test_business_api_report_snapshot_missing_row_returns_404() -> None:
    client = _client()

    response = client.get("/reports/missing-report", headers=_headers())

    assert response.status_code == 404
    assert response.json()["code"] == "report_snapshot_not_found"


def test_business_api_repository_selection_respects_config(tmp_path) -> None:
    default_app = _app()
    sqlite_settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=str(tmp_path / "bridge.db"),
    )
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_db_dsn="postgresql://example",
    )
    sqlite_app = create_app(sqlite_settings, auth_backend=FakeAuthBackend())
    postgres_app = create_app(settings, auth_backend=FakeAuthBackend())

    assert default_app.state.repository.__class__.__name__ == "InMemoryBusinessRepository"
    assert sqlite_app.state.repository.__class__.__name__ == "SQLiteBusinessRepository"
    assert postgres_app.state.repository.__class__.__name__ == "PostgresBusinessRepository"


def test_postgres_business_repository_implements_production_contract_methods() -> None:
    from business_api.postgres_repository import PostgresBusinessRepository

    for name in (
        "commit_mutation",
        "import_source",
        "permission_rules",
        "project_type",
        "project_cost_owner",
        "run_queued_compute_jobs",
        "queue_counts",
        "get_compute_job",
        "list_compute_jobs",
        "create_report_snapshot",
        "get_report_snapshot",
        "list_report_snapshots",
    ):
        assert callable(getattr(PostgresBusinessRepository, name, None)), name


def _speed_lark_upload(request_no: str = "REQ-1"):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for idx, sheet_name in enumerate(SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]):
        sheet = workbook.create_sheet(sheet_name)
        sheet.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
        if idx == 0:
            sheet.append([request_no, "Approved"] + [""] * 127)
    payload = BytesIO()
    workbook.save(payload)
    return (
        "speed.xlsx",
        payload.getvalue(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _post_raw_file_import(
    client: TestClient,
    *,
    headers: dict[str, str],
    import_type: str,
    idempotency_key: str,
    upload: tuple[str, bytes, str],
    base_revision: int = 0,
    import_mode: str = "incremental",
):
    filename, payload, _content_type = upload
    raw_headers = dict(headers)
    raw_headers.update(
        {
            "X-CostFlow-Org-Id": "local",
            "X-CostFlow-Import-Type": import_type,
            "X-CostFlow-Filename": filename,
            "X-CostFlow-Project-Ids": "",
            "X-CostFlow-Base-Revision": str(base_revision),
            "Idempotency-Key": idempotency_key,
            "X-CostFlow-Import-Mode": import_mode,
        }
    )
    return client.post("/imports/files", headers=raw_headers, content=payload)


def _confirm_raw_file_import(
    client: TestClient,
    *,
    headers: dict[str, str],
    preview: dict[str, object],
    base_revision: int,
):
    return client.post(
        f"/imports/files/{preview['run_id']}/confirm",
        headers=headers,
        json={
            "preview_token": preview["preview_token"],
            "base_revision": base_revision,
        },
    )


def test_business_api_file_import_allows_editor_by_default() -> None:
    app = _app()
    client = TestClient(app)

    response = _post_raw_file_import(
        client,
        headers=_headers(),
        import_type="source_speed_lark",
        idempotency_key="requires-admin-import-1",
        upload=_speed_lark_upload("REQ-1"),
    )

    assert response.status_code == 200
    preview = response.json()
    assert preview["status"] == "awaiting_confirmation"
    assert preview["run_id"]
    assert preview["preview_token"]
    assert app.state.repository.source_imports == {}

    confirmed = _confirm_raw_file_import(
        client,
        headers=_headers(),
        preview=preview,
        base_revision=0,
    )
    replay = _confirm_raw_file_import(
        client,
        headers=_headers(),
        preview=preview,
        base_revision=0,
    )

    assert confirmed.status_code == 200
    assert confirmed.json()["revision"] == 1
    assert replay.json() == confirmed.json()
    assert len(app.state.repository.source_imports) == 1


def test_business_api_file_import_respects_import_deny_rule() -> None:
    app = _app()
    repo: InMemoryBusinessRepository = app.state.repository
    repo.user_permission_rules[("user-1", "import_source_data")] = [
        PermissionRule(action="import_source_data", effect="deny")
    ]
    client = TestClient(app)

    response = _post_raw_file_import(
        client,
        headers=_headers(),
        import_type="source_speed_lark",
        idempotency_key="deny-rule-import-1",
        upload=_speed_lark_upload("REQ-1"),
    )

    assert response.status_code == 403
    assert response.json()["code"] == "business_permission_denied"


def test_business_api_file_import_is_idempotent_and_advances_revision() -> None:
    client = _client()

    before = client.get(
        "/source/revisions?source_kind=source_rows&source_key=speed_lark",
        headers=_admin_headers(),
    )
    assert before.status_code == 200
    assert before.json()["revision"] == 0

    duplicate_upload = _speed_lark_upload("REQ-1")
    first = _post_raw_file_import(
        client,
        headers=_admin_headers(),
        import_type="source_speed_lark",
        idempotency_key="source-import-idempotent-1",
        upload=duplicate_upload,
    )
    duplicate_preview_response = _post_raw_file_import(
        client,
        headers=_admin_headers(),
        import_type="source_speed_lark",
        idempotency_key="source-import-idempotent-1",
        upload=duplicate_upload,
    )

    assert first.status_code == 200
    assert duplicate_preview_response.status_code == 200
    first_preview = first.json()
    duplicate_preview = duplicate_preview_response.json()
    assert first_preview["status"] == "awaiting_confirmation"
    assert duplicate_preview["status"] == "awaiting_confirmation"
    assert duplicate_preview["run_id"] == first_preview["run_id"]
    assert duplicate_preview["preview_token"] == first_preview["preview_token"]
    still_before_confirm = client.get(
        "/source/revisions?source_kind=source_rows&source_key=speed_lark",
        headers=_admin_headers(),
    )
    assert still_before_confirm.json()["revision"] == 0

    confirmed = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=first_preview,
        base_revision=0,
    )
    replay = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=first_preview,
        base_revision=0,
    )
    duplicate_confirm = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=duplicate_preview,
        base_revision=0,
    )
    assert confirmed.status_code == 200
    assert replay.json() == confirmed.json()
    assert duplicate_confirm.json()["revision"] == confirmed.json()["revision"]
    assert duplicate_confirm.json()["source_batch_id"] == confirmed.json()["source_batch_id"]
    repository = client.app.state.repository
    assert len(repository.jobs) == len(confirmed.json()["queued_jobs"])

    after = client.get(
        "/source/revisions?source_kind=source_rows&source_key=speed_lark",
        headers=_admin_headers(),
    )
    assert after.status_code == 200
    assert after.json()["revision"] == 1

    second = _post_raw_file_import(
        client,
        headers=_admin_headers(),
        import_type="source_speed_lark",
        idempotency_key="source-import-idempotent-2",
        upload=_speed_lark_upload("REQ-2"),
        base_revision=1,
    )
    assert second.status_code == 200
    second_preview = second.json()
    assert second_preview["status"] == "awaiting_confirmation"
    stale_confirm = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=second_preview,
        base_revision=0,
    )
    assert stale_confirm.status_code == 409
    assert stale_confirm.json()["code"] == "import_conflict"
    second_confirm = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=second_preview,
        base_revision=1,
    )
    assert second_confirm.status_code == 200
    assert second_confirm.json()["revision"] == 2


def test_business_api_exposes_current_business_file_import_revision() -> None:
    client = _client()

    revision = client.get(
        "/source/revisions?source_kind=file_import&source_key=vendor_master",
        headers=_admin_headers(),
    )

    assert revision.status_code == 200
    assert revision.json() == {
        "ok": True,
        "source_kind": "file_import",
        "source_key": "vendor_master",
        "revision": 0,
    }


def test_business_api_rejects_unknown_source_kind() -> None:
    client = _client()

    revision = client.get(
        "/source/revisions?source_kind=retired_source&source_key=retired.scope",
        headers=_admin_headers(),
    )
    assert revision.status_code == 400
    assert revision.json()["code"] == "unknown_source_kind"

    old_endpoint = client.post(
        "/source/import",
        headers=_admin_headers(),
        json={
            "source_kind": "retired_source",
            "source_key": "retired.scope",
            "base_revision": 0,
            "client_import_id": "retired-source-import",
            "source_detail": "dynamic.xlsx",
            "source_columns": ["Cost Code"],
            "matched_columns": {"cost_code": "Cost Code"},
            "rows": [{"cost_code": "04-02-0010", "dynamic_cost": 10.0}],
            "rows_skipped": 0,
        },
    )
    assert old_endpoint.status_code == 404

    response = client.post(
        "/imports/files",
        headers=_admin_headers(),
        data={
            "import_type": "retired_source",
            "client_import_id": "retired-source-import",
            "source_detail": "dynamic.xlsx",
        },
        files={"file": ("dynamic.xlsx", b"not-a-real-workbook", "application/octet-stream")},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_import_file"


def test_business_api_sqlite_bridge_source_import_defaults_incremental_and_snapshot_is_explicit(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "business-api-source-rows-bridge.db")
    db = open_db(db_path)
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
        business_read_db_path=db_path,
    )
    app = create_app(settings, auth_backend=FakeAuthBackend())
    client = TestClient(app)

    first = _post_raw_file_import(
        client,
        headers=_admin_headers(),
        import_type="source_speed_lark",
        idempotency_key="source-rows-import-1",
        upload=_speed_lark_upload("REQ-1"),
    )

    assert first.status_code == 200
    first_preview = first.json()
    assert first_preview["status"] == "awaiting_confirmation"
    assert first_preview["run_id"]
    assert first_preview["preview_token"]
    assert db.fetchone("SELECT COUNT(*) AS n FROM source_transactions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM source_import_batches")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM business_mutations")["n"] == 0

    first_confirm = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=first_preview,
        base_revision=0,
    )
    replay = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=first_preview,
        base_revision=0,
    )
    assert first_confirm.status_code == 200
    assert replay.json() == first_confirm.json()
    first_result = first_confirm.json()
    assert first_result["revision"] == 1
    assert first_result["source_batch_id"]
    assert first_result["rows_imported"] == 1
    assert first_result["rows_skipped"] == 0
    assert {item["job_type"] for item in first_result["queued_jobs"]} == {
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    }
    assert all(item["source_key"] == "speed_lark" for item in first_result["queued_jobs"])
    assert all(
        item["source_batch_id"] == first_result["source_batch_id"]
        for item in first_result["queued_jobs"]
    )
    assert db.fetchone("SELECT COUNT(*) AS n FROM flow_transactions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM source_transactions")["n"] == 1
    row = db.fetchone(
        "SELECT request_no FROM source_transactions WHERE source_key=?",
        ("speed_lark",),
    )
    assert row["request_no"] == "REQ-1"
    batch = db.fetchone(
        "SELECT source_key, rows_imported FROM source_import_batches WHERE source_batch_id=?",
        (first_result["source_batch_id"],),
    )
    assert batch["source_key"] == "speed_lark"
    assert batch["rows_imported"] == 1
    meta = db.fetchone(
        "SELECT detail, excel_path FROM data_source_meta WHERE source_key=?", ("speed_lark",)
    )
    assert meta["detail"] == "imported 1 source rows"
    assert meta["excel_path"] == "speed.xlsx"
    mutation = db.fetchone(
        "SELECT entity_type, entity_id FROM business_mutations WHERE entity_key=?",
        ("source_rows:speed_lark",),
    )
    assert mutation["entity_type"] == "source_rows"
    assert mutation["entity_id"] == "speed_lark"

    second = _post_raw_file_import(
        client,
        headers=_admin_headers(),
        import_type="source_speed_lark",
        idempotency_key="source-rows-import-2",
        upload=_speed_lark_upload("REQ-2"),
        base_revision=1,
    )

    assert second.status_code == 200
    second_preview = second.json()
    assert second_preview["status"] == "awaiting_confirmation"
    before_second_confirm = db.fetchone(
        "SELECT request_no FROM source_transactions WHERE source_key=?",
        ("speed_lark",),
    )
    assert before_second_confirm["request_no"] == "REQ-1"
    second_confirm = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=second_preview,
        base_revision=1,
    )
    assert second_confirm.status_code == 200
    second_result = second_confirm.json()
    assert second_result["revision"] == 2
    assert second_result["source_batch_id"] != first_result["source_batch_id"]
    rows = db.fetchall(
        "SELECT record_key, request_no FROM source_transactions WHERE source_key=? ORDER BY record_key",
        ("speed_lark",),
    )
    assert [item["request_no"] for item in rows] == ["REQ-1", "REQ-2"]
    assert db.fetchone("SELECT COUNT(*) AS n FROM flow_transactions")["n"] == 0

    snapshot = _post_raw_file_import(
        client,
        headers=_admin_headers(),
        import_type="source_speed_lark",
        idempotency_key="source-rows-import-3",
        upload=_speed_lark_upload("REQ-3"),
        base_revision=2,
        import_mode="snapshot",
    )
    snapshot_preview = snapshot.json()
    snapshot_confirm = _confirm_raw_file_import(
        client,
        headers=_admin_headers(),
        preview=snapshot_preview,
        base_revision=2,
    )
    assert snapshot_confirm.status_code == 200
    rows = db.fetchall(
        "SELECT request_no FROM source_transactions WHERE source_key=? ORDER BY record_key",
        ("speed_lark",),
    )
    assert [item["request_no"] for item in rows] == ["REQ-3"]


def test_business_api_phase1_sql_declares_required_tables() -> None:
    sql = Path("business_api/sql/001_phase1_schema.sql").read_text(encoding="utf-8")

    for table in (
        "business_revisions",
        "business_mutations",
        "business_compute_jobs",
        "business_diagnostics",
    ):
        assert f"create table if not exists {table}" in sql
    assert "project_ids jsonb not null default '[]'::jsonb" in sql
    assert "client_mutation_id text not null default ''" in sql
    assert "actor_session_id text not null default ''" in sql
    assert "idempotency_key text not null default ''" in sql

    sql_report = Path("business_api/sql/002_report_snapshots.sql").read_text(encoding="utf-8")
    assert "create table if not exists business_report_snapshots" in sql_report
    assert "client_snapshot_id text not null default ''" in sql_report
    assert "actor_session_id text not null default ''" in sql_report
    assert "idempotency_key text not null default ''" in sql_report

    sql_source_meta = Path("business_api/sql/003_data_source_meta.sql").read_text(encoding="utf-8")
    assert "create table if not exists data_source_meta" in sql_source_meta
    assert "external_cost_snapshots" not in sql_source_meta
    sql_drop_external_costs = Path(
        "business_api/sql/012_drop_external_cost_snapshots.sql"
    ).read_text(encoding="utf-8")
    assert "drop table if exists external_cost_snapshots" in sql_drop_external_costs

    sql_compute_job_scope = Path("business_api/sql/004_compute_job_source_scope.sql").read_text(
        encoding="utf-8"
    )
    assert "source_key" in sql_compute_job_scope
    assert "source_batch_id" in sql_compute_job_scope
    sql_compute_job_context = Path(
        "business_api/sql/005_compute_job_source_import_context.sql"
    ).read_text(encoding="utf-8")
    assert "source_detail" in sql_compute_job_context
    assert "rows_imported" in sql_compute_job_context
    assert "rows_skipped" in sql_compute_job_context
    sql_source_rows = Path("business_api/sql/007_source_row_imports.sql").read_text(
        encoding="utf-8"
    )
    assert "create table if not exists source_import_batches" in sql_source_rows
    assert "create table if not exists source_transactions" in sql_source_rows
    sql_write_contract = Path(
        "business_api/sql/010_business_mutation_write_contract.sql"
    ).read_text(encoding="utf-8")
    assert "add column if not exists client_mutation_id" in sql_write_contract
    assert "add column if not exists actor_session_id" in sql_write_contract
    assert "idx_business_mutations_idempotency_key" in sql_write_contract
    sql_report_write_contract = Path(
        "business_api/sql/011_report_snapshot_write_contract.sql"
    ).read_text(encoding="utf-8")
    assert "add column if not exists client_snapshot_id" in sql_report_write_contract
    assert "add column if not exists actor_session_id" in sql_report_write_contract
    assert "idx_business_report_snapshots_idempotency_key" in sql_report_write_contract


def test_custom_project_cells_schedule_rollup_without_affecting_metrics():
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest

    graph = ImpactGraph()
    for identity, jobs in (
        ("project_info:project-1:custom_note", ["recalculate_project_rollups"]),
        ("cost_summary:project-1:custom_note", ["recalculate_project_rollups"]),
        ("metrics:code-123:mx_benchmark", []),
        ("metrics:contract-123:mc_benchmark", []),
        (None, []),
    ):
        command = MutationDryRunRequest(operation="upsert", entity_type="custom_cell_value",
                                        entity_id=identity, client_mutation_id="custom-cell-test",
                                        payload={"new_value": "test"})
        assert graph.resolve_mutation(command).compute_jobs == jobs


def test_custom_mutation_uses_the_revision_for_its_own_view():
    from business_api.runtime_snapshots import _add_custom_mutations

    native = {"custom_columns": [{"column_key": "custom_note"}], "entity_revisions": {
        "project_info:project-1:custom_note": 2,
        "cost_summary:project-1:custom_note": 7,
    }}
    for view, expected in (("project_info", 2), ("cost_summary", 7)):
        descriptors = {}
        _add_custom_mutations(descriptors, view, "project-1", native)
        assert descriptors["custom_note"]["expected_revision"] == expected

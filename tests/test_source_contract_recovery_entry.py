"""Actual application authentication and recovery request boundary, without PG."""

import asyncio

import httpx
import pytest

from business_api import source_contract_recovery_router as router
from business_api.app import create_app
from business_api.auth import AuthError
from business_api.config import Settings
from business_api.models import UserContext
from business_api.permissions import PermissionRule
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.sessions import SessionCheckError

REBUILD = "a" * 64
PATH = f"/imports/contracts/rebuilds/{REBUILD}"
HEADERS = {"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "session",
           "Idempotency-Key": "recover-one", "X-CostFlow-Client-Version": "2.4.26"}


class Auth:
    def __init__(self, user=None):
        self.user = user or UserContext(user_id="operator", role="admin")

    async def user_from_bearer(self, token):
        if token != "valid":
            raise AuthError("invalid")
        return self.user


class Sessions:
    active = True

    async def require_active(self, *, user, session_id):
        if not self.active or session_id != "session":
            raise SessionCheckError("session_revoked", "Session revoked")


def app_with_repository(repository=None, *, auth=None, sessions=None, denied=False):
    app = create_app(Settings(supabase_anon_key="test"),
                     auth_backend=auth or Auth(), session_checker=sessions or Sessions())
    if repository is None:
        # Concrete repository, but no database is opened in these boundary tests.
        repository = PostgresBusinessRepository("postgresql://unused")

        async def permission_rules(**kwargs):
            return [PermissionRule("import_contract_ledger", "deny")] if denied else []

        repository.permission_rules = permission_rules
    app.state.repository = repository
    return app


async def request(app, method="POST", *, headers=None, body=None, path=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path or (PATH + "/restore" if method == "POST" else PATH),
                                    headers=headers or HEADERS,
                                    json={"base_revision": 4} if body is None and method == "POST" else body)


@pytest.mark.parametrize("case,expected", [
    ("missing_bearer", 401), ("invalid_bearer", 401), ("revoked_session", 401),
    ("missing_session", 401), ("editor", 403), ("guest", 403), ("other_org", 403),
    ("forced_password", 403), ("local_actor", 403), ("permission_denied", 403),
])
def test_actual_app_denies_recovery_before_service(monkeypatch, case, expected):
    auth, sessions = Auth(), Sessions()
    headers = dict(HEADERS)
    if case == "missing_bearer":
        headers.pop("Authorization")
    elif case == "invalid_bearer":
        headers["Authorization"] = "Bearer invalid"
    elif case == "revoked_session":
        sessions.active = False
    elif case == "missing_session":
        headers.pop("X-CostFlow-Actor-Session-Id")
    elif case in {"editor", "guest"}:
        auth.user.role = case
    elif case == "other_org":
        auth.user.org_id = "other"
    elif case == "forced_password":
        auth.user.force_password_change = True
    elif case == "local_actor":
        auth.user.user_id = "local"
    calls = []

    async def service(*args, **kwargs):
        calls.append(1)
        return {}

    monkeypatch.setattr(router, "recover_contract_replacement", service)
    monkeypatch.setattr(router, "read_recovery_status", service)
    app = app_with_repository(auth=auth, sessions=sessions, denied=case == "permission_denied")
    assert asyncio.run(request(app, headers=headers)).status_code == expected
    assert asyncio.run(request(app, "GET", headers=headers)).status_code == expected
    assert not calls


def test_actual_entry_passes_server_actor_and_rechecks_current_authority(monkeypatch):
    auth, sessions = Auth(), Sessions()
    app = app_with_repository(auth=auth, sessions=sessions)
    calls = []

    async def service(repository, rebuild_id, **kwargs):
        assert repository is app.state.repository and rebuild_id == REBUILD
        assert kwargs["user"] is auth.user and kwargs["session_id"] == "session"
        assert kwargs["idempotency_key"] == "recover-one" and kwargs["base_revision"] == 4
        assert kwargs["impact"].operation == "restore"
        await kwargs["reauthorize"]()
        calls.append(1)
        return {"status": "restored", "requires_reprojection": True}

    monkeypatch.setattr(router, "recover_contract_replacement", service)
    response = asyncio.run(request(app))
    assert response.status_code == 200 and response.json()["requires_reprojection"]
    assert response.headers["cache-control"] == "no-store"
    assert calls == [1]

    async def revoked(*args, **kwargs):
        sessions.active = False
        await kwargs["reauthorize"]()
        pytest.fail("revoked session reached mutation")

    monkeypatch.setattr(router, "recover_contract_replacement", revoked)
    assert asyncio.run(request(app)).status_code == 401


@pytest.mark.parametrize("body", [
    {"base_revision": 4, "user": {"role": "super_admin"}},
    {"base_revision": 4, "before_snapshot": {}},
    {"base_revision": True}, {"base_revision": -1}, {"base_revision": "4"},
])
def test_actual_entry_rejects_client_actor_snapshot_and_invalid_revision(body):
    assert asyncio.run(request(app_with_repository(), body=body)).status_code == 422


def test_missing_idempotency_and_unwired_storage_fail_closed(monkeypatch):
    app = app_with_repository()
    headers = dict(HEADERS)
    headers.pop("Idempotency-Key")
    assert asyncio.run(request(app, headers=headers)).status_code == 400
    app = create_app(Settings(supabase_anon_key="test"), auth_backend=Auth(), session_checker=Sessions())
    assert asyncio.run(request(app)).status_code == 503


def test_actual_entry_sanitizes_unknown_failure_and_preserves_readback(monkeypatch):
    app = app_with_repository()

    async def failure(*args, **kwargs):
        raise RuntimeError("private journal / database connection details")

    async def status(*args, **kwargs):
        return {"status": "restored", "recovery": {"audit_id": "saved"}}

    monkeypatch.setattr(router, "recover_contract_replacement", failure)
    monkeypatch.setattr(router, "read_recovery_status", status)
    response = asyncio.run(request(app))
    assert response.status_code == 503 and "outcome_unconfirmed" in response.text
    assert "private journal" not in response.text
    response = asyncio.run(request(app, "GET"))
    assert response.status_code == 200 and response.json()["recovery"]["audit_id"] == "saved"


def test_recovery_publishes_all_retained_editor_input_keys():
    from business_api.source_contract_rebuild import recovery_input_revision_rows

    assert recovery_input_revision_rows("cloud_contract_row_overrides", [{"row_id": "leaf", "revision": 8}]) == [
        ("contract_row_override:leaf", 8)]
    assert recovery_input_revision_rows("split_rows", [{"row_id": "leaf", "revision": 9}]) == [
        ("split_row:leaf", 9)]
    assert recovery_input_revision_rows("cloud_custom_cell_values", [
        {"view_key": "contract_ledger", "row_key": "contract", "column_key": "recognized_vendor_id", "revision": 10},
    ]) == [("contract_vendor_resolution_override:contract", 10),
           ("custom_cell_value:contract_ledger:contract:recognized_vendor_id", 10)]


@pytest.mark.parametrize("mode", ["pending", "success", "revoked", "unknown"])
def test_replacement_job_entry_current_session_and_no_replay(monkeypatch, mode):
    sessions = Sessions()
    app = app_with_repository(sessions=sessions)
    calls = []

    async def service(repository, rebuild_id, **kwargs):
        calls.append(kwargs["job_id"])
        assert rebuild_id == REBUILD and kwargs["run_id"] == "00000000-0000-0000-0000-000000000001"
        if mode == "revoked":
            sessions.active = False
        await kwargs["reauthorize"]()
        if mode == "unknown":
            raise TimeoutError("lost acknowledgement")
        return {"status": "succeeded" if mode == "success" else "pending"}

    monkeypatch.setattr(router, "run_replacement_job", service)
    response = asyncio.run(request(app, path=PATH + "/jobs/run-once", body={
        "run_id": "00000000-0000-0000-0000-000000000001", "job_id": "one"}))
    assert response.status_code == (401 if mode == "revoked" else 503 if mode == "unknown" else 200)
    if response.status_code == 200:
        assert response.json()["status"] == ("succeeded" if mode == "success" else "pending")
    assert calls == ["one"]


@pytest.mark.parametrize("body", [
    {}, {"run_id": "00000000-0000-0000-0000-000000000001", "job_id": ""},
    {"run_id": "00000000-0000-0000-0000-000000000001", "job_id": "one", "job_ids": []},
])
def test_replacement_job_entry_refuses_general_queue(body):
    assert asyncio.run(request(app_with_repository(), path=PATH + "/jobs/run-once", body=body)).status_code == 422


@pytest.mark.parametrize("case", ["valid", "upsert", "scheduled", "foreign", "journal", "owner", "duplicate", "pending", "revoked", "scheduled_request", "source_binding", "source_hash", "old_job", "parsed_kind", "parsed_type", "result_type", "result_entity", "result_rebuild", "journal_actor", "claimed_op", "claimed_diag"])
def test_replacement_job_helper_binds_durable_authority(monkeypatch, case):
    from types import SimpleNamespace

    from business_api import compute_projection_jobs as jobs
    from business_api import source_contract_recovery as recovery
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.source_contract_import import digest
    from business_api.source_contract_rebuild import TABLES, ledger_snapshot_hash, replacement_id
    snapshot = {table: [{"fixture": table}] for table in TABLES}
    before_hash = digest(snapshot)
    expected_hash = ledger_snapshot_hash(snapshot)
    assert before_hash != expected_hash
    metadata = {"mode": "replace_all_recoverable", "source_hash": "a" * 64, "expected_ledger_hash": expected_hash}
    rebuild = replacement_id(metadata)
    job = {"job_id": "one", "job_type": "recalculate_contract_rollups", "audit_id": "audit",
           "operation_id": "operation", "diagnostics_id": "diagnostics", "request_scope": {}}
    saved = {"status": "succeeded", "preview_metadata": {"request": {"import_type": "contract_ledger"}},
             "parsed_state": {"source_metadata": metadata, "source_kind": "verified_lark_contract_capture",
                              "import_type": "contract_ledger", "entity_type": "contract_ledger"},
             "result": {"audit_id": "audit", "operation_id": "operation", "diagnostics_id": "diagnostics",
                        "queued_jobs": [dict(job)], "import_type": "contract_ledger", "entity_type": "contract_ledger",
                        "contract_rebuild": {"rebuild_id": rebuild}}}
    if case == "upsert":
        metadata["mode"] = "upsert"
    if case == "scheduled":
        job["request_scope"] = {"source_schedule_import": {}}
    if case == "owner":
        job["operation_id"] = "other"
    if case == "scheduled_request":
        saved["preview_metadata"]["request"]["scheduled_authorization"] = {}
    if case == "source_binding":
        saved["preview_metadata"]["request"]["source_binding"] = {}
    if case == "source_hash":
        metadata["source_hash"] = "c" * 64
    if case == "old_job":
        job["job_id"] = "old"
    if case == "duplicate":
        saved["result"]["queued_jobs"] *= 2

    if case == "parsed_kind":
        saved["parsed_state"]["source_kind"] = "unverified"
    if case == "parsed_type":
        saved["parsed_state"]["entity_type"] = "other"
    if case == "result_type":
        saved["result"]["import_type"] = "other"
    if case == "result_entity":
        saved["result"]["entity_type"] = "other"
    if case == "result_rebuild":
        saved["result"]["contract_rebuild"]["rebuild_id"] = "other"

    class Connection:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        def cursor(self): return self
        def connection(self): return self
        async def rollback(self): pass
        async def execute(self, query, params):
            self.query = query
        async def fetchone(self):
            if "source_contract_rebuilds" in self.query:
                return {"status": "restored" if case == "journal" else "applied", "source_hash": "a" * 64, "before_hash": before_hash, "before_snapshot": snapshot, "actor_user_id": "other" if case == "journal_actor" else "operator"}
            return {"status": "queued"}
        async def fetchall(self): return [{**job, "scheduled": "source_schedule_import" in job["request_scope"]}]

    repo = PostgresBusinessRepository("postgresql://unused")
    repo._pool = Connection()
    async def permission(**kwargs): return []
    repo.permission_rules = permission
    async def load(*args, **kwargs): return saved
    monkeypatch.setattr(PostgresImportLifecycleStore, "load", load)
    calls = []
    async def reauthorize():
        calls.append("auth")
        if case == "revoked" and len(calls) > 1:
            raise recovery.RecoveryRejected(401, "account_changed")
    async def execute(conn, **kwargs):
        assert kwargs["target_job_ids"] == ("one",) and kwargs["max_jobs"] == 1
        claimed = dict(job)
        if case == "claimed_op":
            claimed["operation_id"] = "other"
        if case == "claimed_diag":
            claimed["diagnostics_id"] = "other"
        await kwargs["authorize_job"](conn, claimed)
        return SimpleNamespace(attempted=0 if case == "pending" else 1, completed=0 if case == "pending" else 1,
                               failed=0, model_dump=lambda: {})
    monkeypatch.setattr(jobs, "run_compute_projection_jobs", execute)
    action = recovery.run_replacement_job(repo, rebuild, run_id="00000000-0000-0000-0000-000000000001",
        job_id="foreign" if case == "foreign" else "one", user=UserContext(user_id="operator", role="admin"),
        session_id="session", reauthorize=reauthorize)
    if case not in {"valid", "pending"}:
        with pytest.raises(recovery.RecoveryRejected):
            asyncio.run(action)
    else:
        result = asyncio.run(action)
        assert result["status"] == ("pending" if case == "pending" else "succeeded")
        assert len(calls) == 2

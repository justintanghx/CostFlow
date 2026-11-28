"""In-process, network-free contract for the dedicated SFH reader/writer seam."""
import asyncio
import hashlib
import importlib
import json
from types import SimpleNamespace

import httpx
import pytest

from business_api.auth import (
    AuthBackendUnavailable,
    AuthError,
    ScheduledSfhActorRevoked,
    SupabaseAuthBackend,
)
from business_api.config import Settings

admin = importlib.import_module("admin_service.app")
ACTOR = "d66d5218-f800-490b-bdff-22f5ab83b220"
WRONG = "fd9c3cea-8276-44dc-b9a4-ace1deec248a"
SYNTHETIC_KEY = "ab" * 32
VENDOR_KEY = "cd" * 32

@pytest.mark.parametrize("source_id", ["payment", "speed_lark"])
def test_native_actor_check_uses_exact_source_and_fails_closed_on_old_admin(tmp_path, source_id):
    key = tmp_path / "native-actor.synthetic"
    key.write_text(SYNTHETIC_KEY)
    settings = Settings(supabase_anon_key="test",
                        sfh_identity_read_url="https://isolated.test/internal/source-identities/sfh/current",
                        sfh_identity_peer_origin="https://isolated.test",
                        sfh_identity_read_token_file=str(key), sfh_identity_actor_id=ACTOR)
    seen = []

    def old_admin(request):
        assert request.url.path == "/internal/source-identities/sfh/current"
        assert request.headers["X-CostFlow-Source-Identity-Token"] == SYNTHETIC_KEY
        seen.append(json.loads(request.content))
        return httpx.Response(403, json={"detail": {"code": "source_identity_scope_denied"}})

    async def scenario():
        backend = SupabaseAuthBackend(settings)
        await backend._client.aclose()
        backend._client = httpx.AsyncClient(transport=httpx.MockTransport(old_admin))
        async with backend._client:
            with pytest.raises(AuthError):
                await backend.current_native_user_by_id(source_id, WRONG)
            with pytest.raises(AuthBackendUnavailable):
                await backend.current_native_user_by_id(source_id, ACTOR)
        assert seen == [{"source_id": source_id, "user_id": ACTOR, "org_id": "local"}]

    asyncio.run(scenario())


def sha(word):
    return hashlib.sha256(word.encode("ascii")).hexdigest()

@pytest.mark.parametrize("revoked", ["role", "wrong_org", "org_missing", "blocked", "deleted", "forced"])
def test_sfh_uses_only_bound_current_actor_and_revocation(monkeypatch, tmp_path, revoked):
    sfh = tmp_path / "sfh.synthetic"
    vendor = tmp_path / "vendor.synthetic"
    sfh.write_text(SYNTHETIC_KEY)
    vendor.write_text(VENDOR_KEY)
    monkeypatch.setattr(admin, "SOURCE_IDENTITY_SFH_ACTOR_ID", ACTOR)
    monkeypatch.setattr(admin, "SOURCE_IDENTITY_SFH_TOKEN_SHA256", sha(SYNTHETIC_KEY))
    monkeypatch.setattr(admin, "SOURCE_IDENTITY_READ_TOKEN_SHA256", sha(VENDOR_KEY))
    monkeypatch.setattr(admin, "SERVICE_ROLE_KEY", "pure-test-no-network")

    imports = {"id": ACTOR, "user_metadata": {}, "app_metadata": {"role": "admin", "org_id": "local"}}
    authoritative = []
    def fake_gotrue(req):
        authoritative.append(req.url.path)
        assert req.url.path.endswith("/admin/users/" + ACTOR)
        return httpx.Response(200, json=imports)
    owned_gotrue = httpx.MockTransport(fake_gotrue)
    original_reader = admin.current_user_by_id
    async def test_transport(uid, **kw):
        return await original_reader(uid, transport=owned_gotrue, **kw)
    monkeypatch.setattr(admin, "current_user_by_id", test_transport)

    async def scenario():
        backend = SupabaseAuthBackend(Settings(
            supabase_anon_key="test",
            source_identity_read_url="https://isolated.test/internal/source-identities/current",
            source_identity_read_token_file=str(vendor),
            sfh_identity_read_url="https://isolated.test/internal/source-identities/sfh/current",
            sfh_identity_peer_origin="https://isolated.test",
            sfh_identity_read_token_file=str(sfh), sfh_identity_actor_id=ACTOR))
        await backend._client.aclose()
        seen = []
        route = httpx.ASGITransport(app=admin.app)
        async def binding(request):
            key = request.headers["X-CostFlow-Source-Identity-Token"]
            seen.append((request.url.path, key, json.loads(request.content)))
            return await route.handle_async_request(request)
        class Boundary(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return await binding(request)
        backend._client = httpx.AsyncClient(transport=Boundary(), follow_redirects=False)
        async with backend._client as client:
            assert backend.current_identity_source_ids == frozenset({"vendor_master", "sfh_contracts"})
            user = await backend.current_sfh_user_by_id(ACTOR)
            assert user.role == "admin" and user.org_id == "local" and user.user_id == ACTOR
            assert seen == [("/internal/source-identities/sfh/current", SYNTHETIC_KEY,
                {"source_id":"sfh_contracts","org_id":"local","user_id":ACTOR})]
            with pytest.raises(AuthError, match="does not match"):
                await backend.current_sfh_user_by_id(WRONG)
            assert len(seen) == len(authoritative) == 1

            endpoint = "https://isolated.test/internal/source-identities/sfh/current"
            body = {"source_id":"sfh_contracts","org_id":"local","user_id":ACTOR}
            for patch in ({"source_id":"vendor_master"}, {"org_id":"foreign"}, {"user_id":WRONG}):
                response = await client.post(endpoint, headers={"X-CostFlow-Source-Identity-Token":SYNTHETIC_KEY},
                                             json=body | patch)
                assert response.status_code == 403
            assert (await client.post(endpoint, headers={"X-CostFlow-Source-Identity-Token":VENDOR_KEY}, json=body)).status_code == 401
            assert len(authoritative) == 1
            # The legacy vendor credential still has exactly its previous route/scope.
            legacy = await backend.current_user_by_id(ACTOR)
            assert legacy == user and seen[-1][0].endswith("/source-identities/current")
            assert seen[-1][1] == VENDOR_KEY and seen[-1][2]["source_id"] == "vendor_master"
            assert len(authoritative) == 2
            for source_id in ("payment", "speed_lark"):
                assert await backend.current_native_user_by_id(source_id, ACTOR) == user
                assert seen[-1] == (endpoint.replace("https://isolated.test", ""), SYNTHETIC_KEY,
                                    body | {"source_id": source_id})
                for patch in ({"org_id": "foreign"}, {"user_id": WRONG}):
                    response = await client.post(endpoint, headers={"X-CostFlow-Source-Identity-Token": SYNTHETIC_KEY},
                                                 json=body | {"source_id": source_id} | patch)
                    assert response.status_code == 403
            assert len(authoritative) == 4

            if revoked == "role":
                imports["app_metadata"]["role"] = "editor"
            elif revoked == "wrong_org":
                imports["app_metadata"]["org_id"] = "foreign"
            elif revoked == "org_missing":
                del imports["app_metadata"]["org_id"]
            elif revoked == "blocked":
                imports["banned_until"] = "2999-01-01T00:00:00Z"
            elif revoked == "deleted":
                imports["deleted_at"] = "2025-01-01T00:00:00Z"
            else:
                imports["user_metadata"]["force_password_change"] = True
            for source_id in ("payment", "speed_lark"):
                with pytest.raises(AuthError):
                    await backend.current_native_user_by_id(source_id, ACTOR)
            with pytest.raises(AuthError) as err:
                await backend.current_sfh_user_by_id(ACTOR)
            if revoked == "org_missing":
                assert type(err.value) is AuthBackendUnavailable
                assert err.value.code == "backend_current_identity_unavailable"
            else:
                assert type(err.value) is ScheduledSfhActorRevoked and err.value.actor_id == ACTOR
            assert len(authoritative) == 7
            monkeypatch.setattr(admin, "SOURCE_IDENTITY_SFH_TOKEN_SHA256", sha(VENDOR_KEY))
            response = await client.post(endpoint, headers={"X-CostFlow-Source-Identity-Token":VENDOR_KEY}, json=body)
            assert response.status_code == 503 and len(authoritative) == 7
    asyncio.run(scenario())

def test_sfh_scope_requires_fixed_endpoint_and_distinct_file(monkeypatch, tmp_path):
    token_file = tmp_path / "same.synthetic"
    token_file.write_text(SYNTHETIC_KEY)
    async def scenario():
        for url in ("https://isolated.test/internal/source-identities/current",
                    "https://isolated.test/internal/source-identities/sfh/current"):
            auth = SupabaseAuthBackend(Settings(supabase_anon_key="test",
                source_identity_read_token_file=str(token_file),
                sfh_identity_read_url=url, sfh_identity_peer_origin="https://isolated.test",
                sfh_identity_read_token_file=str(token_file),
                sfh_identity_actor_id=ACTOR))
            try:
                assert not auth.sfh_identity_reader_ready
                assert auth.current_identity_source_ids == frozenset({"vendor_master"})
            finally:
                await auth.close()
    asyncio.run(scenario())

@pytest.mark.parametrize("url,peer", [
    ("https://other.test/internal/source-identities/sfh/current", "https://isolated.test"),
    ("http://isolated.test/internal/source-identities/sfh/current", "http://isolated.test"),
    ("https://isolated.test:8443/internal/source-identities/sfh/current", "https://isolated.test"),
    ("https://isolated.test/internal/source-identities/sfh/current", ""),
])
def test_sfh_refuses_unapproved_or_cleartext_peer(tmp_path, url, peer):
    token_file = tmp_path / "sfh.synthetic"
    token_file.write_text(SYNTHETIC_KEY)
    async def scenario():
        backend = SupabaseAuthBackend(Settings(supabase_anon_key="test",
            sfh_identity_read_url=url, sfh_identity_peer_origin=peer,
            sfh_identity_read_token_file=str(token_file), sfh_identity_actor_id=ACTOR))
        try:
            assert not backend.sfh_identity_reader_ready
            with pytest.raises(AuthError) as denied:
                await backend.current_sfh_user_by_id(ACTOR)
            assert denied.value.code == "backend_current_identity_unwired"
        finally:
            await backend.close()
    asyncio.run(scenario())


def test_sfh_writer_rechecks_current_import_acl_not_vendor_or_saved_role(monkeypatch):
    import business_api.api_source_nightly_schedule as sched
    from tests.test_source_contract_sync import USER, parse, setup_boundary
    monkeypatch.setenv("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "1")
    monkeypatch.setenv("BUSINESS_API_LARK_API_SYNC_ENABLED", "1")
    monkeypatch.setenv("BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED", "1")
    monkeypatch.setenv("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "1")
    repo, schedule, cursor, cap = setup_boundary()
    async def forbidden(_):
        raise AssertionError("SFH must never use the vendor identity reader")
    schedule.current_actor_resolver = forbidden
    current = []
    real = schedule.sfh_actor_resolver
    async def inspect(uid):
        current.append(uid)
        return await real(uid)
    schedule.sfh_actor_resolver = inspect
    check = []
    async def revoked(actual_repo, user, *, action):
        assert actual_repo is repo and user == USER
        check.append(action)
        return SimpleNamespace(allowed=False)
    monkeypatch.setattr(sched, "check_business_permission", revoked)
    with pytest.raises(ValueError, match="authorization_denied"):
        asyncio.run(cap.require_authorized(repo, user=USER, parsed=parse(), cursor=cursor))
    assert current == [USER.user_id] and check == ["import_contract_ledger"]


@pytest.mark.parametrize("status,body", [
    (401, {"detail":{"code":"source_identity_reader_unauthorized"}}),
    (403, {"detail":{"code":"source_identity_scope_denied"}}),
    (404, {"detail":{"code":"sfh_current_actor_revoked"}}),
    (503, {"detail":{"code":"current_identity_unavailable"}}),
])
def test_sfh_transport_or_scope_failure_is_not_positive_revocation(tmp_path, status, body):
    token_file = tmp_path / "sfh.synthetic"
    token_file.write_text(SYNTHETIC_KEY)
    async def scenario():
        backend = SupabaseAuthBackend(Settings(supabase_anon_key="test",
            sfh_identity_read_url="https://isolated.test/internal/source-identities/sfh/current",
            sfh_identity_peer_origin="https://isolated.test",
            sfh_identity_read_token_file=str(token_file), sfh_identity_actor_id=ACTOR))
        await backend._client.aclose()
        backend._client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json=body)), follow_redirects=False)
        try:
            with pytest.raises(AuthBackendUnavailable):
                await backend.current_sfh_user_by_id(ACTOR)
        finally:
            await backend.close()
    asyncio.run(scenario())


def test_terminal_callback_requires_one_dedicated_native_worker_target():
    from business_api.compute_projection_jobs import run_compute_projection_jobs

    async def forbidden(*args):
        raise AssertionError("no callbacks and no SQL before ownership")

    async def scenario():
        for worker, target, handlers in (
                ("ordinary-worker", ("one",), None),
                ("original-file-sfh_contracts", ("one", "two"), None),
                ("original-file-sfh_contracts", ("one",), {"rebuild_split_rows": forbidden})):
            with pytest.raises(PermissionError, match="dedicated exact native ownership"):
                await run_compute_projection_jobs(None, worker_id=worker, target_job_ids=target,
                    authorize_job=forbidden, close_revoked_sfh_claim=forbidden, handlers=handlers)
    asyncio.run(scenario())

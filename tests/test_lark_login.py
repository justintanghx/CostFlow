"""Security contracts exercised without a Lark app, credentials or network access."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.auth import AuthError
from business_api.change_events import sse_event_stream
from business_api.config import Settings
from business_api.lark_login import LarkLoginService
from business_api.lark_login_store import InMemoryLarkStore
from business_api.lark_provider import DepartmentGrant, LarkProvider, LarkSettings
from business_api.models import ChangeEventItem, ChangeEventPage, TokenResponse, UserContext
from business_api.sessions import SessionCheckError

VERSION = {"X-CostFlow-Client-Version": "99.0.0"}


class LegacyAuth:
    async def sign_in(self, username, password):
        return TokenResponse(access_token="legacy", user_id="old-user", username=username)

    async def user_from_bearer(self, token):
        if token != "legacy":
            raise AuthError("invalid")
        return UserContext(user_id="old-user", role="guest", org_id="company")


class Harness:
    def __init__(self, grants=()):
        self.now = 1000.0
        self.calls = []
        self.tenant = "company-tenant"
        self.directory_status = 200
        self.departments = ["dept-a"]
        self.employee_status = {
            "is_activated": True,
            "is_frozen": False,
            "is_resigned": False,
            "is_exited": False,
            "is_unjoin": False,
        }
        self.settings = LarkSettings(
            "app-test",
            "dummy-server-secret",
            "company-tenant",
            "company",
            "https://costflow.example/business-api/auth/lark/callback",
            ("deployment-confirmed-scope",),
            grants,
        )
        self.store = InMemoryLarkStore()
        self.provider = LarkProvider(
            self.settings, client=httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        )
        self.service = LarkLoginService(self.provider, self.store, clock=lambda: self.now)

    def handle(self, request):
        self.calls.append(request)
        assert request.url.host == "open.larksuite.com"
        if request.url.path.endswith("/oauth/token"):
            return httpx.Response(200, json={"access_token": "lark-user-token", "expires_in": 7200})
        if request.url.path.endswith("/user_info"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "tenant_key": self.tenant,
                        "open_id": "employee-open-id",
                        "email": "existing@company.example",
                    },
                },
            )
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "lark-tenant-token"})
        if "/contact/v3/users/" in request.url.path:
            user = {
                "open_id": "employee-open-id",
                "name": "Employee",
                "status": self.employee_status,
            }
            if self.departments is not None:
                user["department_ids"] = self.departments
            return httpx.Response(self.directory_status, json={"code": 0, "data": {"user": user}})
        raise AssertionError("unexpected provider call")

    def client(self, enabled=True, checker=None):
        return TestClient(
            create_app(
                Settings(lark_login_enabled=enabled),
                auth_backend=LegacyAuth(),
                lark_login=self.service,
                session_checker=checker,
            )
        )

    def start(self, client):
        response = client.post("/auth/lark/start", headers=VERSION)
        assert response.status_code == 200, response.text
        return response.json()

    def finish(self, client, started):
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        response = client.get(
            "/auth/lark/callback", params={"state": state, "code": "authorization-code"}
        )
        assert response.status_code == 200, response.text
        response = client.post(
            "/auth/lark/poll", headers=VERSION, json={"poll_secret": started["poll_secret"]}
        )
        assert response.status_code == 200, response.text
        return response.json()


def headers(receipt):
    return {
        **VERSION,
        "Authorization": "Bearer " + receipt["access_token"],
        "X-CostFlow-Actor-Session-Id": receipt["session_id"],
    }


def grant(*departments, organization_read=True):
    return DepartmentGrant(tuple(departments), "editor", ("project-1",), organization_read)


def test_feature_is_off_by_default_and_password_login_remains_available():
    h = Harness()
    assert not Settings().lark_login_enabled
    with h.client(enabled=False) as client:
        assert client.post("/auth/lark/start", headers=VERSION).status_code == 404
        assert (
            client.post(
                "/auth/login", headers=VERSION, json={"username": "old", "password": "test"}
            ).json()["access_token"]
            == "legacy"
        )
        assert (
            client.get("/auth/me", headers={**VERSION, "Authorization": "Bearer legacy"}).json()[
                "user_id"
            ]
            == "old-user"
        )
    assert not h.calls


@pytest.mark.parametrize("mapped", [False, True])
def test_disabled_logout_is_unconfirmed_until_reenabled_and_revoked(monkeypatch, mapped):
    from costflow.services.business_api_client import BusinessApiClient
    from costflow.workers import lark_login

    h = Harness((grant("dept-a"),) if mapped else ())
    with h.client() as enabled, h.client(enabled=False) as disabled:
        receipt = h.finish(enabled, h.start(enabled))
        row = h.store.sessions[hashlib.sha256(receipt["access_token"].encode()).hexdigest()]
        target = disabled
        responses = []

        def transport(method, url, request_headers, body):
            response = target.request(
                method, urlsplit(url).path, headers=request_headers, content=body
            )
            responses.append(response)
            return response.status_code, response.text

        monkeypatch.setattr(
            lark_login,
            "build_business_api_client",
            lambda db, token_provider, **kwargs: BusinessApiClient(
                base_url="https://costflow.example",
                token_provider=token_provider,
                actor_session_id_provider=kwargs["actor_session_id_provider"],
                version_provider=lambda: "99.0.0",
                transport=transport,
                diagnostics_enabled=False,
            ),
        )
        # The flag denies requests without revoking stored credentials.
        success, _ = lark_login.revoke_lark_receipt(None, receipt)
        assert not success
        assert responses[-1].json()["code"] == "lark_login_disabled"
        assert row["revoked"] is False
        assert not Settings().lark_login_enabled

        # The original credential works again: the disabled response proved no revocation.
        target = enabled
        assert enabled.get("/auth/me", headers=headers(receipt)).status_code == 200
        assert lark_login.revoke_lark_receipt(None, receipt) == (True, "")
        assert row["revoked"] is True
        assert enabled.get("/auth/me", headers=headers(receipt)).status_code == 401
        # A repeated sign-out recognizes the confirmed terminal result as complete.
        assert lark_login.revoke_lark_receipt(None, receipt) == (True, "")
        assert responses[-1].json()["code"] == "lark_session_invalid_or_expired"


def test_pkce_state_browser_callback_and_polling_are_bound_and_single_use():
    h = Harness()
    with h.client() as client:
        started = h.start(client)
        assert started["poll_secret"] not in started["authorization_url"]
        query = parse_qs(urlsplit(started["authorization_url"]).query)
        assert query["code_challenge_method"] == ["S256"]
        assert "client_secret" not in query
        assert (
            client.post(
                "/auth/lark/poll", headers=VERSION, json={"poll_secret": "wrong" * 10}
            ).status_code
            == 401
        )
        receipt = h.finish(client, started)
        exchange = next(call for call in h.calls if call.url.path.endswith("/oauth/token"))
        payload = json.loads(exchange.content)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(payload["code_verifier"].encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        assert query["code_challenge"] == [challenge]
        assert payload["client_secret"] == "dummy-server-secret"
        assert (
            client.get(
                "/auth/lark/callback", params={"state": query["state"][0], "code": "replay"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/auth/lark/poll", headers=VERSION, json={"poll_secret": started["poll_secret"]}
            ).status_code
            == 401
        )
        assert receipt["access_token"].startswith("cf_lark_")
        assert "lark-user-token" not in json.dumps(receipt)
        assert "dummy-server-secret" not in json.dumps(receipt)
        assert all(receipt["access_token"] != key for key in h.store.sessions)
        assert (
            client.get(
                "/auth/me",
                headers={**headers(receipt), "X-CostFlow-Actor-Session-Id": "another-instance"},
            ).status_code
            == 401
        )


@pytest.mark.parametrize(
    "departments,grants",
    [
        (["dept-a"], ()),
        (None, ()),
        (["dept-a", "dept-b"], (grant("dept-a"),)),
        (["dept-a"], (grant("dept-a", organization_read=False),)),
    ],
)
def test_active_employee_can_sign_in_pending_but_cannot_read_or_mutate_business_data(
    departments, grants
):
    h = Harness(grants)
    h.departments = departments
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["status"] == "authenticated"
        assert receipt["business_access"] is False
        assert receipt["user"]["role"] == "pending_permissions"
        assert receipt["user"]["project_ids"] == []
        # Email matching never reuses or inherits the legacy identity.
        assert receipt["user"]["user_id"] != "old-user"
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        assert (
            client.get("/reports", headers=headers(receipt)).json()["code"]
            == "lark_permissions_pending"
        )
        assert (
            client.post("/mutations/validate", headers=headers(receipt), json={}).status_code == 403
        )
        assert client.post("/auth/logout", headers=headers(receipt)).status_code == 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401


def test_exact_multi_department_grant_reuses_existing_role_and_preserves_stable_identity():
    h = Harness((grant("dept-a", "dept-b"),))
    h.departments = ["dept-b", "dept-a", "dept-a"]
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        assert first["user"]["user_id"] == second["user"]["user_id"]
        assert first["business_access"] is True
        assert first["user"]["role"] == "editor"
        assert first["user"]["project_ids"] == ["project-1"]
        assert client.get("/auth/me", headers=headers(first)).status_code == 200
        directory = [call for call in h.calls if "/contact/v3/users/" in call.url.path]
        assert directory[-1].url.params["user_id_type"] == "open_id"
        assert directory[-1].url.params["department_id_type"] == "open_department_id"
        h.departments = ["dept-c"]
        assert (
            client.get("/auth/me", headers=headers(first)).json()["code"]
            == "lark_membership_or_permissions_changed"
        )
        assert client.get("/auth/me", headers=headers(second)).status_code == 401


@pytest.mark.parametrize(
    "flag,value",
    [
        ("is_activated", False),
        ("is_frozen", True),
        ("is_resigned", True),
        ("is_exited", True),
        ("is_unjoin", True),
        ("is_frozen", None),
    ],
)
def test_inactive_or_unknown_employee_status_revokes_all_live_sessions(flag, value):
    h = Harness((grant("dept-a"),))
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        h.employee_status[flag] = value
        assert client.get("/auth/me", headers=headers(first)).status_code == 401
        h.employee_status[flag] = not value
        assert client.get("/auth/me", headers=headers(second)).status_code == 401


def test_directory_outage_denies_every_request_and_scope_loss_revokes_sessions():
    h = Harness((grant("dept-a"),))
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.directory_status = 503
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 503
        h.directory_status = 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        h.directory_status = 403
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401
        h.directory_status = 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401


def test_tenant_mismatch_state_expiry_cancellation_and_extra_client_claims_fail_closed():
    h = Harness()
    with h.client() as client:
        started = h.start(client)
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        assert (
            client.get("/auth/lark/callback", params={"state": "wrong", "code": "x"}).status_code
            == 401
        )
        assert not h.calls
        h.tenant = "other-company"
        assert (
            client.get("/auth/lark/callback", params={"state": state, "code": "x"}).status_code
            == 401
        )
        assert not h.store.sessions
        another = h.start(client)
        another_state = parse_qs(urlsplit(another["authorization_url"]).query)["state"][0]
        h.now += 301
        assert (
            client.get(
                "/auth/lark/callback", params={"state": another_state, "code": "x"}
            ).status_code
            == 401
        )
        fresh = h.start(client)
        fresh_state = parse_qs(urlsplit(fresh["authorization_url"]).query)["state"][0]
        assert (
            client.get(
                "/auth/lark/callback",
                params={"state": fresh_state, "error": "access_denied<script>"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/auth/lark/poll",
                headers=VERSION,
                json={"poll_secret": fresh["poll_secret"], "department_ids": ["admin"]},
            ).status_code
            == 422
        )


def test_session_expiration_and_policy_change_require_a_new_sign_in():
    h = Harness((grant("dept-a"),))
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.provider.settings = replace(h.settings, grants=())
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401
        receipt = h.finish(client, h.start(client))
        h.now += 3601
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401


def test_configuration_rejects_insecure_callbacks_missing_scopes_and_department_admins():
    settings = Harness().settings
    for changes in (
        {"redirect_uri": "http://localhost/auth/lark/callback"},
        {"scopes": ()},
        {"grants": (DepartmentGrant(("dept-a",), "super_admin", ("project-1",), True),)},
        {"grants": (grant("dept-a"), grant("dept-a"))},
    ):
        with pytest.raises(ValueError):
            replace(settings, **changes)
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        create_app(Settings(lark_login_enabled=True), auth_backend=LegacyAuth())


def test_concurrent_state_claim_is_atomic():
    async def run():
        h = Harness()
        started = await h.service.begin()
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        results = await asyncio.gather(
            h.service.callback(state, "one"),
            h.service.callback(state, "two"),
            return_exceptions=True,
        )
        assert sum(isinstance(result, AuthError) for result in results) == 1

    asyncio.run(run())


def test_concurrent_poll_can_issue_only_one_session():
    async def run():
        h = Harness()
        started = await h.service.begin()
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        await h.service.callback(state, "code")
        results = await asyncio.gather(
            h.service.poll(started["poll_secret"]),
            h.service.poll(started["poll_secret"]),
            return_exceptions=True,
        )
        assert sum(isinstance(result, AuthError) for result in results) == 1
        assert len(h.store.sessions) == 1

    asyncio.run(run())


def test_lark_keeps_the_existing_session_revocation_and_expected_account_gates():
    class Checker:
        revoked = False

        def __init__(self):
            self.calls = []

        async def require_active(self, *, user, session_id):
            self.calls.append((user.user_id, session_id))
            if self.revoked:
                raise SessionCheckError("session_revoked", "revoked by administrator")

        async def end_session(self, **kwargs):
            self.revoked = True

    h, checker = Harness(), Checker()
    with h.client(checker=checker) as client:
        receipt = h.finish(client, h.start(client))
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        assert checker.calls[-1] == (receipt["user"]["user_id"], receipt["session_id"])
        assert (
            client.get(
                "/auth/me",
                headers={**headers(receipt), "X-CostFlow-Expected-User-Id": "another-user"},
            ).json()["code"]
            == "account_changed"
        )
        checker.revoked = True
        assert client.get("/auth/me", headers=headers(receipt)).json()["code"] == "session_revoked"


@pytest.mark.parametrize("change", ["expired", "department", "inactive", "admin_revoked"])
def test_established_stream_rechecks_authority_before_emitting_more_business_data(change):
    async def run():
        h = Harness((grant("dept-a"),))
        started = await h.service.begin()
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        await h.service.callback(state, "code")
        receipt = await h.service.poll(started["poll_secret"])
        admin_revoked = False
        event = ChangeEventItem(
            event_sequence=1,
            event_id="event-1",
            scope_key="project-1",
            audit_id="a",
            operation_id="o",
            diagnostics_id="d",
            operation="upsert",
            entity_type="project_profile",
            revision=1,
            actor_id="employee",
            content_hash="hash",
            authoritative={"financial_value": "private"},
        )

        async def list_events(**kwargs):
            return ChangeEventPage(
                scope_key="project-1", items=[event, event.model_copy(update={"event_sequence": 2})]
            )

        async def authorized():
            try:
                await h.service.authenticate(receipt["access_token"], receipt["session_id"])
            except AuthError:
                return False
            return not admin_revoked

        stream = sse_event_stream(
            SimpleNamespace(list_events=list_events),
            scope_key="project-1",
            after_event_id=0,
            authorization_check=authorized,
        )
        assert "private" in await anext(stream)
        if change == "expired":
            h.now += 3601
        elif change == "department":
            h.departments = ["other-department"]
        elif change == "inactive":
            h.employee_status["is_resigned"] = True
        else:
            admin_revoked = True
        with pytest.raises(StopAsyncIteration):
            await anext(stream)

    asyncio.run(run())


def test_existing_presence_is_touched_by_heartbeat_but_never_revived_after_revocation():
    h = Harness()
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.now += 181
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        assert next(iter(h.store.sessions.values()))["last_seen_at"] == h.now
        assert client.get("/events", headers=headers(receipt)).status_code == 403
        assert client.post("/auth/logout", headers=headers(receipt)).status_code == 200
        h.now += 181
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401
        assert next(iter(h.store.sessions.values()))["last_seen_at"] < h.now

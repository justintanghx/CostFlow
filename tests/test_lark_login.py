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
from business_api.lark_provider import (
    ChatMemberPolicy,
    CostDepartmentPolicy,
    DepartmentGrant,
    LarkProvider,
    LarkSettings,
)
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
    def __init__(self, grants=(), *, cost_policy=None, editor_policy=None, org_id="company"):
        self.now = 1000.0
        self.calls = []
        self.tenant = "company-tenant"
        self.directory_status = 200
        self.departments = ["dept-a"]
        self.chat_status = 200
        self.chat_code = 0
        self.chat_timeout = False
        self.chat_pages = {"": {
            "items": [{"member_id_type": "open_id", "member_id": "employee-open-id", "tenant_key": "company-tenant"}],
            "member_total": 1, "has_more": False,
        }}
        self.cost_department_status = 200
        self.cost_department = {
            "open_department_id": "cost-department-id",
            "name": "Cost",
            "status": {"is_deleted": False},
        }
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
            org_id,
            "https://costflow.example/business-api/auth/lark/callback",
            (),
            grants,
            cost_policy=cost_policy,
            editor_policy=editor_policy,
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
        if "/contact/v3/departments/" in request.url.path:
            return httpx.Response(
                self.cost_department_status,
                json={"code": 0, "data": {"department": self.cost_department}},
            )
        if "/im/v1/chats/" in request.url.path and request.url.path.endswith("/members"):
            assert request.url.params["member_id_type"] == "open_id"
            assert request.url.params["page_size"] == "100"
            if self.chat_timeout:
                raise httpx.ReadTimeout("synthetic timeout", request=request)
            page = self.chat_pages.get(request.url.params.get("page_token", ""))
            return httpx.Response(
                self.chat_status if page is not None else 404,
                json={"code": self.chat_code, "data": page},
            )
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


def cost_policy():
    # Synthetic only: no real AlphaX department ID has been verified or configured.
    return CostDepartmentPolicy("cost-department-id", ("project-1",), True)


def chat_policy(**changes):
    # Synthetic stable ID; never infer one from the group name or group email.
    return replace(ChatMemberPolicy(
        "oc_synthetic_cost_group", "company-tenant", ("project-1",), True, True,
    ), **changes)


def member(open_id, tenant="company-tenant"):
    return {"member_id_type": "open_id", "member_id": open_id, "tenant_key": tenant}


def test_explicit_chat_policy_reads_all_pages_and_filters_external_tenants():
    h = Harness(editor_policy=chat_policy())
    h.chat_pages = {
        "": {"items": [member("employee-open-id")], "member_total": 2,
             "has_more": True, "page_token": "next"},
        "next": {"items": [member("external-user", "other-tenant")],
                 "member_total": 2, "has_more": False},
    }
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["user"]["role"] == "editor"
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        write = client.post("/mutations", headers=headers(receipt), json={
            "operation": "upsert", "entity_type": "project_profile", "entity_id": "project-1",
            "base_revision": 0, "payload": {"latest_progress": "verified group editor"},
            "client_mutation_id": "group-policy-edit",
        })
        assert write.status_code == 200
        pages = [call for call in h.calls if call.url.path.endswith("/members")]
        assert [call.url.params.get("page_token", "") for call in pages] == ["", "next"] * 4
        assert all("/oc_synthetic_cost_group/" in call.url.path for call in pages)
        assert not any("is_in_chat" in call.url.path for call in h.calls)
        assert not any("/contact/v3/departments/" in call.url.path for call in h.calls)


@pytest.mark.parametrize("items", [[], [member("other-user")], [member("employee-open-id", "external")]])
def test_verified_employee_without_same_tenant_group_membership_is_read_only(items):
    h = Harness(editor_policy=chat_policy())
    h.chat_pages = {"": {"items": items, "member_total": len(items), "has_more": False}}
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["user"]["role"] == "guest"
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        assert client.post("/mutations/validate", headers=headers(receipt), json={}).status_code == 403


@pytest.mark.parametrize("page", [
    {"items": [member("employee-open-id")], "member_total": 2, "has_more": False},
    {"items": [member("employee-open-id")], "member_total": 1},
    {"items": [member("employee-open-id")], "member_total": 1, "has_more": True},
    {"items": [member("employee-open-id")], "member_total": 1, "has_more": False, "trigger_security_conf_limit": True},
    {"items": [member("employee-open-id"), member("employee-open-id")], "member_total": 2, "has_more": False},
    {"items": [{"member_id": "employee-open-id", "member_id_type": "user_id", "tenant_key": "company-tenant"}], "member_total": 1, "has_more": False},
    {"items": [{"member_id": "employee-open-id", "member_id_type": "open_id"}], "member_total": 1, "has_more": False},
])
def test_incomplete_or_ambiguous_group_proof_never_issues_an_editor_session(page):
    h = Harness(editor_policy=chat_policy())
    h.chat_pages = {"": page}
    with h.client() as client:
        started = h.start(client)
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        response = client.get("/auth/lark/callback", params={"state": state, "code": "code"})
        assert response.status_code == 503
        assert not h.store.sessions


def test_later_missing_page_or_cursor_cycle_rejects_an_earlier_positive_match():
    h = Harness(editor_policy=chat_policy())
    h.chat_pages = {"": {"items": [member("employee-open-id")], "member_total": 3,
                         "has_more": True, "page_token": "next"}}
    with h.client() as client:
        for next_page in (None, {"items": [member("another-user")], "member_total": 3,
                                "has_more": True, "page_token": "next"}):
            if next_page is not None:
                h.chat_pages["next"] = next_page
            started = h.start(client)
            state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
            assert client.get("/auth/lark/callback", params={"state": state, "code": "code"}).status_code == 503
            assert not h.store.sessions


def test_group_exit_revokes_existing_sessions_before_editor_can_write():
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        h.chat_pages = {"": {"items": [], "member_total": 0, "has_more": False}}
        assert client.post("/mutations/validate", headers=headers(first), json={}).status_code == 401
        h.chat_pages = {"": {"items": [member("employee-open-id")], "member_total": 1, "has_more": False}}
        assert client.get("/auth/me", headers=headers(second)).status_code == 401


@pytest.mark.parametrize("kind", ["http403", "bot_removed", "app_disabled", "timeout", "rate_limit"])
def test_unavailable_group_authority_denies_without_treating_it_as_nonmembership(kind):
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.chat_status = {"http403": 403, "rate_limit": 429}.get(kind, 200)
        h.chat_code = {"bot_removed": 232011, "app_disabled": 232034}.get(kind, 0)
        h.chat_timeout = kind == "timeout"
        response = client.get("/auth/me", headers=headers(receipt))
        assert response.status_code == 503
        h.chat_status, h.chat_code, h.chat_timeout = 200, 0, False
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200


def test_group_policy_and_target_changes_invalidate_equal_role_sessions():
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.provider.settings = replace(h.settings, editor_policy=chat_policy(chat_id="oc_another_verified_group"))
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401


def test_group_total_changes_and_page_budget_never_count_as_complete():
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        for pages in (
            {"": {"items": [member("employee-open-id")], "member_total": 2, "has_more": True, "page_token": "p1"},
             "p1": {"items": [member("other")], "member_total": 3, "has_more": False}},
            {("" if index == 0 else f"p{index}"): {
                "items": [member("employee-open-id" if index == 0 else f"other-{index}")],
                "member_total": 101, "has_more": True, "page_token": f"p{index + 1}",
            } for index in range(101)},
        ):
            h.chat_pages = pages
            started = h.start(client)
            state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
            assert client.get("/auth/lark/callback", params={"state": state, "code": "code"}).status_code == 503
            assert not h.store.sessions


def test_active_lark_sessions_roll_past_one_hour_without_reviving_idle_or_revoked_sessions():
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        for minute in (30, 60, 90):
            h.now = 1000.0 + minute * 60
            assert client.get("/auth/me", headers=headers(first)).status_code == 200
            assert client.get("/auth/me", headers=headers(second)).status_code == 200
        h.now += 3601
        assert client.get("/auth/me", headers=headers(first)).status_code == 401
        assert client.get("/auth/me", headers=headers(second)).status_code == 401


def test_transient_group_pagination_change_denies_request_without_revoking_either_device():
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        h.chat_pages = {
            "": {"items": [member("employee-open-id")], "member_total": 2,
                 "has_more": True, "page_token": "next"},
            "next": {"items": [member("other")], "member_total": 3,
                     "has_more": False},
        }
        assert client.get("/auth/me", headers=headers(first)).status_code == 503
        assert all(not row["revoked"] for row in h.store.sessions.values())
        h.chat_pages["next"]["member_total"] = 2
        assert client.get("/auth/me", headers=headers(first)).status_code == 200
        assert client.get("/auth/me", headers=headers(second)).status_code == 200


def test_one_transient_complete_group_miss_does_not_revoke_other_device(monkeypatch):
    h = Harness(editor_policy=chat_policy())
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        employee = h.provider.employee
        calls = 0

        async def once_missing(identity):
            nonlocal calls
            calls += 1
            result = await employee(identity)
            return replace(result, group_editor=False) if calls == 1 else result

        monkeypatch.setattr(h.provider, "employee", once_missing)
        assert client.get("/auth/me", headers=headers(first)).status_code == 503
        assert calls == 2
        assert all(not row["revoked"] for row in h.store.sessions.values())
        assert client.get("/auth/me", headers=headers(second)).status_code == 200


def test_complete_group_proof_has_an_overall_deadline(monkeypatch):
    from business_api import lark_provider

    async def run():
        h = Harness(editor_policy=chat_policy())
        original = h.provider._json

        async def delayed(method, path, **kwargs):
            if "/im/v1/chats/" in path:
                await asyncio.sleep(0.05)
            return await original(method, path, **kwargs)

        monkeypatch.setattr(h.provider, "_json", delayed)
        monkeypatch.setattr(lark_provider, "CHAT_PROOF_TIMEOUT_SECONDS", 0.001)
        from business_api.auth import AuthBackendUnavailable
        from business_api.lark_provider import LarkIdentity

        with pytest.raises(AuthBackendUnavailable):
            await h.provider.employee(LarkIdentity("company-tenant", "app-test", "employee-open-id"))

    asyncio.run(run())


def test_group_membership_cannot_override_departure_or_other_company():
    for kind in ("resigned", "external"):
        h = Harness(editor_policy=chat_policy())
        if kind == "resigned":
            h.employee_status["is_resigned"] = True
        else:
            h.tenant = "another-company"
        with h.client() as client:
            started = h.start(client)
            state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
            assert client.get("/auth/lark/callback", params={"state": state, "code": "code"}).status_code == 401
            assert not any("/im/v1/chats/" in call.url.path for call in h.calls)


def test_department_failure_does_not_fall_back_to_available_group():
    h = Harness(editor_policy=cost_policy())
    h.cost_department_status = 403
    with h.client() as client:
        started = h.start(client)
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        assert client.get("/auth/lark/callback", params={"state": state, "code": "code"}).status_code == 503
        assert not any("/im/v1/chats/" in call.url.path for call in h.calls)


def test_chat_config_requires_explicit_absence_id_tenant_and_one_policy(monkeypatch):
    from business_api import lark_provider

    for changes in ({"chat_id": "成本沟通群"}, {"chat_id": "group@example.invalid"},
                    {"cost_department_absence_confirmed": False}, {"tenant_key": ""}):
        with pytest.raises(ValueError):
            chat_policy(**changes)
    with pytest.raises(ValueError):
        replace(Harness().settings, editor_policy=chat_policy(tenant_key="foreign-tenant"))
    with pytest.raises(ValueError):
        replace(Harness().settings, cost_policy=cost_policy(), editor_policy=chat_policy())
    environment = {
        "LARK_APP_ID": "app-test", "LARK_APP_SECRET": "dummy-server-secret",
        "LARK_TENANT_KEY": "company-tenant", "LARK_ORG_ID": "company",
        "LARK_REDIRECT_URI": "https://costflow.example/auth/lark/callback",
        "LARK_EDITOR_POLICY_JSON": json.dumps({
            "mode": "chat", "chat_id": "oc_synthetic_cost_group", "tenant_key": "company-tenant",
            "editor_project_ids": ["project-1"], "organization_read": True,
            "cost_department_absence_confirmed": True,
        }),
    }
    monkeypatch.setattr(lark_provider.os, "environ", environment)
    assert LarkSettings.from_env().active_policy == chat_policy()
    policy = json.loads(environment["LARK_EDITOR_POLICY_JSON"])
    policy["mode"] = "automatic_fallback"
    environment["LARK_EDITOR_POLICY_JSON"] = json.dumps(policy)
    with pytest.raises(ValueError):
        LarkSettings.from_env()


@pytest.mark.parametrize(
    "departments,role",
    [
        (["cost-department-id"], "editor"),
        (["other-department-id"], "guest"),
        (["other-department-id", "cost-department-id"], "editor"),
        (["cost-department-id", "cost-department-id"], "editor"),
        (["cost-child-department-id"], "guest"),
        (["different-department-named-Cost"], "guest"),
        (["Cost"], "guest"),
    ],
)
def test_cost_membership_grants_editor_and_other_verified_departments_read_only(departments, role):
    h = Harness(cost_policy=cost_policy())
    h.departments = departments
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["business_access"] is True
        assert receipt["user"]["role"] == role
        assert receipt["user"]["project_ids"] == (["project-1"] if role == "editor" else [])
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        write = client.post(
            "/mutations", headers=headers(receipt), json={
                "operation": "upsert", "entity_type": "project_profile",
                "entity_id": "project-1", "base_revision": 0,
                "payload": {"latest_progress": "synthetic department permission check"},
                "client_mutation_id": "cost-policy-edit",
            },
        )
        assert write.status_code == (200 if role == "editor" else 403)
        if role == "editor":
            assert write.json()["revision"] == 1
        proof = next(call for call in h.calls if "/contact/v3/departments/" in call.url.path)
        assert proof.url.path.endswith("/cost-department-id")
        assert proof.url.params["department_id_type"] == "open_department_id"


def test_lark_guest_cannot_write_even_when_legacy_personal_rule_allows(monkeypatch):
    from business_api.permissions import (
        ACTION_EDIT_BUSINESS,
        PermissionRule,
        check_business_permission,
    )

    h = Harness(cost_policy=cost_policy(), org_id="local")
    h.departments = ["other-department-id"]
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        repository = client.app.state.repository

        async def allow_rule(**kwargs):
            return [PermissionRule(kwargs["action"], "allow")]

        monkeypatch.setattr(repository, "permission_rules", allow_rule)
        # Preserve legacy guests' explicit-rule behavior; Lark's shared guard is stricter.
        legacy = asyncio.run(check_business_permission(
            repository, UserContext(user_id="legacy-guest", role="guest"),
            action=ACTION_EDIT_BUSINESS,
        ))
        assert legacy.allowed
        for path in (
            "/mutations/validate", "/mutations", "/mutations/batch",
            "/reports/generate-snapshot", "/jobs", "/source/delta", "/imports/files",
            "/auth/password",
        ):
            rejected = client.post(path, headers={
                **headers(receipt), "X-CostFlow-Base-Revision": "0",
                "X-CostFlow-Import-Type": "project_master",
            }, json={})
            assert rejected.status_code == 403, path
            assert rejected.json()["code"] == "lark_read_only", path
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        monkeypatch.setattr(
            client.app.state.read_model_provider, "project_mappings",
            lambda **kwargs: {"mappings": []},
        )
        read = client.post(
            "/read-models/project-mappings/batch", headers=headers(receipt),
            json={"source_project_tokens": ["source-project"]},
        )
        assert read.status_code == 200
        from business_api import desktop_record_reads
        from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
        from tests.test_business_api_runtime_events import _Provider

        provider = _Provider()
        monkeypatch.setattr(client.app.state, "read_model_provider", provider)
        monkeypatch.setattr(provider, "_org_id", "local", raising=False)
        monkeypatch.setattr(provider, "_connection_pool", lambda: None, raising=False)
        states = dict.fromkeys([*desktop_record_reads.BUSINESS_TABLES, "report_history"], "a" * 64)
        monkeypatch.setattr(desktop_record_reads, "read_postgres", lambda *args: states)
        records = client.post("/runtime/business-edition/records", headers=headers(receipt), json={"operation": "state"})
        assert records.status_code == 200, records.text
        assert records.json()["tables"] == states
        from costflow.services.snapshot_parts import index_payload, read_changed_payload

        directory = {"sample": "b" * 64}
        monkeypatch.setattr(desktop_record_reads, "read_postgres", lambda *args: directory)
        old_nodes = index_payload({}, blocks=True)[1]
        response = client.post("/runtime/business-edition/records", headers=headers(receipt), json={
            "operation": "directory", "table": "cloud_project_profile", "state": "a" * 64,
            "row_blocks": True, "known_parts": [key.hex() for key in old_nodes],
        })
        assert response.status_code == 200, response.text
        packet = response.json()
        assert packet["part_encoding"] == "row_blocks.v2"
        assert read_changed_payload({}, packet["root"], lambda keys: {k: packet["parts"][k] for k in keys},
                                    blocks=True) == directory
        read_parts = client.post("/runtime/snapshots/parts", params={"scope_key":"p1", "view_key":"project_budget"},
                                 headers={**headers(receipt), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION},
                                 json={})
        assert read_parts.status_code == 200, read_parts.text
        assert read_parts.json()["manifest"]["scope_key"] == "p1"
        assert client.post("/auth/logout", headers=headers(receipt)).status_code == 200


@pytest.mark.parametrize("departments", [None, [], [""], [None]])
def test_cost_policy_rejects_missing_or_unverified_employee_departments(departments):
    h = Harness(cost_policy=cost_policy())
    h.departments = departments
    with h.client() as client:
        started = h.start(client)
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        response = client.get("/auth/lark/callback", params={"state": state, "code": "code"})
        assert response.status_code == 503
        assert not h.store.sessions


@pytest.mark.parametrize(
    "change",
    [
        {"open_department_id": "another-tenant-department-id"},
        {"name": "cost"},
        {"status": {"is_deleted": True}},
        {"status": {}},
    ],
)
def test_unproven_cost_department_denies_without_revoking_unless_explicitly_deleted(change):
    h = Harness(cost_policy=cost_policy())
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        original = h.cost_department
        h.cost_department = {**original, **change}
        deleted = change.get("status", {}).get("is_deleted") is True
        assert client.get("/auth/me", headers=headers(first)).status_code == (401 if deleted else 503)
        h.cost_department = original
        assert client.get("/auth/me", headers=headers(second)).status_code == (401 if deleted else 200)


def test_cost_policy_directory_outage_denies_without_revoking_unproven_scope():
    h = Harness(cost_policy=cost_policy())
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.cost_department_status = 503
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 503
        h.cost_department_status = 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        h.cost_department_status = 403
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 503
        h.cost_department_status = 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200


def test_cost_membership_change_requires_new_signin_without_old_editor_authority():
    h = Harness(cost_policy=cost_policy())
    h.departments = ["cost-department-id", "another-department-id"]
    with h.client() as client:
        first = h.finish(client, h.start(client))
        assert first["user"]["role"] == "editor"
        h.departments = ["another-department-id"]
        assert client.get("/auth/me", headers=headers(first)).status_code == 401
        second = h.finish(client, h.start(client))
        assert second["user"]["user_id"] == first["user"]["user_id"]
        assert second["user"]["role"] == "guest"
        assert client.post("/mutations/validate", headers=headers(second), json={}).status_code == 403


def test_cost_policy_configuration_requires_confirmed_scope_and_has_fixed_roles(monkeypatch):
    from business_api import lark_provider

    with pytest.raises(ValueError):
        replace(Harness().settings, grants=(grant("dept-a"),), cost_policy=cost_policy())
    for policy in (
        {"cost_department_id": "", "editor_project_ids": ["project-1"], "organization_read": True},
        {"cost_department_id": "cost-id", "editor_project_ids": [], "organization_read": True},
        {"cost_department_id": "cost-id", "editor_project_ids": ["project-1"], "organization_read": False},
        {"cost_department_id": "cost-id", "editor_project_ids": ["project-1"], "organization_read": True, "role": "super_admin"},
    ):
        environment = {
            "LARK_APP_ID": "app-test", "LARK_APP_SECRET": "dummy-server-secret",
            "LARK_TENANT_KEY": "company-tenant", "LARK_ORG_ID": "company",
            "LARK_REDIRECT_URI": "https://costflow.example/auth/lark/callback",
            "LARK_LOGIN_SCOPES": "",
            "LARK_COST_DEPARTMENT_POLICY_JSON": json.dumps(policy),
        }
        monkeypatch.setattr(lark_provider.os, "environ", environment)
        with pytest.raises(ValueError):
            LarkSettings.from_env()
    environment["LARK_COST_DEPARTMENT_POLICY_JSON"] = json.dumps({
        "cost_department_id": "cost-department-id", "editor_project_ids": ["project-1"],
        "organization_read": True,
    })
    assert LarkSettings.from_env().cost_policy == cost_policy()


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


def test_no_user_scope_authorization_and_token_exchange_preserve_pkce():
    h = Harness()
    assert h.settings.scopes == ()
    with h.client() as client:
        started = h.start(client)
        query = parse_qs(urlsplit(started["authorization_url"]).query, keep_blank_values=True)
        assert "scope" not in query
        assert query["state"][0]
        assert query["code_challenge"][0]
        assert query["code_challenge_method"] == ["S256"]
        receipt = h.finish(client, started)
        assert receipt["status"] == "authenticated"
        exchange = next(call for call in h.calls if call.url.path.endswith("/oauth/token"))
        payload = json.loads(exchange.content)
        assert "scope" not in payload
        assert payload["grant_type"] == "authorization_code"
        assert payload["code_verifier"]
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_missing_or_empty_user_scope_environment_is_supported(monkeypatch, raw):
    from business_api import lark_provider

    environment = {
        "LARK_APP_ID": "app-test", "LARK_APP_SECRET": "dummy-server-secret",
        "LARK_TENANT_KEY": "company-tenant", "LARK_ORG_ID": "company",
        "LARK_REDIRECT_URI": "https://costflow.example/auth/lark/callback",
    }
    if raw is not None:
        environment["LARK_LOGIN_SCOPES"] = raw
    monkeypatch.setattr(lark_provider.os, "environ", environment)
    assert LarkSettings.from_env().scopes == ()


@pytest.mark.parametrize(
    "scopes",
    [("unknown_scope",), ("offline_access",), ("contact:user.email:readonly",),
     ("contact:contact.base:readonly",), ("",), ("invalid scope",), [], ""],
)
def test_nonempty_or_malformed_user_scopes_fail_closed(scopes):
    with pytest.raises(ValueError, match="user scopes"):
        replace(Harness().settings, scopes=scopes)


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
def test_active_employee_without_a_matching_write_grant_can_read_business_data(
    departments, grants, tmp_path, monkeypatch
):
    from costflow.services.business_edition_crypto import key_id, org_key

    master = b"test-organization-edition-secret" * 2
    secret = tmp_path / "edition-key"
    secret.write_bytes(master)
    monkeypatch.setenv("COSTFLOW_BUSINESS_EDITION_MASTER_FILE", str(secret))
    h = Harness(grants)
    h.departments = departments
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["status"] == "authenticated"
        assert receipt["business_access"] is True
        assert receipt["user"]["role"] == "guest"
        assert receipt["user"]["project_ids"] == []
        # Email matching never reuses or inherits the legacy identity.
        assert receipt["user"]["user_id"] != "old-user"
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        endpoint = "/runtime/business-edition/key"
        params = {"key_id": key_id(org_key(master, receipt["user"]["org_id"]))}
        assert client.get(endpoint, params=params, headers=headers(receipt)).status_code == 200
        assert (
            client.post("/mutations/validate", headers=headers(receipt), json={}).status_code == 403
        )
        assert client.post("/auth/logout", headers=headers(receipt)).status_code == 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401
        assert client.get(endpoint, params=params, headers=headers(receipt)).status_code == 401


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
def test_inactive_employee_revokes_but_incomplete_status_keeps_sessions_for_retry(flag, value):
    h = Harness((grant("dept-a"),))
    with h.client() as client:
        first = h.finish(client, h.start(client))
        second = h.finish(client, h.start(client))
        h.employee_status[flag] = value
        incomplete = value is None
        assert client.get("/auth/me", headers=headers(first)).status_code == (503 if incomplete else 401)
        h.employee_status[flag] = True if flag == "is_activated" else False
        assert client.get("/auth/me", headers=headers(second)).status_code == (200 if incomplete else 401)


def test_directory_outage_denies_every_request_without_revoking_unproven_scope():
    h = Harness((grant("dept-a"),))
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        h.directory_status = 503
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 503
        h.directory_status = 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200
        h.directory_status = 403
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 503
        h.directory_status = 200
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 200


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


def test_configuration_rejects_insecure_callbacks_extra_scopes_and_department_admins():
    settings = Harness().settings
    for changes in (
        {"redirect_uri": "http://localhost/auth/lark/callback"},
        {"scopes": ("unknown_scope",)},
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


@pytest.mark.parametrize("change", ["expired", "department", "group", "inactive", "admin_revoked"])
def test_established_stream_rechecks_authority_before_emitting_more_business_data(change):
    async def run():
        h = Harness(editor_policy=chat_policy()) if change == "group" else Harness((grant("dept-a"),))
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
        elif change == "group":
            h.chat_pages = {"": {"items": [], "has_more": False, "member_total": 0}}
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
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        assert client.post("/mutations/validate", headers=headers(receipt), json={}).status_code == 403
        assert client.post("/auth/logout", headers=headers(receipt)).status_code == 200
        h.now += 181
        assert client.get("/auth/me", headers=headers(receipt)).status_code == 401
        assert next(iter(h.store.sessions.values()))["last_seen_at"] < h.now


def test_directory_profile_reuses_existing_employee_request():
    from business_api.lark_provider import LarkIdentity

    h = Harness()
    original = h.handle

    def with_avatar(request):
        response = original(request)
        if '/contact/v3/users/' in request.url.path:
            data = response.json()
            data['data']['user']['avatar'] = {'avatar_72': 'https://image.larksuitecdn.com/employee'}
            return httpx.Response(200, json=data)
        return response

    async def run():
        await h.provider.close()
        client = httpx.AsyncClient(transport=httpx.MockTransport(with_avatar))
        provider = LarkProvider(h.settings, client=client)
        try:
            employee = await provider.employee(LarkIdentity('company-tenant', 'app-test', 'employee-open-id'))
            assert employee.display_name == 'Employee'
            assert employee.avatar_url.endswith('/employee')
            assert len(h.calls) == 2
        finally:
            await client.aclose()

    asyncio.run(run())


def test_oauth_profile_survives_missing_directory_fields_without_changing_identity():
    class ProfileHarness(Harness):
        def handle(self, request):
            response = super().handle(request)
            data = response.json()
            if request.url.path.endswith('/user_info'):
                data['data'].update(name='OAuth Employee', avatar_url='https://image.larksuitecdn.com/person')
            elif '/contact/v3/users/' in request.url.path:
                data['data']['user'].pop('name', None)
            return httpx.Response(response.status_code, json=data)

    harness = ProfileHarness(grants=(grant('dept-a'),))
    with harness.client() as client:
        receipt = harness.finish(client, harness.start(client))
        assert receipt['user']['display_name'] == 'OAuth Employee'
        assert receipt['user']['avatar_url'].endswith('/person')
        saved = next(iter(harness.store.sessions.values()))
        assert set(saved['identity']) == {'provider', 'tenant_key', 'app_id', 'open_id'}
        # A fresh authorization check stays valid even without directory cosmetics.
        checked = client.get('/auth/me', headers=headers(receipt))
        assert checked.status_code == 200
        assert checked.json()['user_id'] == receipt['user']['user_id']
        assert checked.json()['role'] == 'editor'
        asyncio.run(harness.store.revoke_identity(saved['identity']))
        assert client.get('/auth/me', headers=headers(receipt)).status_code == 401

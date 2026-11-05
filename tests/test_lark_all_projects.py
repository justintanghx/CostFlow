"""Explicit current-company scope derives identities without widening other roles."""
from dataclasses import replace

import pytest

from business_api.lark_provider import ALL_ACTIVE_ORG_PROJECTS, ChatMemberPolicy
from business_api.permissions import PermissionRule
from tests.test_lark_login import Harness, headers


def dynamic_harness():
    h = Harness()
    h.tenant = "122f944ae88f175a"
    policy = ChatMemberPolicy(
        "oc_3bdfe3ab137a0ecae7c3b22d378f7fcf", h.tenant, (), True, True,
        editor_project_scope=ALL_ACTIVE_ORG_PROJECTS,
    )
    h.settings = replace(h.settings, app_id="cli_aa87c1d0d1355ed4", tenant_key=h.tenant,
                         org_id="local", editor_policy=policy)
    h.provider.settings = h.settings
    h.chat_pages[""]["items"][0]["tenant_key"] = h.tenant
    h.store.project_catalog = {"local": ["project-1"], "other-org": ["foreign-project"]}
    return h


def test_catalog_addition_and_removal_change_scope_without_invalidating_session():
    h = dynamic_harness()
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["user"]["role"] == "editor"
        assert receipt["user"]["project_ids"] == ["project-1"]
        h.store.project_catalog["local"].append("project-new")
        response = client.get("/auth/me", headers=headers(receipt))
        assert response.status_code == 200
        assert response.json()["project_ids"] == ["project-1", "project-new"]
        h.store.project_catalog["local"] = ["project-new"]
        assert client.get("/auth/me", headers=headers(receipt)).json()["project_ids"] == ["project-new"]
        assert "foreign-project" not in response.json()["project_ids"]


def test_empty_catalog_is_read_only_and_can_recover_when_a_project_is_added():
    h = dynamic_harness()
    h.store.project_catalog["local"] = []
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["user"]["role"] == "guest"
        assert receipt["user"]["project_ids"] == []
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        assert client.post("/mutations/validate", headers=headers(receipt), json={}).status_code == 403
        assert client.post("/imports/files/synthetic-run/confirm", headers=headers(receipt), json={}).status_code == 403
        h.store.project_catalog["local"] = ["project-1"]
        response = client.get("/auth/me", headers=headers(receipt))
        assert response.status_code == 200 and response.json()["role"] == "editor"


@pytest.mark.parametrize("catalog", [None, {}, [""], [" project-1"], ["project-1", "project-1"], [1]])
def test_invalid_catalog_never_reuses_the_previous_editor_scope(monkeypatch, catalog):
    h = dynamic_harness()
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        async def invalid(org_id):
            assert org_id == "local"
            return catalog
        monkeypatch.setattr(h.store, "active_project_ids", invalid)
        response = client.get("/auth/me", headers=headers(receipt))
        assert response.status_code == 503
        assert response.json()["code"] == "lark_project_catalog_unavailable"


def test_catalog_error_prevents_session_issuance_and_denies_existing_requests(monkeypatch):
    h = dynamic_harness()
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        async def unavailable(org_id):
            raise RuntimeError("synthetic private database diagnostic")
        monkeypatch.setattr(h.store, "active_project_ids", unavailable)
        response = client.get("/auth/me", headers=headers(receipt))
        assert response.status_code == 503
        assert "private database diagnostic" not in response.text
        started = h.start(client)
        from urllib.parse import parse_qs, urlsplit
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        assert client.get("/auth/lark/callback", params={"state": state, "code": "code"}).status_code == 200
        assert client.post("/auth/lark/poll", json={"poll_secret": started["poll_secret"]},
                           headers={"X-CostFlow-Client-Version": "99.0.0"}).status_code == 503
        assert len(h.store.sessions) == 1


@pytest.mark.parametrize("change", ["leave", "inactive", "incomplete"])
def test_group_or_employee_proof_loss_denies_before_catalog_lookup(monkeypatch, change):
    h = dynamic_harness()
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        if change == "leave":
            h.chat_pages[""] = {"items": [], "member_total": 0, "has_more": False}
        elif change == "inactive":
            h.employee_status["is_frozen"] = True
        else:
            h.chat_pages[""]["trigger_security_conf_limit"] = True
        async def forbidden(org_id):
            pytest.fail("catalog read happened before rejecting identity/group proof")
        monkeypatch.setattr(h.store, "active_project_ids", forbidden)
        response = client.get("/auth/me", headers=headers(receipt))
        # An incomplete directory proof is unavailable, not a proven loss of
        # membership. Both paths must deny before any project catalog lookup.
        assert response.status_code == (503 if change == "incomplete" else 401)


def test_verified_nonmember_never_reads_editor_catalog(monkeypatch):
    h = dynamic_harness()
    h.chat_pages[""] = {"items": [], "member_total": 0, "has_more": False}
    async def forbidden(org_id):
        pytest.fail("nonmember requested editor catalog")
    monkeypatch.setattr(h.store, "active_project_ids", forbidden)
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        assert receipt["user"]["role"] == "guest"
        assert client.get("/reports", headers=headers(receipt)).status_code == 200
        assert client.post("/mutations/validate", headers=headers(receipt), json={}).status_code == 403


def test_personal_edit_scope_still_restricts_a_group_editor(monkeypatch):
    h = dynamic_harness()
    h.store.project_catalog["local"] = ["project-1", "project-2"]
    with h.client() as client:
        receipt = h.finish(client, h.start(client))
        async def rules(*, user_id, action):
            return [PermissionRule(action, "allow", "project", "project-1")] if action == "edit_scope" else []
        monkeypatch.setattr(client.app.state.repository, "permission_rules", rules)
        response = client.post("/mutations", headers=headers(receipt), json={
            "operation": "upsert", "entity_type": "project_profile", "entity_id": "project-2",
            "base_revision": 0, "payload": {"latest_progress": "denied"},
            "client_mutation_id": "restricted-group-editor",
        })
        assert response.status_code == 403


@pytest.mark.parametrize("field,value", [("app_id", "other-app"), ("tenant_key", "other-tenant"), ("org_id", "other-org")])
def test_dynamic_scope_is_pinned_to_the_verified_company(field, value):
    with pytest.raises(ValueError):
        replace(dynamic_harness().settings, **{field: value})


def test_empty_explicit_list_and_mixed_dynamic_configuration_are_rejected(monkeypatch):
    h = dynamic_harness()
    with pytest.raises(ValueError):
        replace(h.settings.active_policy, editor_project_scope="explicit")
    with pytest.raises(ValueError):
        replace(h.settings.active_policy, editor_project_ids=("project-1",))
    import json

    from business_api.lark_provider import _editor_policy_from_json
    value = {"mode": "chat", "chat_id": h.settings.active_policy.chat_id,
             "tenant_key": h.tenant, "organization_read": True,
             "cost_department_absence_confirmed": True,
             "editor_project_scope": ALL_ACTIVE_ORG_PROJECTS, "editor_project_ids": []}
    with pytest.raises(ValueError):
        _editor_policy_from_json(json.dumps(value))

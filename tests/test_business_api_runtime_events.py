from __future__ import annotations

import asyncio
import hashlib
import json

from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.change_events import (
    InMemoryChangeEventStore,
    canonical_content_hash,
    sse_event_stream,
)
from business_api.config import Settings
from business_api.models import ChangeEventItem, TokenResponse, UserContext
from business_api.repository import InMemoryBusinessRepository


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        return TokenResponse(access_token="token")

    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(user_id="u1", role="editor", project_ids=["p1"])


class _Provider:
    def project_master(self) -> list[dict]:
        return [{"project_uid": "p1", "project_name": "Alpha", "revision": 7}]


def _event(sequence: int = 41) -> ChangeEventItem:
    payload = {"project_id": "p1", "value": "new"}
    return ChangeEventItem(
        event_sequence=sequence,
        event_id=f"evt-{sequence}",
        scope_key="p1",
        audit_id="audit-1",
        operation_id="op-1",
        diagnostics_id="diag-1",
        operation="upsert",
        entity_type="project_profile",
        entity_id="p1",
        field_key="latest_progress",
        revision_scope="field",
        revision=8,
        actor_id="u1",
        actor_display_name="Tester",
        authoritative=payload,
        content_hash=canonical_content_hash(payload),
    )


def _client(
    store: InMemoryChangeEventStore,
    *,
    repository: InMemoryBusinessRepository | None = None,
    provider: object | None = None,
) -> TestClient:
    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="http://kong:8000",
        supabase_anon_key="anon",
    )
    return TestClient(
        create_app(
            settings,
            auth_backend=_Auth(),
            read_model_provider=provider or _Provider(),
            change_event_store=store,
            repository=repository,
        )
    )


def _headers() -> dict[str, str]:
    return {
        "Authorization": "Bearer valid",
        "X-CostFlow-Client-Version": "2.2.0",
        "X-CostFlow-Actor-Session-Id": "session-1",
    }


def test_runtime_manifest_and_snapshot_hash_exact_payload_json() -> None:
    store = InMemoryChangeEventStore([_event()])
    client = _client(store)

    manifest = client.get(
        "/runtime/snapshots/manifest",
        params={"scope_key": "p1", "view_key": "project_master"},
        headers=_headers(),
    )
    snapshot = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "project_master"},
        headers=_headers(),
    )

    assert manifest.status_code == 200
    assert snapshot.status_code == 200
    body = snapshot.json()
    expected = hashlib.sha256(
        json.dumps(
            body["payload"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    assert body["scope_key"] == "p1"
    assert body["event_sequence"] == 41
    assert body["content_hash"] == expected
    assert manifest.json()["projections"] == [
        {
            "view_key": "project_master",
            "revision": body["revision"],
            "content_hash": expected,
            "event_sequence": 41,
        }
    ]


def test_runtime_snapshot_aggregates_every_keyset_page_before_hashing() -> None:
    class PagedProvider:
        def cost_code_dict(self, *, limit: int, cursor: str = "") -> dict:
            start = int(cursor or 0)
            stop = min(start + limit, 620)
            return {
                "schema_version": "cost_code_dict.v1",
                "projection_revision": "11",
                "generated_at": "2026-07-13T00:00:00Z",
                "rows": [
                    {"code": f"CC-{index:04d}", "description": f"Code {index}", "revision": 11}
                    for index in range(start, stop)
                ],
                "has_more": stop < 620,
                "next_cursor": str(stop) if stop < 620 else "",
            }

        def user_column_preferences(self, *, user_id: str, view_key: str) -> dict:
            assert user_id == "u1"
            assert view_key == "cost_code_dict"
            return {"preferences": {}, "revision": 0}

    client = _client(InMemoryChangeEventStore(), provider=PagedProvider())
    snapshot = client.get(
        "/runtime/snapshots",
        params={"scope_key": "__org__", "view_key": "cost_code_dict", "limit": 500},
        headers=_headers(),
    )
    manifest = client.get(
        "/runtime/snapshots/manifest",
        params={"scope_key": "__org__", "view_key": "cost_code_dict", "limit": 500},
        headers=_headers(),
    )

    assert snapshot.status_code == 200
    payload = snapshot.json()["payload"]
    assert payload["complete"] is True
    assert payload["projection_revision"] == "11"
    assert len(payload["rows"]) == 620
    assert payload["rows"][0]["row_key"] == "CC-0000"
    assert payload["rows"][-1]["row_key"] == "CC-0619"
    assert manifest.json()["content_hash"] == snapshot.json()["content_hash"]


def test_runtime_scope_is_plain_project_id_and_fail_closed_for_other_project() -> None:
    client = _client(InMemoryChangeEventStore())

    denied = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p2", "view_key": "project_master"},
        headers=_headers(),
    )

    assert denied.status_code == 403
    assert denied.json()["code"] == "project_access_denied"


def test_runtime_org_scope_is_explicit_and_project_budget_requires_selection() -> None:
    client = _client(InMemoryChangeEventStore())

    org_snapshot = client.get(
        "/runtime/snapshots",
        params={"scope_key": "__org__", "view_key": "project_master"},
        headers=_headers(),
    )
    budget = client.get(
        "/runtime/snapshots",
        params={"scope_key": "__org__", "view_key": "project_budget"},
        headers=_headers(),
    )

    assert org_snapshot.status_code == 200
    assert org_snapshot.json()["scope_key"] == "__org__"
    payload = org_snapshot.json()["payload"]
    assert payload["schema_version"] == "cloud_ui_snapshot.v1"
    assert payload["complete"] is True
    assert payload["projection_revision"] == "0"
    assert payload["rows"][0]["row_key"] == "p1"
    assert payload["rows"][0]["values"] == {
        "project_uid": "p1",
        "project_name": "Alpha",
        "revision": 7,
    }
    assert budget.status_code == 400
    assert budget.json()["code"] == "invalid_runtime_snapshot"


def test_sse_replays_last_event_id_with_durable_sequence() -> None:
    async def scenario() -> str:
        store = InMemoryChangeEventStore([_event(42)])
        stream = sse_event_stream(store, scope_key="p1", after_event_id=41)
        return await anext(stream)

    frame = asyncio.run(scenario())

    assert frame.startswith("id: 42\nevent: business-change\n")
    assert '"event_sequence":42' in frame
    assert '"scope_key":"p1"' in frame


def test_post_jobs_is_idempotent_and_only_accepts_registered_server_job() -> None:
    repository = InMemoryBusinessRepository()
    client = _client(InMemoryChangeEventStore(), repository=repository)
    payload = {
        "job_type": "recalculate_project_rollups",
        "scope": {
            "account_id": "u1",
            "org_id": "local",
            "project_id": "p1",
            "view_key": "cost_summary",
        },
        "payload": {"reason": "manual_recalculate"},
        "client_job_id": "client-job-1",
        "idempotency_key": "job-client-1",
    }

    first = client.post("/jobs", json=payload, headers=_headers())
    second = client.post("/jobs", json=payload, headers=_headers())
    rejected = client.post(
        "/jobs",
        json={**payload, "job_type": "client_side_unknown", "idempotency_key": "job-client-2"},
        headers=_headers(),
    )

    assert first.status_code == 200
    assert first.json()["status"] == "queued"
    assert first.json()["project_ids"] == ["p1"]
    assert second.status_code == 200
    assert second.json()["job_id"] == first.json()["job_id"]
    assert rejected.status_code == 400
    assert rejected.json()["code"] == "unknown_job_type"

    denied = client.post(
        "/jobs",
        json={
            **payload,
            "scope": {**payload["scope"], "account_id": "another-user"},
            "idempotency_key": "job-client-3",
        },
        headers=_headers(),
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "account_scope_denied"


def test_revision_conflict_response_keeps_cloud_value_modifier_and_time() -> None:
    repository = InMemoryBusinessRepository()
    client = _client(InMemoryChangeEventStore(), repository=repository)
    first_payload = {
        "operation": "upsert",
        "entity_type": "project_profile",
        "entity_id": "p1",
        "revision_scope": "field",
        "field_key": "latest_progress",
        "expected_revision": 0,
        "payload": {"field_key": "latest_progress", "new_value": "framing"},
        "client_mutation_id": "m1",
        "idempotency_key": "m1",
    }
    first = client.post("/mutations", json=first_payload, headers=_headers())
    stale = client.post(
        "/mutations",
        json={
            **first_payload,
            "payload": {"field_key": "latest_progress", "new_value": "roof"},
            "client_mutation_id": "m2",
            "idempotency_key": "m2",
        },
        headers=_headers(),
    )

    assert first.status_code == 200
    assert stale.status_code == 409
    assert stale.json()["current_revision"] == 1
    assert stale.json()["current_value"] == "framing"
    assert stale.json()["modified_by"] == "u1"
    assert stale.json()["modified_at"]

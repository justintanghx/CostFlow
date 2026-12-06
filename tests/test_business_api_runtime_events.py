from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from business_api.app import (
    _runtime_complete_snapshot_payload,
    _runtime_event_scope_keys,
    create_app,
)
from business_api.change_events import (
    InMemoryChangeEventStore,
    PostgresChangeEventStore,
    canonical_content_hash,
    sse_event_stream,
)
from business_api.config import Settings
from business_api.models import ChangeEventItem, ComputeJobStartRequest, TokenResponse, UserContext
from business_api.read_models import ReadModelPending, ReadModelUnavailable
from business_api.repository import InMemoryBusinessRepository, MutationRejected
from business_api.scope_status_summary import validate_scope_status_summary
from costflow.services.cloud_runtime import CloudScope, _iter_sse_events
from costflow.services.runtime_presentation import (
    LEGACY_PRESENTATION_CONTRACT_VERSION,
    PRESENTATION_CONTRACT_VERSION,
)


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        return TokenResponse(access_token="token")

    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(user_id="u1", role="editor", project_ids=["p1"])


class _MultiProjectAuth(_Auth):
    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(user_id="u1", role="editor", project_ids=["p1", "p2"])


@pytest.mark.parametrize("bundle,encoding,view,complete,cursor,code", [
    ("unknown", "normalized-row-arrays.v4", "flow", "true", "", "invalid_flow_bundle_request"),
    ("flow_bundle.v1", "normalized-row-arrays.v4", "metrics", "true", "", "invalid_flow_bundle_request"),
    ("flow_bundle.v1", "normalized-row-arrays.v4", "flow", "false", "", "invalid_flow_bundle_request"),
    ("flow_bundle.v1", "normalized-row-arrays.v4", "flow", "true", "next", "invalid_flow_bundle_request"),
    ("", "normalized-row-arrays.v4", "flow", "true", "", "invalid_flow_row_encoding_request"),
    ("flow_bundle.v1", "unknown", "flow", "true", "", "invalid_flow_row_encoding_request"),
])
def test_complete_bundle_manifest_rejects_invalid_negotiation(bundle, encoding, view, complete, cursor, code):
    with _client(InMemoryChangeEventStore()) as client:
        response = client.get("/runtime/snapshots/manifest",
            params={"scope_key": "p1", "view_key": view, "complete_flow": complete, "cursor": cursor},
            headers={**_headers(), "X-CostFlow-Flow-Bundle": bundle, "X-CostFlow-Flow-Row-Encoding": encoding})
        assert response.status_code == 400 and response.json()["code"] == code


@pytest.mark.parametrize("path", ["/runtime/snapshots", "/runtime/snapshots/manifest"])
@pytest.mark.parametrize("row_schema,root", [("flow_row_buckets.v1", ""), ("unknown", "flow_bucket_root.v1")])
def test_bucket_row_negotiation_requires_known_schema_and_root(path, row_schema, root):
    client = _client(InMemoryChangeEventStore())
    response = client.get(path, params={"scope_key": "p1", "view_key": "flow", "complete_flow": "true"},
        headers={**_headers(), "X-CostFlow-Flow-Row-Hash": row_schema, "X-CostFlow-Flow-Root": root})
    assert response.status_code == 400 and response.json()["code"] == "invalid_flow_row_hash_request"


@pytest.mark.parametrize("path", ["/runtime/snapshots", "/runtime/snapshots/manifest"])
@pytest.mark.parametrize("error,code", [
    (ReadModelPending("durable publication is active"), "runtime_snapshot_pending"),
    (ReadModelUnavailable("project desktop manifest is malformed"), "runtime_snapshot_unavailable"),
    (ReadModelUnavailable("project facts exceed their bounded leaf capacity"), "runtime_snapshot_unavailable"),
    (ReadModelUnavailable("failed or cancelled jobs are unresolved"), "runtime_snapshot_unavailable"),
])
def test_runtime_snapshot_http_preserves_typed_pending_and_generic_failures(path, error, code):
    class UnavailableProvider(_Provider):
        def require_runtime_project_inputs(self, query):
            raise error

    client = _client(InMemoryChangeEventStore([_event()]), provider=UnavailableProvider())
    response = client.get(path, params={"scope_key": "p1", "view_key": "flow"}, headers=_headers())
    assert response.status_code == 503
    assert response.json()["code"] == code


class _Provider:
    def project_master(self) -> list[dict]:
        return [{"project_uid": "p1", "project_name": "Alpha", "revision": 7}]

    def project_info(self) -> list[dict]:
        return [{"project_id": "p1", "project_name": "Alpha", "revision": 7}]

    def cost_summary(self, *, user: UserContext, project_ids: tuple[str, ...]) -> dict:
        del user
        return {
            "source_complete": True,
            "rows": [
                {
                    "row_key": "p1",
                    "project_id": "p1",
                    "project_name": "Alpha",
                    "revision": 7,
                    "project_revision": 1,
                }
            ],
            "project_ids": list(project_ids),
        }

    def off_process_costs(self) -> list[dict]:
        return [{"id": "op-1", "project_id": "p1", "amount": 12.5, "revision": 3}]

    def cost_code_dict(self, *, limit: int, cursor: str = "") -> dict:
        del limit, cursor
        return {
            "rows": [],
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 1,
            "source_complete": True,
            "empty_authority_verified": True,
        }


    def flow_projection(
        self, *, project_ids: tuple[str, ...], limit: int, cursor: str = ""
    ) -> dict:
        del limit, cursor
        return {
            "details": [],
            "project_ids": list(project_ids),
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 1,
            "source_complete": True,
            "empty_authority_verified": True,
        }

    def project_budget(self, *, project_id: str, limit: int, cursor: str = "") -> dict:
        del limit, cursor
        return {
            "project_id": project_id,
            "versions": [
                {
                    "version_id": f"budget-{project_id}",
                    "project_id": project_id,
                    "budget_amount": 100.0,
                    "revision": 2,
                }
            ],
            "tabs": [],
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 2,
            "source_complete": True,
        }

    def contract_ledger(
        self, *, project_ids: tuple[str, ...], limit: int, cursor: str = ""
    ) -> dict:
        del limit, cursor
        return {
            "contracts": [],
            "lines": [],
            "project_ids": list(project_ids),
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 1,
            "source_complete": True,
            "empty_authority_verified": True,
        }

    def cost_report(self, *, project_ids: tuple[str, ...], limit: int, cursor: str = "") -> dict:
        del limit, cursor
        return {
            "snapshots": [],
            "project_ids": list(project_ids),
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 1,
            "source_complete": True,
            "empty_authority_verified": True,
        }

    def analysis_projection(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...],
        limit: int,
        cursor: str = "",
    ) -> dict:
        del limit, cursor
        payload = {
            "rows": [],
            "project_ids": list(project_ids),
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 1,
            "source_complete": True,
            "empty_authority_verified": True,
        }
        if view_key in {"metrics", "payment"}:
            payload["widget_payload"] = {"schema_version": f"{view_key}_widget.v1"}
        return payload

    def user_column_preferences(self, *, user_id: str, view_key: str) -> dict:
        del user_id, view_key
        return {"preferences": {}, "revision": 0}

    def financial_summary(self, *, project_ids: tuple[str, ...], scope_key: str) -> dict:
        from business_api.financial_consistency import build_financial_contract

        effective_project_ids = project_ids or ("p1",)
        return build_financial_contract(
            [
                {
                    "project_id": project_id,
                    "output_revision": 1,
                    "values": {},
                }
                for project_id in effective_project_ids
            ],
            scope_key=scope_key,
        )

    def scope_status_flow_identity(
        self,
        *,
        scope_key: str,
        authorized_project_ids: tuple[str, ...],
        expected_output_revision: str = "",
    ) -> dict:
        if expected_output_revision and expected_output_revision != "1":
            raise ReadModelUnavailable("flow projection revision changed during scope status read")
        return {
            "scope_key": scope_key,
            "authorized_project_ids": list(authorized_project_ids),
            "flow_projection_revision": "1",
            "flow_count": 0,
        }


def test_runtime_snapshot_metadata_carries_verified_scope_status_summary() -> None:
    store = InMemoryChangeEventStore([_event(41)])
    response = _client(store).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "flow"},
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    metadata = payload["presentation"]["metadata"]
    summary = validate_scope_status_summary(metadata["scope_status_summary"])
    financial = metadata["financial_contract"]
    assert summary["scope"] == {
        "scope_key": "p1",
        "authorized_project_ids": ["p1"],
    }
    assert summary["flow_count"] == 0
    assert summary["flow_projection_revision"] == str(payload["projection_revision"])
    assert summary["financial_contract_revision"] == financial["revision"]
    assert summary["financial_contract_content_hash"] == financial["content_hash"]


def test_runtime_snapshot_fails_closed_without_scope_status_flow_identity() -> None:
    class MissingIdentityProvider(_Provider):
        scope_status_flow_identity = None

    response = _client(
        InMemoryChangeEventStore([_event(41)]),
        provider=MissingIdentityProvider(),
    ).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "flow"},
        headers=_headers(),
    )

    assert response.status_code == 503
    assert response.json()["code"] == "runtime_snapshot_unavailable"


def test_flow_runtime_snapshot_rejects_racing_scope_status_revision() -> None:
    class RacingProvider(_Provider):
        def scope_status_flow_identity(
            self,
            *,
            scope_key: str,
            authorized_project_ids: tuple[str, ...],
            expected_output_revision: str = "",
        ) -> dict:
            del expected_output_revision
            return {
                "scope_key": scope_key,
                "authorized_project_ids": list(authorized_project_ids),
                "flow_projection_revision": "2",
                "flow_count": 1,
            }

    response = _client(
        InMemoryChangeEventStore([_event(41)]),
        provider=RacingProvider(),
    ).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "flow"},
        headers=_headers(),
    )

    assert response.status_code == 503
    assert response.json()["code"] == "runtime_snapshot_unavailable"


def _event(sequence: int = 41, *, scope_key: str = "p1") -> ChangeEventItem:
    payload = {"project_id": scope_key, "value": "new"}
    return ChangeEventItem(
        event_sequence=sequence,
        event_id=f"evt-{sequence}",
        scope_key=scope_key,
        audit_id="audit-1",
        operation_id="op-1",
        diagnostics_id="diag-1",
        client_mutation_id="client-1",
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
    auth_backend: object | None = None,
    backend_options: dict | None = None,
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
            auth_backend=auth_backend or _Auth(),
            read_model_provider=provider or _Provider(),
            change_event_store=store,
            repository=repository,
        ),
        backend_options=backend_options,
    )


def _headers() -> dict[str, str]:
    return {
        "Authorization": "Bearer valid",
        "X-CostFlow-Client-Version": "2.2.0",
        "X-CostFlow-Actor-Session-Id": "session-1",
    }


def test_runtime_snapshot_contract_negotiation_is_additive_and_cache_isolated() -> None:
    class CountingProvider(_Provider):
        def __init__(self) -> None:
            super().__init__()
            self.flow_calls = 0

        def flow_projection(self, *args, **kwargs):
            self.flow_calls += 1
            return super().flow_projection(*args, **kwargs)

        def analysis_projection(
            self,
            *,
            view_key: str,
            project_ids: tuple[str, ...],
            limit: int,
            cursor: str = "",
        ) -> dict:
            if view_key != "supplier":
                return super().analysis_projection(
                    view_key=view_key,
                    project_ids=project_ids,
                    limit=limit,
                    cursor=cursor,
                )
            return {
                "rows": [
                    {
                        "row_key": "supplier:unmatched:Mystery Payee",
                        "section": "unconfirmed",
                        "group_key": "unmatched:Mystery Payee",
                        "values": {
                            "vendor_id": "",
                            "vendor_name": "Mystery Payee",
                            "vendor_scope_of_work": "",
                            "vendor_scope_cost_codes": "",
                            "split_amount": 7.0,
                        },
                    }
                ],
                "project_ids": list(project_ids),
                "component_revisions": {"project_count": len(project_ids)},
                "has_more": False,
                "next_cursor": "",
                "projection_revision": 12,
                "source_complete": True,
                "empty_authority_verified": False,
            }

    provider = CountingProvider()
    client = _client(InMemoryChangeEventStore([_event()]), provider=provider)
    params = {"scope_key": "p1", "view_key": "flow"}
    released_headers = _headers()
    released_headers["X-CostFlow-Client-Version"] = "2.2.3"
    current_headers = {
        **released_headers,
        "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION,
    }

    released = client.get("/runtime/snapshots", params=params, headers=released_headers)
    current = client.get(
        "/runtime/snapshots",
        params=params,
        headers=current_headers,
    )
    released_again = client.get(
        "/runtime/snapshots", params=params, headers=released_headers
    )
    current_manifest = client.get(
        "/runtime/snapshots/manifest",
        params=params,
        headers=current_headers,
    )
    unsupported = client.get(
        "/runtime/snapshots",
        params=params,
        headers={
            **released_headers,
            "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v99",
        },
    )

    assert released.status_code == current.status_code == released_again.status_code == 200
    assert current_manifest.status_code == 200
    assert unsupported.status_code == 400
    released_body = released.json()
    current_body = current.json()
    assert (
        released_body["payload"]["presentation_contract_version"]
        == LEGACY_PRESENTATION_CONTRACT_VERSION
    )
    assert (
        released_body["payload"]["presentation"]["contract"]["version"]
        == LEGACY_PRESENTATION_CONTRACT_VERSION
    )
    assert (
        current_body["payload"]["presentation_contract_version"]
        == PRESENTATION_CONTRACT_VERSION
    )
    assert (
        current_manifest.json()["presentation_contract_version"]
        == PRESENTATION_CONTRACT_VERSION
    )
    assert released_again.json()["content_hash"] == released_body["content_hash"]
    assert current_body["content_hash"] != released_body["content_hash"]
    assert provider.flow_calls == 2

    released_supplier = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "supplier"},
        headers=released_headers,
    )
    current_supplier = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "supplier"},
        headers=current_headers,
    )
    assert released_supplier.status_code == current_supplier.status_code == 200
    released_supplier_payload = released_supplier.json()["payload"]
    current_supplier_payload = current_supplier.json()["payload"]
    assert released_supplier_payload["state"] == current_supplier_payload["state"] == "ready"
    assert released_supplier_payload["missing_requirements"] == []
    assert current_supplier_payload["missing_requirements"] == []
    assert released_supplier_payload["presentation"]["contract"]["nonempty_fields"] == [
        "vendor_id"
    ]
    assert current_supplier_payload["presentation"]["contract"]["nonempty_fields"] == [
        "supplier_name"
    ]

    released_fee_category = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "fee_category"},
        headers=released_headers,
    )
    current_fee_category = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "fee_category"},
        headers=current_headers,
    )
    assert released_fee_category.status_code == current_fee_category.status_code == 200
    assert (
        released_fee_category.json()["payload"]["presentation"]["contract"][
            "empty_policy"
        ]
        == "catalog_empty_only"
    )
    assert (
        current_fee_category.json()["payload"]["presentation"]["contract"][
            "empty_policy"
        ]
        == "verified_query"
    )


def test_runtime_manifest_and_snapshot_hash_exact_payload_json() -> None:
    from costflow.services.cloud_runtime import (
        canonical_preferences_hash,
        canonical_snapshot_content_hash,
    )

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
    expected = canonical_snapshot_content_hash(body["payload"])
    assert body["scope_key"] == "p1"
    assert body["event_sequence"] == 41
    assert body["content_hash"] == expected
    assert body["payload"]["preferences"]["content_hash"] == canonical_preferences_hash(
        body["payload"]["preferences"]
    )
    assert manifest.json()["projections"] == [
        {
            "view_key": "project_master",
            "preferences": {},
            "revision": body["revision"],
                "content_hash": expected,
                "event_sequence": 41,
                "state": body["payload"]["state"],
                "presentation_contract_version": body["payload"][
                    "presentation_contract_version"
                ],
                "missing_requirements": body["payload"]["missing_requirements"],
                "total_count": body["payload"]["total_count"],
            "full_content_hash": "",
            "logical_hash": "",
            "next_cursor": "",
            "authoritative_footer": {},
        }
    ]


def test_runtime_snapshot_materialization_is_reused_for_the_same_durable_cursor() -> None:
    class CountingProvider(_Provider):
        def __init__(self) -> None:
            super().__init__()
            self.flow_calls = 0

        def flow_projection(self, *args, **kwargs):
            self.flow_calls += 1
            return super().flow_projection(*args, **kwargs)

    provider = CountingProvider()
    client = _client(InMemoryChangeEventStore([_event()]), provider=provider)
    params = {"scope_key": "p1", "view_key": "flow"}

    snapshot = client.get("/runtime/snapshots", params=params, headers=_headers())
    manifest = client.get("/runtime/snapshots/manifest", params=params, headers=_headers())

    assert snapshot.status_code == 200
    assert manifest.status_code == 200
    assert provider.flow_calls == 1
    assert manifest.json()["content_hash"] == snapshot.json()["content_hash"]


def test_runtime_api_manifest_shares_data_and_snapshot_attaches_only_own_preferences():
    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="editor", project_ids=["p1"])
    class Provider(_Provider):
        flow_calls = 0
        preference_calls = 0
        def flow_projection(self, **kwargs):
            self.flow_calls += 1
            return super().flow_projection(**kwargs)
        def user_column_preferences(self, *, user_id, view_key):
            self.preference_calls += 1
            return {"preferences": {"width": 150 if user_id == "alice" else 220}, "revision": 1}
    provider = Provider()
    client = _client(InMemoryChangeEventStore([_event()]), provider=provider, auth_backend=Auth())
    params = {"scope_key": "p1", "view_key": "flow"}
    manifest = client.get("/runtime/snapshots/manifest", params=params, headers={**_headers(), "Authorization": "Bearer alice"})
    assert manifest.status_code == 200 and provider.preference_calls == 0
    responses = [client.get("/runtime/snapshots", params=params, headers={**_headers(), "Authorization": f"Bearer {user}"}) for user in ("alice", "bob")]
    assert all(response.status_code == 200 for response in responses)
    assert [response.json()["payload"]["preferences"]["preferences"]["width"] for response in responses] == [150, 220]
    assert all(response.json()["content_hash"] == manifest.json()["content_hash"] for response in responses)
    assert provider.flow_calls == 1 and provider.preference_calls == 2


def test_runtime_manifest_keeps_exact_metadata_when_full_payload_exceeds_cache_budget():
    from business_api.runtime_snapshot_cache import RuntimeSnapshotCache

    class Provider(_Provider):
        flow_calls = 0
        def flow_projection(self, **kwargs):
            self.flow_calls += 1
            return super().flow_projection(**kwargs)
    provider = Provider()
    client = _client(InMemoryChangeEventStore([_event()]), provider=provider)
    client.app.state.runtime_snapshot_cache = RuntimeSnapshotCache(max_bytes=1)
    params = {"scope_key": "p1", "view_key": "flow"}
    first = client.get("/runtime/snapshots/manifest", params=params, headers=_headers())
    again = client.get("/runtime/snapshots/manifest", params=params, headers=_headers())
    assert first.status_code == again.status_code == 200
    assert first.json() == again.json() and provider.flow_calls == 1
    data = client.get("/runtime/snapshots", params=params, headers=_headers())
    assert data.status_code == 200 and data.json()["payload"]["rows"] == []
    assert data.json()["payload"]["schema_version"] == "cloud_ui_snapshot.v1"
    assert provider.flow_calls == 2 and data.json()["content_hash"] == first.json()["content_hash"]


def test_flow_snapshot_retries_startup_warm_after_projection_becomes_ready() -> None:
    class RecoveringWarmProvider(_Provider):
        def __init__(self) -> None:
            super().__init__()
            self.warm_calls = 0

        def warm_flow_projection(self, *, event_sequence: int) -> None:
            assert event_sequence == 0
            self.warm_calls += 1
            if self.warm_calls == 1:
                raise ReadModelUnavailable("flow projection output is unavailable")

    provider = RecoveringWarmProvider()
    with _client(InMemoryChangeEventStore([_event()]), provider=provider) as client:
        response = client.get(
            "/runtime/snapshots/manifest",
            params={"scope_key": "p1", "view_key": "flow"},
            headers=_headers(),
        )

    assert response.status_code == 200, (response.json(), provider.warm_calls)
    assert provider.warm_calls == 2


def test_org_analysis_snapshot_reuses_a_byte_bounded_cached_result() -> None:
    class CountingProvider(_Provider):
        def __init__(self) -> None:
            self.analysis_calls = 0
            self.release_calls = 0

        def analysis_projection(self, *args, **kwargs):
            self.analysis_calls += 1
            return super().analysis_projection(*args, **kwargs)

        def release_transient_analysis_cache(self) -> None:
            self.release_calls += 1

    provider = CountingProvider()
    client = _client(
        InMemoryChangeEventStore([_event(scope_key="__org__")]),
        provider=provider,
    )
    params = {"scope_key": "__org__", "view_key": "metrics"}

    first = client.get("/runtime/snapshots", params=params, headers=_headers())
    second = client.get("/runtime/snapshots/manifest", params=params, headers=_headers())

    assert first.status_code == second.status_code == 200
    assert provider.analysis_calls == 1
    assert provider.release_calls == 0


def test_complete_runtime_flow_uses_the_internal_large_page_reader() -> None:
    class CompleteProvider(_Provider):
        complete_calls = 0

        def complete_flow_projection(self, *, project_ids, limit=1000, cursor=""):
            self.complete_calls += 1
            return super().flow_projection(project_ids=project_ids, limit=limit, cursor=cursor)

        def flow_projection(self, *args, **kwargs):
            raise AssertionError("complete runtime flow must not use the external 500-row reader")

    provider = CompleteProvider()
    client = _client(InMemoryChangeEventStore([_event()]), provider=provider)

    response = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "flow"},
        headers=_headers(),
    )

    assert response.status_code == 200
    assert provider.complete_calls == 1


def test_runtime_snapshot_cache_key_includes_resolved_org_project_membership() -> None:
    class MembershipProvider(_Provider):
        def __init__(self) -> None:
            self.project_ids = ["p1"]
            self.flow_calls = 0

        def project_master(self) -> list[dict]:
            return [{"project_uid": value, "revision": 1} for value in self.project_ids]

        def flow_projection(self, *args, **kwargs):
            self.flow_calls += 1
            return super().flow_projection(*args, **kwargs)

    provider = MembershipProvider()
    client = _client(
        InMemoryChangeEventStore([_event(scope_key="__org__")]),
        provider=provider,
    )
    params = {"scope_key": "__org__", "view_key": "flow"}

    first = client.get("/runtime/snapshots", params=params, headers=_headers())
    provider.project_ids.append("p2")
    second = client.get("/runtime/snapshots", params=params, headers=_headers())

    assert first.status_code == second.status_code == 200
    assert provider.flow_calls == 2
    assert first.json()["payload"]["presentation"]["metadata"]["project_ids"] == ["p1"]
    assert second.json()["payload"]["presentation"]["metadata"]["project_ids"] == [
        "p1",
        "p2",
    ]


def test_durable_event_recomputes_preferences_and_financial_snapshot_contract() -> None:
    class ContractProvider(_Provider):
        preference_revision = 1
        financial_revision = 1

        def user_column_preferences(self, *, user_id: str, view_key: str) -> dict:
            del user_id, view_key
            return {
                "preferences": {"marker": self.preference_revision},
                "revision": self.preference_revision,
            }

        def financial_summary(self, *, project_ids: tuple[str, ...], scope_key: str) -> dict:
            contract = super().financial_summary(project_ids=project_ids, scope_key=scope_key)
            contract["output_revision"] = self.financial_revision
            return contract

    store = InMemoryChangeEventStore([_event(41)])
    provider = ContractProvider()
    client = _client(store, provider=provider)
    params = {"scope_key": "p1", "view_key": "flow"}

    first = client.get("/runtime/snapshots", params=params, headers=_headers())
    provider.preference_revision = 2
    provider.financial_revision = 2
    store.items.append(_event(42, scope_key="__org__"))
    second = client.get("/runtime/snapshots", params=params, headers=_headers())

    assert first.status_code == second.status_code == 200
    assert first.json()["content_hash"] != second.json()["content_hash"]
    assert second.json()["payload"]["preferences"]["revision"] == 2


@pytest.mark.parametrize(
    "path",
    ["/runtime/snapshots/manifest", "/runtime/snapshots"],
)
def test_runtime_snapshot_cursor_is_captured_before_projection_payload(
    path: str,
) -> None:
    order: list[str] = []

    class OrderingStore(InMemoryChangeEventStore):
        async def latest_event_sequence(
            self,
            *,
            scope_key: str,
            scope_keys=(),
        ) -> int:
            order.append("cursor")
            return await super().latest_event_sequence(
                scope_key=scope_key,
                scope_keys=scope_keys,
            )

    class OrderingProvider(_Provider):
        def project_master(self) -> list[dict]:
            order.append("payload")
            return super().project_master()

    client = _client(
        OrderingStore([_event()]),
        provider=OrderingProvider(),
    )

    response = client.get(
        path,
        params={"scope_key": "p1", "view_key": "project_master"},
        headers=_headers(),
    )

    assert response.status_code == 200
    assert order[:2] == ["cursor", "payload"]


def test_runtime_snapshot_honors_repeated_explicit_project_subset() -> None:
    class RecordingProvider(_Provider):
        def __init__(self) -> None:
            self.requested = []

        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "project_name": "Alpha", "revision": 7},
                {"project_uid": "p2", "project_name": "Beta", "revision": 7},
            ]

        def cost_summary(self, *, user: UserContext, project_ids: tuple[str, ...]) -> dict:
            del user
            self.requested.append(project_ids)
            return {
                "rows": [
                    {
                        "row_key": project_id,
                        "project_id": project_id,
                        "project_name": project_id.upper(),
                        "revision": 7,
                    }
                    for project_id in project_ids
                ],
                "project_ids": list(project_ids),
            }

    provider = RecordingProvider()
    client = _client(
        InMemoryChangeEventStore(
            [
                _event(43, scope_key="p2"),
                _event(44, scope_key="__org__"),
                _event(45, scope_key="p1"),
            ]
        ),
        provider=provider,
        auth_backend=_MultiProjectAuth(),
    )

    response = client.get(
        "/runtime/snapshots",
        params=[
            ("scope_key", "__org__"),
            ("view_key", "cost_summary"),
            ("project_ids", "p2"),
        ],
        headers=_headers(),
    )

    assert response.status_code == 200
    assert response.json()["event_sequence"] == 44
    assert provider.requested == [("p2",)]
    payload = response.json()["payload"]
    assert payload["presentation"]["metadata"]["project_ids"] == ["p2"]
    assert [row["values"]["project_id"] for row in payload["rows"]] == ["p2"]

    rejected = client.get(
        "/runtime/snapshots",
        params=[
            ("scope_key", "__org__"),
            ("view_key", "cost_summary"),
            ("project_ids", "unknown-project"),
        ],
        headers=_headers(),
    )
    assert rejected.status_code == 400
    assert "unknown project" in str(rejected.json()).casefold()


def test_cost_summary_hides_rows_without_changing_the_scope_financial_contract() -> None:
    from business_api.financial_consistency import build_financial_contract

    class HiddenRowProvider(_Provider):
        def __init__(self) -> None:
            self.financial_requests: list[tuple[tuple[str, ...], str]] = []

        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "project_name": "Alpha", "revision": 7},
                {"project_uid": "p-hidden", "project_name": "Hidden", "revision": 7},
            ]

        def cost_summary(self, *, user: UserContext, project_ids: tuple[str, ...]) -> dict:
            del user
            assert project_ids == ("p1", "p-hidden")
            return {
                "source_complete": True,
                "rows": [
                    {
                        "row_key": "p1",
                        "project_id": "p1",
                        "project_name": "Alpha",
                        "revision": 7,
                        "project_revision": 19,
                    }
                ],
                "project_ids": list(project_ids),
                "projection_revision": "cost_summary:19",
            }

        def financial_summary(self, *, project_ids: tuple[str, ...], scope_key: str) -> dict:
            self.financial_requests.append((project_ids, scope_key))
            return build_financial_contract(
                [
                    {
                        "project_id": project_id,
                        "output_revision": 19,
                        "values": {"summary_project_id": project_id},
                    }
                    for project_id in ("p1", "p-hidden")
                ],
                scope_key=scope_key,
            )

    provider = HiddenRowProvider()
    client = _client(
        InMemoryChangeEventStore(),
        provider=provider,
        auth_backend=_MultiProjectAuth(),
    )
    response = client.get(
        "/runtime/snapshots",
        params={"scope_key": "__org__", "view_key": "cost_summary"},
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert [row["values"]["project_id"] for row in payload["rows"]] == ["p1"]
    assert provider.financial_requests == [((), "__org__")]
    contract = payload["presentation"]["metadata"]["financial_contract"]
    assert contract["scope"] == {
        "scope_key": "__org__",
        "project_ids": ["p-hidden", "p1"],
    }
    assert contract["project_count"] == 2


def test_runtime_snapshot_rejects_blank_scope_instead_of_widening_to_org() -> None:
    response = _client(InMemoryChangeEventStore()).get(
        "/runtime/snapshots",
        params={"scope_key": "", "view_key": "flow"},
        headers=_headers(),
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_runtime_scope"


def test_runtime_business_hash_is_stable_across_user_preferences() -> None:
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash

    native = {
        "schema_version": "project_master.v1",
        "projection_revision": "project-master:r1",
        "generated_at": "2026-07-13T00:00:00Z",
        "rows": [{"project_uid": "p1", "project_id": "p1", "revision": 1}],
    }
    first = normalize_runtime_snapshot(
        "project_master",
        native,
        preferences={"preferences": {"hidden": ["status"]}, "revision": 2},
    )
    second = normalize_runtime_snapshot(
        "project_master",
        native,
        preferences={"preferences": {}, "revision": 0},
    )

    assert canonical_snapshot_content_hash(first) == canonical_snapshot_content_hash(second)
    assert first["preferences"]["content_hash"] != second["preferences"]["content_hash"]


def test_runtime_snapshot_aggregates_every_keyset_page_before_hashing() -> None:
    class PagedProvider(_Provider):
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
                    "source_complete": True,
                    "empty_authority_verified": False,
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


def test_runtime_snapshot_envelope_binds_flow_footer() -> None:
    footer = {"amount": "123.45", "row_count": 0}

    class FlowFooterProvider(_Provider):
        def flow_projection(
            self, *, project_ids: tuple[str, ...], limit: int, cursor: str = ""
        ) -> dict:
            payload = super().flow_projection(
                project_ids=project_ids,
                limit=limit,
                cursor=cursor,
            )
            payload["authoritative_footer"] = footer
            return payload

    response = _client(
        InMemoryChangeEventStore(),
        provider=FlowFooterProvider(),
    ).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "flow"},
        headers=_headers(),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["authoritative_footer"] == footer
    assert body["payload"]["presentation"]["metadata"]["authoritative_footer"] == footer


def test_runtime_snapshot_rejects_nonadjacent_cursor_cycle() -> None:
    class CyclicProvider(_Provider):
        def __init__(self) -> None:
            self.calls: list[str] = []

        def cost_code_dict(self, *, limit: int, cursor: str = "") -> dict:
            del limit
            self.calls.append(cursor)
            if len(self.calls) > 3:
                raise AssertionError("runtime followed a known cursor cycle")
            next_cursor = {"": "cursor-a", "cursor-a": "cursor-b", "cursor-b": "cursor-a"}[cursor]
            return {
                "schema_version": "cost_code_dict.v1",
                "projection_revision": "11",
                "generated_at": "2026-07-13T00:00:00Z",
                "rows": [
                    {
                        "code": f"CC-{len(self.calls)}",
                        "description": "Code",
                        "revision": 11,
                    }
                ],
                "has_more": True,
                "next_cursor": next_cursor,
            }

    provider = CyclicProvider()
    user = UserContext(user_id="u1", role="editor", project_ids=["p1"])

    with pytest.raises(ReadModelUnavailable, match="pagination did not advance"):
        asyncio.run(
            _runtime_complete_snapshot_payload(
                provider,
                view_key="cost_code_dict",
                scope_key="__org__",
                user=user,
                limit=1,
            )
        )

    assert provider.calls == ["", "cursor-a", "cursor-b"]


@pytest.mark.parametrize("fault", ["count", "hash", "version", "cycle", "bytes"])
def test_complete_flow_never_publishes_inconsistent_or_unbounded_transfer(monkeypatch, fault):
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    class TransferProvider(_Provider):
        def flow_projection(self, *, project_ids, limit, cursor=""):
            assert limit == 1000
            return {"details": [], "project_ids": list(project_ids), "source_complete": True,
                "empty_authority_verified": True, "projection_revision": "1", "output_revision": "1",
                "total_count": 1 if fault == "count" else 0,
                "logical_hash": "other" if fault == "version" and cursor else "generation-1",
                "full_content_hash": "wrong" if fault == "hash" else canonical_flow_content_hash([]),
                "has_more": fault == "cycle" or (fault == "version" and not cursor),
                "next_cursor": "again" if fault in {"cycle", "version"} else ""}

    if fault == "bytes":
        monkeypatch.setattr("business_api.runtime_snapshot_transfer.MAX_JSON_BYTES", 1)
    with pytest.raises(ReadModelUnavailable):
        asyncio.run(_runtime_complete_snapshot_payload(TransferProvider(), view_key="flow",
            scope_key="p1", user=UserContext(user_id="u1", role="editor", project_ids=["p1"]),
            complete_flow=True))


def test_runtime_read_scope_is_not_limited_by_legacy_edit_project_ids() -> None:
    class ActiveCatalogProvider(_Provider):
        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "project_name": "Alpha", "revision": 7},
                {"project_uid": "p2", "project_name": "Beta", "revision": 7},
            ]

    client = _client(InMemoryChangeEventStore(), provider=ActiveCatalogProvider())

    response = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p2", "view_key": "project_master"},
        headers=_headers(),
    )

    assert response.status_code == 200
    assert response.json()["scope_key"] == "p2"
    assert response.json()["payload"]["presentation"]["metadata"]["project_id"] == "p2"


def test_runtime_rejects_project_scope_outside_the_active_catalog() -> None:
    response = _client(InMemoryChangeEventStore()).get(
        "/runtime/snapshots",
        params={"scope_key": "deleted-project", "view_key": "off_process_cost"},
        headers=_headers(),
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_runtime_snapshot"


@pytest.mark.parametrize("view_key", ["project_info", "off_process_cost"])
def test_runtime_project_scope_filters_full_provider_results_before_publication(
    view_key: str,
) -> None:
    class FullProvider(_Provider):
        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "project_name": "Alpha", "revision": 7},
                {"project_uid": "p2", "project_name": "Beta", "revision": 7},
            ]

        def project_info(self) -> list[dict]:
            return [
                {"project_id": "p1", "project_name": "Alpha", "revision": 7},
                {"project_id": "p2", "project_name": "Beta", "revision": 7},
            ]

        def off_process_costs(self) -> list[dict]:
            return [
                {"id": "op-1", "project_id": "p1", "amount": 12.5, "revision": 3},
                {"id": "op-2", "project_id": "p2", "amount": 20.0, "revision": 4},
            ]

    response = _client(
        InMemoryChangeEventStore(), provider=FullProvider()
    ).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": view_key},
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["presentation"]["metadata"]["project_id"] == "p1"
    assert "scope_unselected_row_count" not in payload["presentation"]["metadata"]
    assert "scope_excluded_row_count" not in payload["presentation"]["metadata"]
    assert {row["values"]["project_id"] for row in payload["rows"]} == {"p1"}
    assert all("p2" not in repr(row) for row in payload["rows"])


def test_runtime_org_subset_is_publishable_and_project_metadata_is_scope_isolated() -> None:
    class FullProvider(_Provider):
        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "project_name": "Alpha", "revision": 7},
                {"project_uid": "p2", "project_name": "Beta", "revision": 7},
            ]

        def project_info(self) -> dict:
            return {
                "view_key": "project_info",
                "rows": [
                    {"project_id": "p1", "project_name": "Alpha", "revision": 7},
                    {"project_id": "p2", "project_name": "Beta", "revision": 7},
                ],
                "entity_revisions": {
                    "p1": 7,
                    "project_info:p1:note": 2,
                    "p2": 8,
                    "project_info:p2:note": 3,
                },
            }

    response = _client(InMemoryChangeEventStore(), provider=FullProvider()).get(
        "/runtime/snapshots",
        params=[
            ("scope_key", "__org__"),
            ("view_key", "project_info"),
            ("project_ids", "p1"),
        ],
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert "scope.rows_outside_active_catalog" not in payload["missing_requirements"]
    metadata = payload["presentation"]["metadata"]
    assert "scope_unselected_row_count" not in metadata
    assert metadata["entity_revisions"] == {"p1": 7, "project_info:p1:note": 2}
    assert "p2" not in repr(payload)


def test_runtime_preserves_provider_incomplete_evidence() -> None:
    class IncompleteProvider(_Provider):
        def off_process_costs(self) -> dict:
            return {
                "rows": [],
                "source_complete": False,
                "empty_authority_verified": False,
            }

    response = _client(InMemoryChangeEventStore(), provider=IncompleteProvider()).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "off_process_cost"},
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["state"] == "incomplete"
    assert "source.incomplete" in payload["missing_requirements"]


def test_runtime_flow_derived_view_fails_closed_on_incomplete_projection_coverage() -> None:
    class IncompleteCoverageProvider(_Provider):
        def flow_projection(
            self, *, project_ids: tuple[str, ...], limit: int, cursor: str = ""
        ) -> dict:
            del limit, cursor
            return {
                "details": [
                    {
                        "recognized_project_id": project_ids[0],
                        "recognized_project_name": "Alpha",
                        "source_key": "speed_lark",
                        "record_key": "r-1",
                        "row_id": "r-1:0",
                        "recognized_cost_code": "01-00-0010",
                        "split_amount": 10,
                        "source_batch_id": "batch-7",
                        "output_revision": 7,
                    }
                ],
                "project_ids": list(project_ids),
                "has_more": False,
                "next_cursor": "",
                "total_count": 1,
                "projection_revision": 7,
                "source_complete": True,
                "empty_authority_verified": False,
            }

        def source_projection_coverage(self) -> dict:
            return {
                "complete": False,
                "authority": "source_snapshot_manifest_to_projection_chain",
                "source_count": 1,
                "sources": [
                    {
                        "source_key": "speed_lark",
                        "complete": False,
                        "missing_requirements": ["flow.rows"],
                    }
                ],
            }

        def scope_status_flow_identity(
            self,
            *,
            scope_key: str,
            authorized_project_ids: tuple[str, ...],
            expected_output_revision: str = "",
        ) -> dict:
            assert expected_output_revision in {"", "7"}
            return {
                "scope_key": scope_key,
                "authorized_project_ids": list(authorized_project_ids),
                "flow_projection_revision": "7",
                "flow_count": 1,
            }

    client = _client(InMemoryChangeEventStore(), provider=IncompleteCoverageProvider())
    derived = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "flow"},
        headers=_headers(),
    )
    independent = client.get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "project_info"},
        headers=_headers(),
    )

    assert derived.status_code == 200
    payload = derived.json()["payload"]
    assert payload["state"] == "incomplete"
    assert payload["complete"] is False
    assert payload["total_count"] == 1
    assert payload["rows"][0]["values"]["recognized_project_id"] == "p1"
    assert "source.projection_coverage" in payload["missing_requirements"]
    assert independent.status_code == 200
    assert (
        "source.projection_coverage"
        not in independent.json()["payload"]["missing_requirements"]
    )


def test_runtime_missing_provider_completion_evidence_is_incomplete() -> None:
    class MissingEvidenceProvider(_Provider):
        def off_process_costs(self) -> dict:
            return {"rows": []}

    response = _client(InMemoryChangeEventStore(), provider=MissingEvidenceProvider()).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "off_process_cost"},
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["state"] == "incomplete"
    assert payload["complete"] is False
    assert "source.incomplete" in payload["missing_requirements"]
    assert payload["presentation"]["authority_evidence"] == {
        "source_complete": False,
        "empty_query_complete": False,
    }


def test_runtime_derives_incomplete_evidence_from_provider_complete_flag() -> None:
    class IncompleteProvider(_Provider):
        def off_process_costs(self) -> dict:
            return {"rows": [], "complete": False}

    response = _client(InMemoryChangeEventStore(), provider=IncompleteProvider()).get(
        "/runtime/snapshots",
        params={"scope_key": "p1", "view_key": "off_process_cost"},
        headers=_headers(),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["state"] == "incomplete"
    assert "source.incomplete" in payload["missing_requirements"]
    assert payload["presentation"]["authority_evidence"] == {
        "source_complete": False,
        "empty_query_complete": False,
    }


def test_runtime_org_scope_covers_all_cloud_ui_views_with_exact_project_identity() -> None:
    client = _client(InMemoryChangeEventStore())
    views = (
        "cost_summary",
        "project_info",
        "cost_code",
        "flow",
        "supplier",
        "metrics",
        "fee_category",
        "project_budget",
        "contract_ledger",
        "payment",
        "cost_report",
        "off_process_cost",
        "cost_code_dict",
    )

    snapshots = {
        view: client.get(
            "/runtime/snapshots",
            params={"scope_key": "__org__", "view_key": view},
            headers=_headers(),
        )
        for view in views
    }

    assert {view: response.status_code for view, response in snapshots.items()} == {
        view: 200 for view in views
    }
    financial_contracts = []
    for response in snapshots.values():
        body = response.json()
        assert body["scope_key"] == "__org__"
        assert body["payload"]["schema_version"] == "cloud_ui_snapshot.v1"
        assert body["payload"]["complete"] is True
        metadata = body["payload"]["presentation"]["metadata"]
        assert metadata["project_ids"] == ["p1"]
        financial_contract = metadata["financial_contract"]
        assert financial_contract["scope"] == {
            "scope_key": "__org__",
            "project_ids": ["p1"],
        }
        assert len(financial_contract["content_hash"]) == 64
        financial_contracts.append(financial_contract)
    assert all(contract == financial_contracts[0] for contract in financial_contracts[1:])

    budget_row = snapshots["project_budget"].json()["payload"]["rows"][0]
    assert budget_row["values"]["project_id"] == "p1"
    assert budget_row["row_actions"]["budget_version"]["payload"]["project_id"] == "p1"
    budget_widget = snapshots["project_budget"].json()["payload"]["presentation"]["widget_payload"]
    assert budget_widget["schema_version"] == "project_budget_widget.v1"
    assert budget_widget["project_id"] == "__org__"
    assert budget_widget["project_ids"] == ["p1"]
    assert budget_widget["versions"][0]["project_id"] == "p1"


def test_runtime_org_scope_keeps_view_projects_broader_than_financial_projects() -> None:
    class MixedScopeProvider(_Provider):
        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "project_name": "Alpha", "revision": 7},
                {"project_uid": "p2", "project_name": "Beta", "revision": 7},
            ]

        def project_info(self) -> list[dict]:
            return [
                {"project_id": "p1", "project_name": "Alpha", "revision": 7},
                {"project_id": "p2", "project_name": "Beta", "revision": 7},
            ]

    client = _client(InMemoryChangeEventStore(), provider=MixedScopeProvider())
    views = (
        "cost_summary",
        "project_info",
        "cost_code",
        "flow",
        "supplier",
        "metrics",
        "fee_category",
        "project_budget",
        "contract_ledger",
        "payment",
        "cost_report",
        "off_process_cost",
        "cost_code_dict",
    )

    snapshots = {
        view: client.get(
            "/runtime/snapshots",
            params={"scope_key": "__org__", "view_key": view},
            headers=_headers(),
        )
        for view in views
    }

    assert {view: response.status_code for view, response in snapshots.items()} == {
        view: 200 for view in views
    }
    contracts = []
    for response in snapshots.values():
        metadata = response.json()["payload"]["presentation"]["metadata"]
        assert metadata["project_ids"] == ["p1", "p2"]
        contract = metadata["financial_contract"]
        assert contract["scope"] == {
            "scope_key": "__org__",
            "project_ids": ["p1"],
        }
        contracts.append(contract)
    assert all(contract == contracts[0] for contract in contracts[1:])

    cost_summary_rows = snapshots["cost_summary"].json()["payload"]["rows"]
    assert [row["values"]["project_id"] for row in cost_summary_rows] == ["p1"]
    project_info_rows = snapshots["project_info"].json()["payload"]["rows"]
    assert {row["values"]["project_id"] for row in project_info_rows} == {"p1", "p2"}


@pytest.mark.parametrize("still_authorized", [True, False])
def test_finite_replay_rechecks_authority_before_sending_batch(still_authorized):
    store = InMemoryChangeEventStore([_event(i) for i in range(41, 130)])
    calls = []

    async def authorize():
        calls.append(None)
        return len(calls) == 1 or still_authorized

    async def read():
        return [chunk async for chunk in sse_event_stream(store, scope_key="p1",
            after_event_id=40, through_event_id=129, authorization_check=authorize)]

    chunks = asyncio.run(read())
    assert len(calls) == 2
    if still_authorized:
        events = _iter_sse_events("".join(chunks).splitlines(), CloudScope("u1", "local", "p1", "flow"), stop_event=None)
        assert [event.sequence for event in events] == list(range(41, 130))
    else:
        assert chunks == []


def test_finite_event_replay_closes_at_the_observed_head():
    store = InMemoryChangeEventStore([_event(41), _event(42), _event(43)])
    with _client(store, provider=_Provider()) as client:
        params = {"scope_key": "p1", "view_key": "flow", "last_event_id": 40, "through_event_id": 42}
        response = client.get("/events", headers=_headers(), params=params)
        assert response.status_code == 200
        assert response.headers["X-CostFlow-Event-Replay"] == "range.v1"
        assert [e.sequence for e in _iter_sse_events(response.text.splitlines(),
            CloudScope("u1", "local", "p1", "flow"), stop_event=None)] == [41, 42]
        assert client.get("/events", headers=_headers(), params={**params, "through_event_id": 241}).status_code == 400
        empty = client.get("/events", headers=_headers(), params={**params, "last_event_id": 43, "through_event_id": 44})
        assert empty.status_code == 200 and not empty.content


@pytest.mark.parametrize("predecessor", [None, 0, 41])
def test_sse_replays_last_event_id_with_durable_sequence(predecessor) -> None:
    async def scenario() -> str:
        store = InMemoryChangeEventStore([_event(42).model_copy(update={"previous_scope_sequence": predecessor})])
        stream = sse_event_stream(store, scope_key="p1", after_event_id=41)
        return await anext(stream)

    frame = asyncio.run(scenario())
    event = next(
        _iter_sse_events(
            frame.splitlines(),
            CloudScope(account_id="u1", org_id="local", project_id="p1", view_key="flow"),
            stop_event=None,
        )
    )

    assert frame.startswith("id: 42\nevent: business-change\n")
    assert event.sequence == 42
    assert event.previous_scope_sequence == predecessor
    assert event.revision == "8"
    assert event.event_type == "business-change"
    assert event.payload == {"project_id": "p1", "value": "new"}
    assert event.event_id == "evt-42"
    assert event.scope_key == "p1"
    assert event.audit_id == "audit-1"
    assert event.operation_id == "op-1"
    assert event.diagnostics_id == "diag-1"
    assert event.operation == "upsert"
    assert event.entity_type == "project_profile"
    assert event.entity_id == "p1"
    assert event.field_key == "latest_progress"
    assert event.revision_scope == "field"
    assert event.actor_id == "u1"
    assert event.actor_display_name == "Tester"
    assert event.is_deleted is False
    assert '"scope_key":"p1"' in frame
    assert '"client_mutation_id":"client-1"' in frame


def test_postgres_event_store_joins_durable_mutation_identity_once() -> None:
    row = {
        "event_sequence": 42,
        "event_id": "evt-42",
        "scope_key": "p1",
        "audit_id": "audit-42",
        "operation_id": "op-42",
        "diagnostics_id": "diag-42",
        "client_mutation_id": "client-42",
        "operation": "upsert",
        "entity_type": "project_profile",
        "entity_id": "p1",
        "field_key": "latest_progress",
        "revision_scope": "field",
        "revision": 8,
        "actor_id": "u1",
        "actor_display_name": "Tester",
        "authoritative_result": {"project_id": "p1", "value": "new"},
        "content_hash": "a" * 64,
        "is_deleted": False,
        "created_at": "2026-07-15T00:00:00Z",
    }
    non_mutation_row = {
        **row,
        "event_sequence": 43,
        "event_id": "evt-43",
        "audit_id": "import-audit-43",
        "client_mutation_id": None,
        "operation": "import",
    }

    class Cursor:
        query = ""
        executions = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, query, _params):
            self.executions += 1
            self.query = " ".join(str(query).split()).lower()

        async def fetchall(self):
            return [row, non_mutation_row]

        async def fetchone(self):
            return None  # No undelivered events before the read-only page query.

    cursor = Cursor()

    class Connection:
        @staticmethod
        def cursor():
            return cursor

    class Pool:
        @asynccontextmanager
        async def connection(self):
            yield Connection()

    page = asyncio.run(
        PostgresChangeEventStore("postgresql://unused", connection_pool=Pool()).list_events(
            scope_key="p1",
            after_event_id=41,
        )
    )

    assert page.items[0].client_mutation_id == "client-42"
    assert page.items[1].client_mutation_id == ""
    assert cursor.executions == 2  # One indexed pending probe and one joined page.
    assert cursor.query.count("business_mutations") == 1
    assert "left join business_mutations" in cursor.query
    assert "mutation.audit_id=events.audit_id" in cursor.query


def test_postgres_event_wait_uses_native_bounded_notification_iteration() -> None:
    calls: list[tuple[float, int]] = []

    class Cursor:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, query):
            assert "listen costflow_business_events" in str(query).lower()

    class Connection:
        @staticmethod
        def cursor():
            return Cursor()

        @staticmethod
        async def commit():
            return None

        @staticmethod
        async def notifies(*, timeout: float, stop_after: int):
            calls.append((timeout, stop_after))
            if False:
                yield None

    class Pool:
        @asynccontextmanager
        async def connection(self):
            yield Connection()

    changed = asyncio.run(
        PostgresChangeEventStore("postgresql://unused", connection_pool=Pool()).wait_for_change(
            after_event_id=9, timeout=0.01
        )
    )

    assert changed is False
    assert calls
    assert all(timeout > 0 and stop_after == 1 for timeout, stop_after in calls)


def test_postgres_event_wait_prefers_and_closes_dedicated_connection() -> None:
    calls = []

    class Cursor:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, _query):
            calls.append("listen")

    class Connection:
        def cursor(self):
            return Cursor()

        async def commit(self):
            return None

        async def notifies(self, *, timeout, stop_after):
            del timeout, stop_after
            if False:
                yield None

    class Pool:
        @asynccontextmanager
        async def connection(self):
            raise AssertionError("LISTEN must not lease the bounded pool")
            yield

        @asynccontextmanager
        async def dedicated_connection(self):
            calls.append("open")
            try:
                yield Connection()
            finally:
                calls.append("close")

    changed = asyncio.run(
        PostgresChangeEventStore("postgresql://unused", connection_pool=Pool()).wait_for_change(
            after_event_id=1, timeout=0.01
        )
    )

    assert changed is False
    assert calls == ["open", "listen", "close"]


def test_postgres_notify_wakes_for_a_source_allocation_below_the_delivered_cursor():
    from types import SimpleNamespace

    class Connection:
        def cursor(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, query):
            assert query == "listen costflow_business_events"

        async def commit(self):
            pass

        async def notifies(self, **kwargs):
            yield SimpleNamespace(payload="1")

    class Pool:
        @asynccontextmanager
        async def connection(self):
            yield Connection()

    assert asyncio.run(PostgresChangeEventStore("unused", connection_pool=Pool()).wait_for_change(
        after_event_id=100, timeout=0.01))


def test_postgres_event_wait_finishes_native_slice_before_cancel_returns() -> None:
    async def scenario() -> tuple[list[bool], bool, int, float]:
        entered = asyncio.Event()
        returned_active: list[bool] = []
        notify_calls = 0

        class Cursor:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def execute(self, _query):
                return None

        class Connection:
            active = False

            @staticmethod
            def cursor():
                return Cursor()

            @staticmethod
            async def commit():
                return None

            async def notifies(self, *, timeout: float, stop_after: int):
                nonlocal notify_calls
                assert timeout <= 0.5
                assert stop_after == 1
                notify_calls += 1
                self.active = True
                entered.set()
                try:
                    await asyncio.sleep(0.02)
                except asyncio.CancelledError:
                    # Psycopg can leave pgconn ACTIVE when its wait is cancelled.
                    raise
                self.active = False
                if False:
                    yield None

        connection = Connection()

        class Pool:
            @asynccontextmanager
            async def connection(self):
                try:
                    yield connection
                finally:
                    returned_active.append(connection.active)

        task = asyncio.create_task(
            PostgresChangeEventStore("postgresql://unused", connection_pool=Pool()).wait_for_change(
                after_event_id=9, timeout=30.0
            )
        )
        await entered.wait()
        loop = asyncio.get_running_loop()
        cancelled_at = loop.time()
        task.cancel()
        await asyncio.sleep(0)
        assert task.cancel() is True
        with pytest.raises(asyncio.CancelledError):
            await task
        lease_returned_before_cancel_completed = returned_active == [False]
        return (
            returned_active,
            lease_returned_before_cancel_completed,
            notify_calls,
            loop.time() - cancelled_at,
        )

    returned_active, lease_returned, notify_calls, elapsed = asyncio.run(scenario())

    assert lease_returned is True
    assert returned_active == [False]
    assert notify_calls == 1
    assert elapsed < 1.0


@pytest.mark.parametrize("operation", ("latest", "list"))
def test_postgres_event_query_finishes_driver_command_before_double_cancel_returns(
    operation: str,
) -> None:
    async def scenario() -> tuple[list[bool], bool, bool, float]:
        entered = asyncio.Event()
        returned_active: list[bool] = []

        class Connection:
            active = False

            def cursor(self):
                return Cursor(self)

        class Cursor:
            def __init__(self, connection: Connection) -> None:
                self.connection = connection
                self.query = ""

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def execute(self, _query, _params):
                self.query = _query
                self.connection.active = True
                entered.set()

                async def finish_driver_command() -> None:
                    await asyncio.sleep(0.02)
                    self.connection.active = False

                await asyncio.shield(asyncio.create_task(finish_driver_command()))

            async def fetchone(self):
                return None if "delivery_sequence is null" in self.query else {"value": 0}

            @staticmethod
            async def fetchall():
                return []

        connection = Connection()

        class Pool:
            @asynccontextmanager
            async def connection(self):
                try:
                    yield connection
                finally:
                    returned_active.append(connection.active)

        store = PostgresChangeEventStore("postgresql://unused", connection_pool=Pool())
        call = (
            store.latest_event_sequence(scope_key="__org__")
            if operation == "latest"
            else store.list_events(scope_key="__org__", after_event_id=0, limit=1)
        )
        task = asyncio.create_task(call)
        await entered.wait()
        loop = asyncio.get_running_loop()
        cancelled_at = loop.time()
        first_cancel = task.cancel()
        await asyncio.sleep(0)
        second_cancel = task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.03)
        return (
            returned_active,
            first_cancel,
            second_cancel,
            loop.time() - cancelled_at,
        )

    returned_active, first_cancel, second_cancel, elapsed = asyncio.run(scenario())

    assert first_cancel is True
    assert second_cancel is True
    assert returned_active == [False, False]
    assert elapsed < 1.0


def test_org_sse_replays_org_and_authorized_project_events_without_cross_project_leak() -> None:
    async def scenario() -> tuple[str, str]:
        store = InMemoryChangeEventStore(
            [
                _event(42, scope_key="p1"),
                _event(43, scope_key="p2"),
                _event(44, scope_key="__org__"),
            ]
        )
        stream = sse_event_stream(
            store,
            scope_key="__org__",
            authorized_project_ids=("p1",),
            after_event_id=41,
        )
        return await anext(stream), await anext(stream)

    first, second = asyncio.run(scenario())

    assert first.startswith("id: 42\nevent: business-change\n")
    assert '"scope_key":"p1"' in first
    assert second.startswith("id: 44\nevent: business-change\n")
    assert '"scope_key":"__org__"' in second
    assert '"scope_key":"p2"' not in first + second
    assert '"previous_visible_sequence":42' in second


@pytest.mark.parametrize("scope,authorized,keep_org", [
    ("p1", (), False), ("__org__", ("p1",), False), ("__org__", ("p1", "p2"), True),
    ("__org__", ("p1", "p2", "p3"), True), ("__org__", ("p1", "p3"), False)])
def test_sse_filters_organization_flow_receipts_before_delivery(scope, authorized, keep_org):
    import json
    from copy import deepcopy

    from costflow.services.scalar_edit_delta import value_hash

    project_patch = {"schema_version": "project_flow_scope_patch.v1"}
    org_patch = {"schema_version": "flow_scope_patch.v2", "scope_key": "__org__", "target_context": {
        "payload_metadata": {"presentation": {"metadata": {"scope_status_summary": {
            "scope": {"authorized_project_ids": ["p1", "p2"]}, "private_p2_total": 1234}}}}}}
    authoritative = {"committed_delta": {"projects": {"p1": {"flow_scope_patches": [project_patch, org_patch]}}}}
    original = deepcopy(authoritative)
    item = _event(42).model_copy(update={"authoritative": authoritative, "content_hash": value_hash(authoritative)})

    async def scenario():
        stream = sse_event_stream(InMemoryChangeEventStore([item]), scope_key=scope,
            authorized_project_ids=authorized, after_event_id=41)
        try:
            return await anext(stream)
        finally:
            await stream.aclose()

    frame = asyncio.run(scenario())
    message = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
    patches = message["payload"]["committed_delta"]["projects"]["p1"]["flow_scope_patches"]
    assert patches == ([project_patch, org_patch] if keep_org else [project_patch])
    assert ("private_p2_total" in frame) is keep_org
    assert message["content_hash"] == value_hash(message["payload"])
    assert authoritative == original


@pytest.mark.parametrize("scope,authorized,keep", [
    ("p1", ("p1", "p2"), False), ("__org__", ("p1",), False),
    ("__org__", ("p1", "p2"), True)])
def test_sse_filters_source_flow_patches_and_rebinds_digest(scope, authorized, keep):
    import json
    from copy import deepcopy

    patch = {"scope_key": "__org__", "target_context": {"payload_metadata": {"presentation": {
        "metadata": {"scope_status_summary": {"scope": {"authorized_project_ids": ["p1", "p2"]}}}}}},
        "private_foreign_rows": [1234]}
    prepared = {"scope_key": "__org__", "project_ids": ["p1", "p2"], "base_root": "private-root"}
    body = {"source_flow_delta": {"schema_version": "source_flow_delta.v1", "patches": [patch]},
        "source_flow_prepared": prepared}
    original = deepcopy(body)
    item = _event(42, scope_key="__org__").model_copy(update={"authoritative": body, "content_hash": canonical_content_hash(body)})

    async def scenario():
        stream = sse_event_stream(InMemoryChangeEventStore([item]), scope_key=scope,
            authorized_project_ids=authorized, after_event_id=41)
        try:
            return await anext(stream)
        finally:
            await stream.aclose()

    frame = asyncio.run(scenario())
    message = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
    assert message["payload"]["source_flow_delta"]["patches"] == ([patch] if keep else [])
    assert message["payload"]["source_flow_prepared"] == (prepared if keep else None)
    assert ("private_foreign_rows" in frame) is keep
    assert message["content_hash"] == canonical_content_hash(message["payload"])
    assert body == original


def test_sse_does_not_certify_missing_retained_events_as_an_out_of_scope_gap():
    async def scenario():
        stream = sse_event_stream(InMemoryChangeEventStore([_event(44)]), scope_key="p1", after_event_id=41)
        try:
            return await anext(stream)
        finally:
            await stream.aclose()

    frame = asyncio.run(scenario())
    assert "previous_visible_sequence" not in frame


def test_runtime_event_scope_keys_preserve_an_explicit_org_project_subset() -> None:
    class MultiProjectProvider(_Provider):
        def project_master(self) -> list[dict]:
            return [
                {"project_uid": "p1", "revision": 1},
                {"project_uid": "p2", "revision": 1},
            ]

    result = asyncio.run(
        _runtime_event_scope_keys(
            MultiProjectProvider(),
            scope_key="__org__",
            user=UserContext(user_id="u1", role="editor", project_ids=["p1", "p2"]),
            project_ids=("p1",),
        )
    )

    assert result == ("__org__", "p1")


def test_project_manifest_and_sse_include_org_events_without_cross_project_leak() -> None:
    store = InMemoryChangeEventStore(
        [
            _event(42, scope_key="p1"),
            _event(43, scope_key="p2"),
            _event(44, scope_key="__org__"),
        ]
    )
    client = _client(store)
    manifest = client.get(
        "/runtime/snapshots/manifest",
        params={"scope_key": "p1", "view_key": "project_master"},
        headers=_headers(),
    )

    async def frames() -> tuple[str, str]:
        stream = sse_event_stream(store, scope_key="p1", after_event_id=41)
        return await anext(stream), await anext(stream)

    first, second = asyncio.run(frames())

    assert manifest.status_code == 200
    assert manifest.json()["event_sequence"] == 44
    assert first.startswith("id: 42\nevent: business-change\n")
    assert '"scope_key":"p1"' in first
    assert second.startswith("id: 44\nevent: business-change\n")
    assert '"scope_key":"__org__"' in second
    assert '"scope_key":"p2"' not in first + second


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


def test_apply_ai_cost_analysis_job_accepts_only_server_analysis_reference() -> None:
    repository = InMemoryBusinessRepository()
    client = _client(
        InMemoryChangeEventStore(),
        repository=repository,
        auth_backend=_MultiProjectAuth(),
    )
    payload = {
        "job_type": "apply_ai_cost_analysis",
        "scope": {"account_id": "u1", "org_id": "local"},
        "project_ids": ["untrusted-project"],
        "payload": {"analysis_id": "analysis-1", "expected_analysis_revision": 4},
        "client_job_id": "client-ai-1",
        "idempotency_key": "job-ai-1",
    }

    accepted = client.post("/jobs", json=payload, headers=_headers())
    extra_rows = client.post(
        "/jobs",
        json={
            **payload,
            "payload": {**payload["payload"], "rows": [{"code": "03-30-0010"}]},
            "idempotency_key": "job-ai-2",
        },
        headers=_headers(),
    )
    idempotency_conflict = client.post(
        "/jobs",
        json={
            **payload,
            "payload": {"analysis_id": "analysis-2", "expected_analysis_revision": 4},
        },
        headers=_headers(),
    )
    assert accepted.status_code == 200
    assert accepted.json()["job_type"] == "apply_ai_cost_analysis"
    assert accepted.json()["project_ids"] == ["p1", "p2"]
    assert extra_rows.status_code == 400
    assert extra_rows.json()["code"] == "invalid_apply_ai_payload"
    assert idempotency_conflict.status_code == 409
    assert idempotency_conflict.json()["code"] == "idempotency_key_reused"


def test_apply_ai_cost_analysis_admin_without_project_list_gets_explicit_global_scope() -> None:
    repository = InMemoryBusinessRepository()
    body = ComputeJobStartRequest(
        job_type="apply_ai_cost_analysis",
        payload={"analysis_id": "analysis-1", "expected_analysis_revision": 1},
        project_ids=["untrusted-project"],
        idempotency_key="ai-admin-1",
    )

    response = asyncio.run(
        repository.queue_compute_job(
            body,
            user=UserContext(user_id="admin-1", role="admin", project_ids=[]),
            operation_id="op-1",
            diagnostics_id="diag-1",
        )
    )

    assert response.project_ids == ["__all__"]

    with pytest.raises(MutationRejected, match="no project grant"):
        asyncio.run(
            repository.queue_compute_job(
                ComputeJobStartRequest(
                    job_type="apply_ai_cost_analysis",
                    payload={"analysis_id": "analysis-2", "expected_analysis_revision": 1},
                    idempotency_key="ai-editor-1",
                ),
                user=UserContext(user_id="editor-1", role="editor", project_ids=[]),
                operation_id="op-2",
                diagnostics_id="diag-2",
            )
        )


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


@pytest.mark.parametrize("fault", ["", "count", "hash", "more", "cursor"])
def test_complete_flow_direct_reader_retains_integrity_guards(monkeypatch, fault):
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    class DirectProvider(_Provider):
        calls = 0

        def read_complete_flow_projection_at_event(self, *, project_ids, event_sequence):
            self.calls += 1
            assert project_ids == ("p1",) and event_sequence == 7
            self.raw_result = {"details": [], "project_ids": list(project_ids), "source_complete": True,
                "empty_authority_verified": True, "projection_revision": "1", "output_revision": "1",
                "total_count": 1 if fault == "count" else 0, "logical_hash": "generation-1",
                "full_content_hash": "wrong" if fault == "hash" else canonical_flow_content_hash([]),
                "has_more": fault == "more", "next_cursor": "next" if fault == "cursor" else ""}
            return self.raw_result

        def flow_projection(self, **kwargs):
            raise AssertionError("complete reader must not load pages")

    provider = DirectProvider()
    import json

    original_encode = json.JSONEncoder.iterencode
    def no_intermediate_size_pass(encoder, value, *args, **kwargs):
        if value is getattr(provider, "raw_result", None):
            raise AssertionError("complete FLOW must not serialize its intermediate result for byte counting")
        return original_encode(encoder, value, *args, **kwargs)
    monkeypatch.setattr(json.JSONEncoder, "iterencode", no_intermediate_size_pass)

    def build():
        return asyncio.run(_runtime_complete_snapshot_payload(provider, view_key="flow", scope_key="p1",
            user=UserContext(user_id="u1", role="editor", project_ids=["p1"]),
            complete_flow=True, event_sequence=7))

    if fault:
        with pytest.raises(ReadModelUnavailable):
            build()
    else:
        assert build()["rows"] == []
    assert provider.calls == 1


@pytest.mark.parametrize("ready_during_read", [False, True])
def test_flow_bundle_remains_usable_when_project_financials_are_unavailable(ready_during_read):
    import gzip

    from costflow.services.cloud_financial_display import (
        CloudFinancialDisplayError,
        build_cloud_financial_display,
    )
    from costflow.services.cloud_runtime import canonical_flow_content_hash
    from costflow.services.flow_bundle import read_flow_bundle

    class IndependentFlowProvider(_Provider):
        financial_ready = False
        source_broken = False
        ready_during_read = False
        def require_runtime_project_inputs(self, query):
            if not self.financial_ready:
                raise ReadModelUnavailable("financial project generation is pending")
            return "ready"
        def financial_summary(self, **kwargs):
            if self.ready_during_read:
                self.financial_ready = True
            if not self.financial_ready:
                raise ReadModelUnavailable("financial project generation is pending")
            return super().financial_summary(**kwargs)
        def read_complete_flow_projection_at_event(self, *, project_ids, event_sequence):
            return {"details": [], "project_ids": list(project_ids), "source_complete": True,
                "empty_authority_verified": True, "projection_revision": "1", "output_revision": "1",
                "total_count": 0, "logical_hash": "generation-1",
                "full_content_hash": "bad" if self.source_broken else canonical_flow_content_hash([]),
                "has_more": False, "next_cursor": ""}

    events = InMemoryChangeEventStore()
    provider = IndependentFlowProvider()
    client = _client(events, provider=provider)
    params = {"scope_key": "p1", "view_key": "flow", "complete_flow": "true"}
    headers = {**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Accept-Encoding": "gzip"}
    response = client.get("/runtime/snapshots", params=params, headers=headers)
    assert response.status_code == 200, response.text
    decoded = read_flow_bundle([gzip.compress(response.content)])
    payload = decoded["payload"]
    assert payload["complete"] and payload["state"] == "verified_empty"
    metadata = payload["presentation"]["metadata"]
    assert "financial_contract" not in metadata
    args = dict(rows=[], columns=[], view_key="flow", scope_key="p1",
        snapshot_revision=payload["projection_revision"], financial_contract=None,
        scope_status_summary=metadata["scope_status_summary"], language="zh")
    display = build_cloud_financial_display(**args)
    assert display.project_metrics == {} and not display.contract_revision and not display.contract_hash
    assert "财务汇总暂不可用" in display.fixed_summary_text
    assert "0.00" not in display.fixed_summary_text
    for changes in ({"view_key": "cost_code"}, {"snapshot_revision": "wrong"}, {"scope_key": "other"},
                    {"scope_status_summary": {**metadata["scope_status_summary"], "flow_count": 5}}):
        with pytest.raises(CloudFinancialDisplayError):
            build_cloud_financial_display(**{**args, **changes})
    assert client.get("/runtime/snapshots", params=params, headers=_headers()).status_code == 503
    events.items.append(_event(1))
    if ready_during_read:
        provider.ready_during_read = True
        # A financial result acquired after an unavailable initial fence cannot
        # be published as though its generation was verified before the read.
        assert client.get("/runtime/snapshots", params=params, headers=headers).status_code == 503
    else:
        provider.financial_ready = True
    recovered = client.get("/runtime/snapshots", params=params, headers=headers)
    assert recovered.status_code == 200, recovered.text
    ready_metadata = read_flow_bundle([gzip.compress(recovered.content)])["payload"]["presentation"]["metadata"]
    assert ready_metadata["financial_contract"]["metrics"]
    assert ready_metadata["scope_status_summary"]["schema_version"] == "scope_status_summary.v1"
    provider.source_broken = True
    events.items.append(_event(2))
    assert client.get("/runtime/snapshots", params=params, headers=headers).status_code == 503


@pytest.mark.parametrize("flow_root", [False, True])
def test_runtime_flow_bundle_negotiation_uses_complete_authorized_entry(monkeypatch, flow_root):
    import hashlib
    import json

    from costflow.services.cloud_runtime import canonical_flow_content_hash

    class BundleProvider(_Provider):
        def read_complete_flow_projection_at_event(self, *, project_ids, event_sequence):
            assert project_ids == ("p1",)
            return {"details": [], "project_ids": list(project_ids), "source_complete": True,
                "empty_authority_verified": True, "projection_revision": "1", "output_revision": "1",
                "total_count": 0, "logical_hash": "generation-1", "full_content_hash": canonical_flow_content_hash([]),
                "has_more": False, "next_cursor": ""}

    client = _client(InMemoryChangeEventStore(), provider=BundleProvider())
    params = {"scope_key": "p1", "view_key": "flow", "complete_flow": "true"}
    headers = {**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Accept-Encoding": "gzip"}
    if flow_root:
        headers["X-CostFlow-Flow-Root"] = "flow_bucket_root.v1"
    # Both final encoders must reject capacity before caching a published body.
    # Retrying after restoring capacity must build a complete valid response.
    for limit in ("MAX_JSON_BYTES", "MAX_ENCODED_BYTES"):
        with monkeypatch.context() as capacity:
            capacity.setattr("business_api.runtime_snapshot_transfer." + limit, 1)
            for request_headers in (headers, _headers()):
                rejected = client.get("/runtime/snapshots", params=params, headers=request_headers)
                assert rejected.status_code == 503
    response = client.get("/runtime/snapshots", params=params, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["content-type"].startswith("application/x-costflow-flow-bundle+ndjson")
    lines = response.content.splitlines(keepends=True)
    frames = [json.loads(line) for line in lines]
    assert [frame["type"] for frame in frames] == ["header", "dictionary", "end"]
    assert frames[0]["envelope"]["scope_key"] == "p1"
    assert frames[0]["envelope"].get("content_hash_schema", "snapshot_canonical.v1") == (
        "flow_bucket_root.v1" if flow_root else "snapshot_canonical.v1")
    if flow_root:
        assert frames[0]["envelope"]["content_hash"] == frames[-1]["bucket_manifest"]["root"]
    assert frames[-1]["body_sha256"] == hashlib.sha256(b"".join(lines[:-1])).hexdigest()
    manifest_response = client.get("/runtime/snapshots/manifest", params=params, headers=headers)
    assert manifest_response.status_code == 200
    manifest_body = manifest_response.json()
    assert manifest_body["content_hash"] == frames[0]["envelope"]["content_hash"]
    expected_schema = "flow_bucket_root.v1" if flow_root else "snapshot_canonical.v1"
    assert manifest_body.get("content_hash_schema", "snapshot_canonical.v1") == expected_schema
    assert manifest_body["projections"][0].get("content_hash_schema", "snapshot_canonical.v1") == expected_schema
    opposite_headers = {**headers}
    if flow_root:
        opposite_headers.pop("X-CostFlow-Flow-Root")
    else:
        opposite_headers["X-CostFlow-Flow-Root"] = "flow_bucket_root.v1"
    opposite = client.get("/runtime/snapshots", params=params, headers=opposite_headers)
    assert opposite.status_code == 200
    opposite_header = json.loads(opposite.content.splitlines()[0])["envelope"]
    assert opposite_header.get("content_hash_schema", "snapshot_canonical.v1") != frames[0]["envelope"].get(
        "content_hash_schema", "snapshot_canonical.v1")
    def no_reencode(*args, **kwargs):
        raise AssertionError("cached bundle must be sent without rebuilding or recompressing")

    monkeypatch.setattr("business_api.runtime_snapshot_transfer.encode_flow_bundle", no_reencode)
    repeated = client.get("/runtime/snapshots", params=params, headers=headers)
    assert repeated.status_code == 200 and repeated.content == response.content
    repeated_opposite = client.get("/runtime/snapshots", params=params, headers=opposite_headers)
    assert repeated_opposite.status_code == 200 and repeated_opposite.content == opposite.content
    repeated_manifest = client.get("/runtime/snapshots/manifest", params=params, headers=headers)
    assert repeated_manifest.status_code == 200 and repeated_manifest.json() == manifest_body
    legacy = client.get("/runtime/snapshots", params=params, headers=_headers())
    assert legacy.status_code == 200
    preferences = client.get(frames[0]["preferences_resource"], params={"scope_key": "p1"}, headers=_headers())
    assert preferences.status_code == 200
    assert preferences.headers["cache-control"] == "private, no-store"
    assert preferences.json()["scope_key"] == "p1"
    assert legacy.json()["payload"] == {**frames[1]["payload_metadata"], "rows": [],
        "preferences": preferences.json()["preferences"]}
    assert client.get(frames[0]["preferences_resource"], params={"scope_key": "p1"},
        headers={key: value for key, value in _headers().items() if key.lower() != "authorization"}).status_code == 401
    for changes in ({"complete_flow": "false"}, {"cursor": "unexpected"}, {"view_key": "metrics"}):
        assert client.get("/runtime/snapshots", params={**params, **changes}, headers=headers).status_code == 400
    assert client.get("/runtime/snapshots", params=params,
        headers={**headers, "Accept-Encoding": "identity"}).status_code == 400
    assert client.get("/runtime/snapshots", params=params,
        headers={**headers, "X-CostFlow-Flow-Root": "unknown"}).status_code == 400
    assert client.get("/runtime/snapshots", params=params,
        headers={**_headers(), "X-CostFlow-Flow-Root": "flow_bucket_root.v1"}).status_code == 400


# Exact native split compensation stays on the existing HTTP/job boundary.
def _split_compensation_body():
    return {"job_type": "rebuild_split_rows", "idempotency_key": "compensate-one",
        "split_compensation": {"compensates_job_id": "old-split", "expected_output_revision": 7,
            "source_records": [{"source_key": "payment_lark", "record_key": "record-1"}]}}


@pytest.mark.parametrize("change", [
    {"job_type": "rebuild_vendor_resolution"}, {"scope": {"scope_kind": "global"}},
    {"payload": {"source_records": []}}, {"source_key": "payment_lark"},
    {"project_ids": ["p1"]}, {"source_batch_id": "batch"}, {"unknown": True},
])
def test_split_compensation_http_rejects_scope_overrides(change):
    client = _client(InMemoryChangeEventStore())
    response = client.post("/jobs", json={**_split_compensation_body(), **change}, headers=_headers())
    assert response.status_code == 422


@pytest.mark.parametrize("change", [
    {"source_records": []}, {"expected_output_revision": True},
    {"expected_output_revision": "7"}, {"compensates_job_id": " "}, {"extra": 1},
    {"source_records": [{"source_key": "unknown", "record_key": "one"}]},
    {"source_records": [{"source_key": "ramp", "record_key": " "}]},
    {"source_records": [{"source_key": "ramp", "record_key": "one", "extra": 1}]},
    {"source_records": [{"source_key": "ramp", "record_key": "one"}] * 2},
    {"source_records": [{"source_key": "ramp", "record_key": str(i)} for i in range(257)]},
])
def test_split_compensation_http_strict_identity(change):
    body = _split_compensation_body()
    body["split_compensation"].update(change)
    response = _client(InMemoryChangeEventStore()).post("/jobs", json=body, headers=_headers())
    assert response.status_code == 422


@pytest.mark.parametrize("identity", [
    {"role": "editor"}, {"org_id": "other"}, {"user_id": "local"}, {"force_password_change": True},
])
def test_split_compensation_http_denies_wrong_identity(identity):
    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(**{"user_id": "u1", "role": "admin", **identity})
    response = _client(InMemoryChangeEventStore(), auth_backend=Auth()).post(
        "/jobs", json=_split_compensation_body(), headers=_headers())
    assert response.status_code == 403


class _SplitCompensationCursor:
    def __init__(self):
        self.queries = []
        self.old = dict(job_id="old-split", audit_id="old-audit", job_type="rebuild_split_rows",
            status="succeeded", output_revision=7, owner_user_id="u1", operation_id="old-operation",
            cancel_requested_at=None, source_key="", source_batch_id="",
            output_source_key="", output_source_batch_id="", request_scope={"scope_version": 2,
                "scope_kind": "records", "source_contract_rebuild": True,
                "source_records": [{"source_key": "payment_lark", "record_key": "record-1"}]})
        self.downstream = [dict(job_type=kind, status="queued", attempts=0, started_at=None,
            output_revision=None, cancel_requested_at=None, project_ids=["p1"], request_scope={
                "scope_version": 2, "scope_kind": "records" if kind == "rebuild_vendor_resolution" else "projects",
                "source_contract_rebuild": True, "source_records": self.old["request_scope"]["source_records"],
                "write_project_ids": ["p1"]}) for kind in ("rebuild_vendor_resolution",
                    "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups")]
        self.sources = [dict(source_key="payment_lark", record_key="record-1", source_input={
            "source_batch_id": "fixed-batch", "amount": 1530}, leaf_count=3, stale_count=0)]
        self.versions = [{"scope_key": "global", "input_revision": 1}]
        self.hashes = {}
        self.saved = None
        self.mutation = None
        self.result = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, sql, params=()):
        text = " ".join(sql.split())
        self.queries.append((text, params))
        self.result = []
        if "split_compensation_target" in text:
            self.result = [self.old] if params[0] == self.old["job_id"] else []
        elif "split_compensation_downstream" in text:
            self.result = self.downstream
        elif "select project_id from cloud_project_master" in text:
            self.result = [{"project_id": "p1"}]
        elif "split_compensation_sources" in text:
            self.result = self.sources
        elif "split_compensation_manual_masters" in text:
            import re
            table = re.search(r"from ([a-z_]+) t where", text).group(1)
            self.result = [{"content_hash": self.hashes.get(table, "unchanged")}]
        elif "select scope_key,input_revision" in text:
            self.result = self.versions
        elif "select * from business_mutations" in text:
            self.result = [self.mutation] if self.mutation and params[0] == self.mutation["idempotency_key"] else []
        elif "select * from business_compute_jobs where audit_id" in text:
            self.result = [self.saved] if self.saved else []
        elif "select * from business_compute_jobs where idempotency_key" in text:
            self.result = [self.saved] if self.saved and params[0] == self.saved["idempotency_key"] else []
        elif "request_scope->'split_compensation'" in text:
            self.result = [self.saved] if self.saved else []
        elif text.startswith("insert into business_mutations"):
            self.mutation = dict(audit_id=params[0], user_id=params[3], entity_key=params[4],
                idempotency_key=params[6], operation="start", entity_type="compute_job", entity_id=params[7],
                payload=params[8].obj)
        elif text.startswith("insert into business_compute_jobs"):
            self.saved = dict(zip(("job_id", "audit_id", "operation_id", "diagnostics_id", "job_type",
                "project_ids", "source_key", "source_batch_id", "idempotency_key", "request_scope",
                "request_payload", "client_job_id"), [getattr(value, "obj", value) for value in params], strict=True))
            self.saved.update(status="queued", cache_scopes=[], source_detail="", rows_imported=0,
                rows_skipped=0, created_at="")
            self.result = [self.saved]
        elif not text.startswith("select pg_advisory_xact_lock"):
            raise AssertionError(text)

    async def fetchone(self):
        return self.result[0] if self.result else None

    async def fetchall(self):
        return self.result


def _split_compensation_repo(cur):
    from business_api.postgres_repository import PostgresBusinessRepository
    class Connection:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        def cursor(self): return cur
    class Pool:
        async def acquire(self): return Connection()
    return PostgresBusinessRepository("unused-offline", connection_pool=Pool())


async def _start_split_compensation(cur, body=None):
    return await _split_compensation_repo(cur).queue_compute_job(
        ComputeJobStartRequest(**(body or _split_compensation_body())),
        user=UserContext(user_id="u1", role="admin"), operation_id="new-operation", diagnostics_id="new-diagnostics")


@pytest.fixture
def split_permissions(monkeypatch):
    from types import SimpleNamespace

    from business_api import permissions
    async def allow(*args, **kwargs): return SimpleNamespace(allowed=True)
    monkeypatch.setattr(permissions, "check_business_permission", allow)


def test_split_compensation_repository_idempotency_and_changed_key(split_permissions):
    import copy
    cur = _SplitCompensationCursor()
    before = copy.deepcopy(cur.old)
    first = asyncio.run(_start_split_compensation(cur))
    cur.sources[0]["stale_count"] = 1  # Successful compensation changes current leaf revision.
    repeated = asyncio.run(_start_split_compensation(cur))
    assert first.job_id == repeated.job_id
    assert cur.old == before
    assert cur.saved["request_scope"]["source_records"] == cur.old["request_scope"]["source_records"]
    with pytest.raises(MutationRejected, match="already have a compensation"):
        asyncio.run(_start_split_compensation(cur, {**_split_compensation_body(), "idempotency_key": "different"}))
    writes = [sql for sql, _ in cur.queries if not sql.startswith("select") and not sql.startswith("/*")]
    assert len(writes) == 2
    assert all(sql.startswith("insert into business_") for sql in writes)
    original_locks = [i for i, (sql, params) in enumerate(cur.queries)
        if sql.startswith("select pg_advisory_xact_lock") and params == ("split-compensation:old-split",)]
    duplicate_reads = [i for i, (sql, _) in enumerate(cur.queries)
        if "request_scope->'split_compensation'" in sql]
    assert len(original_locks) == len(duplicate_reads) == 2
    assert all(lock < read for lock, read in zip(original_locks, duplicate_reads, strict=True))
    admission_locks = [i for i, (sql, _) in enumerate(cur.queries)
        if "pg_advisory_xact_lock(hashtextextended('costflow:compute-job-claim'" in sql]
    assert len(admission_locks) == 2
    assert all(lock < read for lock, read in zip(admission_locks, duplicate_reads, strict=True))


@pytest.mark.parametrize("fault", ["owner", "job_type", "status", "revision", "output", "scope", "deleted", "leaf",
    "downstream_started", "vendor_coverage", "project_coverage"])
def test_split_compensation_repository_rejects_unbound_evidence(split_permissions, fault):
    cur = _SplitCompensationCursor()
    if fault == "owner":
        cur.old["owner_user_id"] = "other"
    if fault == "job_type":
        cur.old["job_type"] = "rebuild_vendor_resolution"
    if fault == "status":
        cur.old["status"] = "failed"
    if fault == "revision":
        cur.old["output_revision"] = 8
    if fault == "output":
        cur.old["output_source_batch_id"] = "changed"
    if fault == "scope":
        cur.old["request_scope"]["source_records"] = []
    if fault == "deleted":
        cur.sources = []
    if fault == "leaf":
        cur.sources[0]["stale_count"] = 1
    if fault == "downstream_started":
        cur.downstream[-1]["attempts"] = 1
    if fault == "vendor_coverage":
        cur.downstream[0]["request_scope"]["source_records"] = []
    if fault == "project_coverage":
        cur.downstream = cur.downstream[:-1]
    with pytest.raises(MutationRejected):
        asyncio.run(_start_split_compensation(cur))
    assert cur.saved is None and cur.mutation is None


@pytest.mark.parametrize("changed", ["source", "input_revision", "split_rows", "cell_state",
    "business_retained_flow_recognition",
    "cloud_contract_row_overrides", "cloud_project_master", "cloud_vendor_master", "cloud_cost_code_dict",
    "cloud_contract_ledger", "cloud_contract_ledger_lines", "cloud_custom_cell_values"])
@pytest.mark.parametrize("after_output", [False, True])
def test_split_compensation_worker_rechecks_fixed_inputs(split_permissions, changed, after_output):
    from business_api.split_compensation import validate_split_compensation
    cur = _SplitCompensationCursor()
    asyncio.run(_start_split_compensation(cur))
    job = {**cur.saved, "_dependency_guard": object()}
    asyncio.run(validate_split_compensation(cur, job, after_output=after_output))
    if changed == "source":
        cur.sources[0]["source_input"]["amount"] = 9
    elif changed == "input_revision":
        cur.versions[0]["input_revision"] = 2
    else:
        cur.hashes[changed] = "changed-input"
    with pytest.raises(MutationRejected, match="inputs changed"):
        asyncio.run(validate_split_compensation(cur, job, after_output=after_output))


def test_split_compensation_worker_keeps_derived_revision_out_of_input_proof(split_permissions):
    from business_api.split_compensation import validate_split_compensation
    cur = _SplitCompensationCursor()
    cur.versions = []  # Legacy rows are still protected by content digests.
    asyncio.run(_start_split_compensation(cur))
    cur.versions = []
    job = {**cur.saved, "_dependency_guard": object(), "output_revision": 999}
    asyncio.run(validate_split_compensation(cur, job, after_output=True))
    cur.hashes["split_rows"] = "manual-amount-or-project-or-code-changed"
    with pytest.raises(MutationRejected):
        asyncio.run(validate_split_compensation(cur, job))


@pytest.mark.parametrize("before,after", [("empty", "inserted"), ("original", "changed")])
@pytest.mark.parametrize("after_output", [False, True])
def test_split_compensation_retained_pins_fence_legacy_empty_input_vector(
        split_permissions, before, after, after_output):
    from business_api.split_compensation import validate_split_compensation

    cur = _SplitCompensationCursor()
    cur.versions = []
    cur.hashes["business_retained_flow_recognition"] = before
    asyncio.run(_start_split_compensation(cur))
    job = {**cur.saved, "_dependency_guard": object()}
    asyncio.run(validate_split_compensation(cur, job, after_output=after_output))
    cur.hashes["business_retained_flow_recognition"] = after
    with pytest.raises(MutationRejected, match="inputs changed"):
        asyncio.run(validate_split_compensation(cur, job, after_output=after_output))


def test_split_compensation_retained_pins_use_exact_source_record_pairs():
    from business_api.split_compensation import _manual_master_hashes

    cur = _SplitCompensationCursor()
    records = (("payment_lark", "same-key"), ("ramp", "another-key"))
    hashes = asyncio.run(_manual_master_hashes(cur, records))
    assert "business_retained_flow_recognition" in hashes
    query, params = next((sql, params) for sql, params in cur.queries
                         if "from business_retained_flow_recognition t" in sql)
    assert "selected.source_key=t.source_key and selected.record_key=t.record_key" in query
    assert params == (["payment_lark", "ramp"], ["same-key", "another-key"])
    assert "coalesce(string_agg(row_hash,'' order by row_hash),'')" in query


def test_split_compensation_disjoint_subsets_do_not_consume_empty_siblings(split_permissions):
    cur = _SplitCompensationCursor()
    original_records = cur.old["request_scope"]["source_records"]
    original_records.extend([
        {"source_key": "payment_lark", "record_key": "record-2"},
        {"source_key": "payment_lark", "record_key": "deleted-empty-sibling"}])
    first = asyncio.run(_start_split_compensation(cur))
    # Only the second active record is selected. The empty sibling is never read
    # by the handler, materialized, or allowed to block the disjoint repair.
    body = _split_compensation_body()
    body["idempotency_key"] = "compensate-second"
    body["split_compensation"]["source_records"][0]["record_key"] = "record-2"
    cur.sources[0]["record_key"] = "record-2"
    second = asyncio.run(_start_split_compensation(cur, body))
    assert first.job_id != second.job_id
    assert cur.saved["request_scope"]["source_records"] == body["split_compensation"]["source_records"]
    assert len(original_records) == 3


def test_split_compensation_input_hash_is_independent_of_database_collation(split_permissions):
    import copy
    cur = _SplitCompensationCursor()
    cur.old["request_scope"]["source_records"].append({"source_key": "payment_lark", "record_key": "Record-2"})
    second = copy.deepcopy(cur.sources[0])
    second["record_key"] = "Record-2"
    cur.sources.append(second)  # Database collation need not equal Python identifier ordering.
    body = _split_compensation_body()
    body["split_compensation"]["source_records"] = copy.deepcopy(cur.old["request_scope"]["source_records"])
    asyncio.run(_start_split_compensation(cur, body))
    assert cur.saved["request_scope"]["source_records"][0]["record_key"] == "Record-2"


@pytest.mark.parametrize("active_session", [True, False])
def test_split_compensation_http_real_route_to_repository(split_permissions, active_session):
    from business_api.sessions import SessionCheckError
    class Auth(_Auth):
        async def user_from_bearer(self, token): return UserContext(user_id="u1", role="admin")
    class Session:
        async def require_active(self, *, user, session_id):
            assert user.user_id == "u1" and session_id == "session-1"
            if not active_session:
                raise SessionCheckError("session_inactive", "session is inactive")
    client = _client(InMemoryChangeEventStore(), auth_backend=Auth())
    cur = _SplitCompensationCursor()
    client.app.state.repository = _split_compensation_repo(cur)
    client.app.state.session_checker = Session()
    response = client.post("/jobs", json=_split_compensation_body(), headers=_headers())
    assert response.status_code == (200 if active_session else 401), response.text
    if active_session:
        assert response.json()["status"] == "queued"
        assert cur.saved["request_scope"]["scope_kind"] == "records"
    else:
        assert cur.saved is None


def test_split_compensation_claim_barrier_covers_global_ready_and_exact_target():
    from business_api.compute_projection_jobs import (
        _split_compensation_ready_sql,
        _validated_compute_job_target_order,
        claim_compute_job,
    )
    class Cursor:
        def __init__(self): self.queries = []
        async def execute(self, sql, params=()): self.queries.append(sql)
        async def fetchone(self): return {"acquired": True} if len(self.queries) == 1 else None
        async def fetchall(self): return []
    cur = Cursor()
    assert asyncio.run(claim_compute_job(cur, worker_id="worker", target_job_id="old-vendor")) is None
    sql = cur.queries[-1]
    assert _split_compensation_ready_sql("global_job") in sql
    assert _split_compensation_ready_sql("candidate_job") in sql
    assert "compensation.status<>'succeeded'" in sql
    assert "business_flow_projection_outputs output" in sql
    assert asyncio.run(_validated_compute_job_target_order(cur, target_job_ids=["old-vendor"])) == ()
    assert _split_compensation_ready_sql("job") in cur.queries[-1]


def test_hidden_project_keeps_source_rows_and_reports_unavailable_costs():
    from costflow.services.cloud_financial_display import (
        CloudFinancialDisplayError,
        build_cloud_financial_display,
    )

    class HiddenProject(_Provider):
        def hidden_financial_projects(self, project_ids):
            return set(project_ids) & {"p1"}

        def financial_summary(self, **kwargs):
            raise AssertionError("a hidden project has no published cost")

    snapshot = asyncio.run(_runtime_complete_snapshot_payload(
        HiddenProject(), view_key="off_process_cost", scope_key="p1",
        user=UserContext(user_id="u1", role="editor"), preferences={},
    ))
    assert len(snapshot["rows"]) == 1
    metadata = snapshot["presentation"]["metadata"]
    summary = metadata["scope_status_summary"]
    options = dict(rows=(), columns=(), view_key="off_process_cost", scope_key="p1",
                   snapshot_revision="1", financial_contract=None)
    display = build_cloud_financial_display(**options, scope_status_summary=summary)
    assert not display.financial_available and not display.contract_revision
    with pytest.raises(CloudFinancialDisplayError):
        build_cloud_financial_display(**options, scope_status_summary={**summary, "flow_count": -1})
    with pytest.raises(CloudFinancialDisplayError):
        build_cloud_financial_display(**{**options, "view_key": "contract_ledger"}, scope_status_summary=summary)

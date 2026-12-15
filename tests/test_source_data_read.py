from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.config import Settings
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.source_data_read import (
    PostgresSourceDataProvider,
    create_source_data_router,
)
from costflow.services.business_api_client import ConditionalReadResult
from costflow.services.source_data_read import SourceDataReadService


def _source_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "source_key": "speed_lark",
        "record_key": "speed_lark:request:cf-1",
        "flow_type": "Speed Lark",
        "request_no": "CF-1",
        "status": "Approved",
        "desc_project": "Project One",
        "desc_cost_code": "03-100",
        "sw_cost_code": "03-100",
        "amount": "125.50",
        "url": "https://example.test/source/1",
        "source_artifact_path": "cloud://imports/speed.xlsx",
        "source_sheet": "Requests",
        "source_row": 8,
        "source_record_id": "external-1",
        "source_batch_id": "batch-7",
        "imported_at": 1234.0,
        "updated_at": 1240.0,
        "revision": 9,
        "content_hash": "d" * 64,
        "fingerprint_revision": 12,
        "raw_json": {"Request No": "CF-1", "Amount": "125.50"},
        "recognition_rows": [
            {
                "project_id": "p-1",
                "project_name": "Project One",
                "cost_code": "03-100",
                "cost_code_state": "confirmed",
            }
        ],
        "projection_revision": 41,
    }
    row.update(overrides)
    return row


class _Runner:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self.rows = [dict(row) for row in rows]
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def __call__(self, query: str, params: tuple[Any, ...]):
        self.calls.append((query, params))
        if "max(output_revision)" in query:
            return [{"projection_revision": 41}]
        return list(self.rows)


class _MixedLeafRevisionRunner:
    """Simulate a valid current leaf retained from before a scoped rebuild."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.latest_revision = 42
        self.rows = [_source_row()]

    def __call__(self, query: str, params: tuple[Any, ...]):
        self.calls.append((query, params))
        if "max(output_revision)" in query:
            return [{"projection_revision": self.latest_revision}]
        if "leaf.output_revision=%s" in query:
            if "left join lateral" in query.lower():
                return [_source_row(recognition_rows=[])]
            return []
        return list(self.rows)


def test_provider_returns_authoritative_row_with_raw_canonical_and_provenance() -> None:
    runner = _Runner([_source_row()])
    provider = PostgresSourceDataProvider(query_runner=runner)

    payload = provider.source_row(
        source_key="speed_lark",
        record_key="speed_lark:request:cf-1",
    )

    assert payload["schema_version"] == "source_data.row.v1"
    assert payload["source_type"] == "speed_lark"
    assert payload["raw_fields"] == {"Request No": "CF-1", "Amount": "125.50"}
    assert payload["canonical_fields"]["request_no"] == "CF-1"
    assert payload["canonical_fields"]["amount"] == "125.50"
    assert payload["provenance"] == {
        "source_artifact_path": "cloud://imports/speed.xlsx",
        "source_sheet": "Requests",
        "logical_row": 8,
        "source_record_id": "external-1",
        "source_batch_id": "batch-7",
        "imported_at": 1234.0,
        "updated_at": 1240.0,
    }
    assert payload["recognized_project_ids"] == ["p-1"]
    assert payload["recognition"][0]["cost_code"] == "03-100"
    assert payload["revision"] == 9
    assert payload["content_hash"] == "d" * 64
    assert payload["fingerprint_revision"] == 12
    assert "source.org_id=%s" in runner.calls[-1][0]


def test_source_row_recognition_keeps_a_current_leaf_from_a_prior_revision() -> None:
    runner = _MixedLeafRevisionRunner()

    payload = PostgresSourceDataProvider(query_runner=runner).source_row(
        source_key="speed_lark",
        record_key="speed_lark:request:cf-1",
    )

    assert payload["projection_revision"] == 42
    assert payload["recognized_project_ids"] == ["p-1"]
    query, params = runner.calls[-1]
    assert "leaf.is_leaf=true" in query
    assert "leaf.output_revision=%s" not in query
    assert 42 not in params
    assert params == (
        "local",
        "local",
        "speed_lark",
        "speed_lark:request:cf-1",
    )
    assert query.count("%s") == len(params)


def test_project_source_page_keeps_a_current_leaf_from_a_prior_revision() -> None:
    runner = _MixedLeafRevisionRunner()

    payload = PostgresSourceDataProvider(query_runner=runner).project_source_rows(
        project_id="p-1",
    )

    assert payload["projection_revision"] == 42
    assert [row["record_key"] for row in payload["rows"]] == [
        "speed_lark:request:cf-1"
    ]
    query, params = runner.calls[-1]
    assert "leaf.is_leaf=true" in query
    assert "leaf.recognized_project_id=%s" in query
    assert "leaf.output_revision=%s" not in query
    assert 42 not in params
    assert params == ("local", "local", "p-1", 201)
    assert query.count("%s") == len(params)


def test_project_source_cursor_remains_bound_to_the_latest_projection_identity() -> None:
    runner = _MixedLeafRevisionRunner()
    runner.rows = [
        _source_row(record_key="speed_lark:request:cf-1"),
        _source_row(record_key="speed_lark:request:cf-2"),
    ]
    provider = PostgresSourceDataProvider(query_runner=runner)

    first = provider.project_source_rows(project_id="p-1", limit=1)

    assert first["next_cursor"]
    runner.latest_revision = 43
    with pytest.raises(ValueError, match="revision changed"):
        provider.project_source_rows(
            project_id="p-1",
            limit=1,
            cursor=first["next_cursor"],
        )


def test_provider_reuses_existing_bounded_read_model_query_path() -> None:
    runner = _Runner([_source_row()])

    class _ReadProvider:
        _org_id = "org-1"
        _fetchall = runner

    provider = PostgresSourceDataProvider.from_read_model_provider(_ReadProvider())

    assert provider.org_id == "org-1"
    assert (
        provider.source_row(source_key="speed_lark", record_key="speed_lark:request:cf-1")[
            "record_key"
        ]
        == "speed_lark:request:cf-1"
    )


def test_app_registers_source_data_routes_only_for_postgres_read_authority() -> None:
    def paths(app: FastAPI) -> set[str]:
        return {
            route.path
            for mounted in app.routes
            for route in getattr(
                getattr(mounted, "original_router", None),
                "routes",
                (mounted,),
            )
            if hasattr(route, "path")
        }

    settings = Settings(
        api_version="0.1.0",
        min_client_version="2.2.0",
        supabase_url="x",
        supabase_anon_key="x",
    )
    postgres_app = create_app(
        settings,
        read_model_provider=PostgresReadModelProvider(
            "postgresql://offline",
            query_runner=_Runner([]),
        ),
    )
    postgres_paths = paths(postgres_app)
    assert "/read-models/source-data/rows/{source_key}/{record_key:path}" in postgres_paths
    assert "/read-models/source-data/projects/{project_id:path}" in postgres_paths

    memory_paths = paths(create_app(settings))
    assert not any(path.startswith("/read-models/source-data/") for path in memory_paths)


def test_row_content_hash_is_stable_across_database_aggregate_order() -> None:
    recognition = [
        {"project_id": "p-2", "cost_code": "04-100"},
        {"project_id": "p-1", "cost_code": "03-100"},
    ]
    first = PostgresSourceDataProvider(
        query_runner=_Runner([_source_row(recognition_rows=recognition)])
    ).source_row(source_key="speed_lark", record_key="speed_lark:request:cf-1")
    second = PostgresSourceDataProvider(
        query_runner=_Runner([_source_row(recognition_rows=list(reversed(recognition)))])
    ).source_row(source_key="speed_lark", record_key="speed_lark:request:cf-1")

    assert first["recognition"] == second["recognition"]
    assert first["content_hash"] == second["content_hash"]


def test_provider_project_page_uses_exact_project_and_revision_bound_cursor() -> None:
    runner = _Runner(
        [
            _source_row(record_key="speed_lark:request:cf-1"),
            _source_row(
                source_key="ramp",
                record_key="ramp:line:a:occ:1",
                flow_type="Ramp",
            ),
            _source_row(
                source_key="payment_lark",
                record_key="payment_lark:request:p-2",
                flow_type="Payment Lark",
            ),
        ]
    )
    provider = PostgresSourceDataProvider(query_runner=runner)

    first = provider.project_source_rows(project_id="p-1", source_keys=("ramp",), limit=2)

    assert len(first["rows"]) == 2
    assert first["has_more"] is True
    assert first["next_cursor"]
    query, params = runner.calls[-1]
    assert "leaf.recognized_project_id=%s" in query
    assert "source.source_key=any(%s)" in query
    assert "p-1" in params
    assert ["ramp"] in params

    runner.rows = [_source_row(source_key="ramp", record_key="ramp:line:z:occ:1")]
    second = provider.project_source_rows(
        project_id="p-1",
        source_keys=("ramp",),
        limit=2,
        cursor=first["next_cursor"],
    )
    assert second["has_more"] is False
    assert "(source.source_key,source.record_key)>(%s,%s)" in runner.calls[-1][0]

    runner.rows = []
    runner.calls.clear()
    with pytest.raises(ValueError, match="cursor scope"):
        provider.project_source_rows(
            project_id="p-2",
            source_keys=("ramp",),
            limit=2,
            cursor=first["next_cursor"],
        )


def test_router_allows_non_hidden_cross_project_read_and_enforces_org_identity() -> None:
    assigned = _source_row()
    provider = PostgresSourceDataProvider(query_runner=_Runner([assigned]))
    user = UserContext(user_id="u-1", role="editor", org_id="local", project_ids=["p-2"])

    async def require_user() -> UserContext:
        return user

    app = FastAPI()
    app.include_router(create_source_data_router(provider, require_user=require_user))
    client = TestClient(app)

    cross_project = client.get(
        "/read-models/source-data/rows/speed_lark/speed_lark%3Arequest%3Acf-1"
    )
    assert cross_project.status_code == 200
    project_visible = client.get("/read-models/source-data/projects/p-1")
    assert project_visible.status_code == 200

    provider._query_runner = _Runner([_source_row(recognition_rows=[])])
    allowed = client.get("/read-models/source-data/rows/speed_lark/speed_lark%3Arequest%3Acf-1")
    assert allowed.status_code == 200
    assert allowed.json()["payload"]["record_key"] == "speed_lark:request:cf-1"

    user.org_id = "other-org"
    cross_org = client.get("/read-models/source-data/rows/speed_lark/speed_lark%3Arequest%3Acf-1")
    assert cross_org.status_code == 403
    assert cross_org.json()["detail"]["code"] == "organization_access_denied"


def test_fresh_grants_are_org_bound_never_cached_and_require_unchanged_objects(monkeypatch):
    from types import SimpleNamespace

    from business_api import native_approval_instances as native
    from costflow.integrations.native_approval_source import SCHEMA
    from costflow.integrations.native_attachments import approval_files, approval_link

    uid = "00000000-0000-0000-0000-000000000023"
    base = "https://lf16-approval-file-sign.larksuitecdn.com/f/receipt?x-expires=10000&x-signature="
    cell = {"type": "attachmentV2", "id": "proof", "value": [base + "before"], "ext": "receipt.pdf"}
    packet = dict(instance_code=uid, tenant_key="test", schema=SCHEMA, approval_code=native.SPEED,
                  source_identity=["speed_lark", "external-1"], request_no="CF-1",
                  approval_files=[m for m, _ in approval_files([cell])])
    provider = PostgresSourceDataProvider(query_runner=_Runner([
        _source_row(raw_json={"_original_form": packet}, url=approval_link(uid))]))
    user = UserContext(user_id="u-1", role="editor", org_id="local")

    async def require_user():
        return user

    class Transport:
        async def __aenter__(self):
            self.provider = SimpleNamespace(settings=SimpleNamespace(tenant_key="test", org_id="local"))
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, **kw):
            assert method == "GET" and path.endswith(uid)
            return {"data": dict(instance_code=uid, approval_code=native.SPEED, serial_number="CF-1", form=[cell])}

    monkeypatch.setattr(native, "LarkReadTransport", Transport)
    app = FastAPI()
    app.include_router(create_source_data_router(provider, require_user=require_user))
    client = TestClient(app)
    path = "/read-models/source-data/attachments/speed_lark/speed_lark%3Arequest%3Acf-1"
    cell["value"] = [base + "after"]
    response = client.get(path)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    service = SourceDataReadService(SimpleNamespace(read_model_conditional=lambda p: SimpleNamespace(
        not_modified=False, envelope=client.get(p).json())))
    files = service.read_attachments(dict(source_key="speed_lark", record_key="speed_lark:request:cf-1",
                                         link=approval_link(uid)))
    assert files[0]["url"] == base + "after"
    cell["value"] = [base.replace("receipt", "wrong") + "another"]
    bad = client.get(path)
    assert bad.status_code == 503 and "x-signature" not in bad.text
    user = user.model_copy(update={"org_id": "other"})
    assert client.get(path).status_code == 403


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []

    def read_model_conditional(self, path: str, *, params=None, etag: str = ""):
        del etag
        clean_params = list(params or [])
        self.calls.append((path, clean_params))
        return ConditionalReadResult(
            not_modified=False,
            envelope={"payload": {"rows": [{"record_key": "rk"}], "has_more": False}},
            etag="etag-1",
            status=200,
        )


def test_desktop_service_reads_row_and_project_page_without_local_fallback() -> None:
    client = _Client()
    service = SourceDataReadService(client)

    row = service.read_row(source_key="speed_lark", record_key="speed:lark/1")
    page = service.read_project_page(
        project_id="project/one",
        source_keys=("speed_lark", "ramp"),
        cursor="next",
        limit=250,
    )

    assert row["rows"][0]["record_key"] == "rk"
    assert page["has_more"] is False
    assert client.calls[0][0].endswith("/speed_lark/speed%3Alark%2F1")
    assert client.calls[1] == (
        "/read-models/source-data/projects/project%2Fone",
        [
            ("source_keys", "speed_lark"),
            ("source_keys", "ramp"),
            ("limit", "250"),
            ("cursor", "next"),
        ],
    )

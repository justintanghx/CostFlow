from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from business_api import create_app
from business_api.analysis_projections import read_analysis_projection
from business_api.config import Settings
from business_api.models import TokenResponse, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from costflow.cost_logic import FEE_SUBCONTRACTOR, classify_fee_category
from costflow.services.analysis_views import build_cost_metrics_analysis_view


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        raise AssertionError("sign-in is outside this read-model contract")

    async def user_from_bearer(self, token: str) -> UserContext:
        scopes = {
            "user-1": ["project-1", "project-2"],
            "user-2": ["project-2"],
            "no-projects": [],
        }
        return UserContext(user_id=token, role="editor", project_ids=scopes[token])


class _AnalysisRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.flow_metadata = {
            "output_revision": 7,
            "generated_at": "2026-07-11T10:00:00+00:00",
            "cost_code_count": 3,
            "cost_code_revision_sum": 6,
            "project_count": 2,
            "project_revision_sum": 5,
        }
        self.rollup_metadata = {
            "output_revision": 9,
            "generated_at": "2026-07-11T10:05:00+00:00",
            "project_count": 2,
            "project_revision_sum": 5,
        }
        self.supplier_metadata = {
            "output_revision": 12,
            "generated_at": "2026-07-11T10:10:00+00:00",
            "vendor_resolution_revision": 11,
            "vendor_master_count": 2,
            "vendor_master_revision_sum": 7,
            "project_count": 2,
            "project_revision_sum": 5,
        }
        self.cost_rows = [
            {
                "sort_key": "0:01-00-0010",
                "scope_cost_code": "01-00-0010",
                "flow_count": 2,
                "split_amount": 30,
                "flow_cost_codes": "01-00-0010",
            },
            {
                "sort_key": "0:01-00-0020",
                "scope_cost_code": "01-00-0020",
                "flow_count": 1,
                "split_amount": 20,
                "flow_cost_codes": "01-00-0020",
            },
            {
                "sort_key": "1:__unmatched__",
                "scope_cost_code": "",
                "flow_count": 1,
                "split_amount": 5,
                "flow_cost_codes": "99-99-9999",
            },
        ]
        self.fee_rows = [
            {
                "sort_key": "0:material",
                "fee_category_key": "material",
                "flow_count": 1,
                "split_amount": 20,
            },
            {
                "sort_key": "1:labor",
                "fee_category_key": "labor",
                "flow_count": 2,
                "split_amount": 30,
            },
            {
                "sort_key": "3:other",
                "fee_category_key": "other",
                "flow_count": 1,
                "split_amount": 5,
            },
        ]
        self.metric_rows = [
            {
                "sort_key": "metrics:project-1",
                "project_id": "project-1",
                "project_name": "Project One",
                "area": 120,
                "budget_amount": 1000,
                "dynamic_cost": 400,
                "budget_unit_metric": 1000 / 120,
                "dynamic_unit_metric": 400 / 120,
            },
            {
                "sort_key": "metrics:project-2",
                "project_id": "project-2",
                "project_name": "Project Two",
                "area": 0,
                "budget_amount": 500,
                "dynamic_cost": 0,
                "budget_unit_metric": None,
                "dynamic_unit_metric": None,
            },
        ]
        self.supplier_rows = [
            {
                "sort_key": "0:Home Depot:V-1",
                "group_key": "master:V-1",
                "section": "confirmed",
                "vendor_id": "V-1",
                "vendor_number": "V-001",
                "vendor_name": "Home Depot",
                "vendor_scope_of_work": "Materials",
                "flow_count": 2,
                "split_amount": 15,
            },
            {
                "sort_key": "0:Zero Flow Vendor:V-2",
                "group_key": "master:V-2",
                "section": "confirmed",
                "vendor_id": "V-2",
                "vendor_number": "V-002",
                "vendor_name": "Zero Flow Vendor",
                "vendor_scope_of_work": "Other",
                "flow_count": 0,
                "split_amount": 0,
            },
            {
                "sort_key": "1:Mystery Payee",
                "group_key": "unmatched:Mystery Payee",
                "section": "unconfirmed",
                "vendor_id": "",
                "vendor_number": "",
                "vendor_name": "Mystery Payee",
                "vendor_scope_of_work": "",
                "flow_count": 1,
                "split_amount": 7,
            },
        ]

    def __call__(self, query: str, params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        self.calls.append((normalized, params))
        if "from business_supplier_rollup_outputs" in normalized:
            row = dict(self.supplier_metadata)
            project_ids = next((set(value) for value in params if isinstance(value, list)), set())
            row["project_count"] = len(project_ids)
            row["project_revision_sum"] = len(project_ids) * 2
            return [row]
        if "from business_flow_projection_outputs" in normalized:
            row = dict(self.flow_metadata)
            project_ids = next((set(value) for value in params if isinstance(value, list)), set())
            row["project_count"] = len(project_ids)
            row["project_revision_sum"] = len(project_ids) * 2
            return [row]
        if "from business_project_rollup_outputs" in normalized:
            row = dict(self.rollup_metadata)
            project_ids = next((set(value) for value in params if isinstance(value, list)), set())
            row["project_count"] = len(project_ids)
            row["project_revision_sum"] = len(project_ids) * 2
            return [row]
        if "from business_project_rollup_rows" in normalized:
            return self._page(self.metric_rows, params)
        if "from business_supplier_rollup_rows" in normalized:
            return self._page(self.supplier_rows, params)
        if "from business_flow_projection_rows" in normalized:
            if "fee_category_key" in normalized:
                return self._page(self.fee_rows, params)
            return self._page(self.cost_rows, params)
        raise AssertionError(f"unexpected analysis query: {normalized}")

    @staticmethod
    def _page(rows: list[dict[str, Any]], params: tuple[Any, ...]):
        project_ids = next((set(value) for value in params if isinstance(value, list)), set())
        cursor_key = next(
            (str(value) for value in params if str(value).startswith(("0:", "1:", "metrics:"))),
            "",
        )
        limit = int(params[-1])
        return [
            row
            for row in rows
            if row["sort_key"] > cursor_key
            and (not row.get("project_id") or row["project_id"] in project_ids)
        ][:limit]


def _client(runner: _AnalysisRunner) -> TestClient:
    provider = PostgresReadModelProvider("postgresql://offline", query_runner=runner)
    app = create_app(
        Settings(
            api_version="0.1.0",
            min_client_version="2.2.0",
            supabase_url="http://kong:8000",
            supabase_anon_key="anon",
        ),
        auth_backend=_Auth(),
        read_model_provider=provider,
    )
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-CostFlow-Client-Version": "2.2.0",
    }


def test_analysis_projection_requires_auth_and_fails_closed_unknown_view() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    missing_auth = client.get(
        "/read-models/analysis/cost_code",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
    )
    unknown = client.get(
        "/read-models/analysis/vendor",
        headers=_headers("user-1"),
    )
    denied = client.get(
        "/read-models/analysis/supplier",
        params={"project_ids": "project-1"},
        headers=_headers("user-2"),
    )

    assert missing_auth.status_code == 401
    assert missing_auth.json()["code"] == "missing_bearer_token"
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "unknown_analysis_projection"
    assert denied.status_code == 403
    assert denied.json()["code"] == "project_access_denied"
    assert runner.calls == []


def test_supplier_projection_is_scoped_keyset_revisioned_and_cacheable() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)
    params = {"project_ids": "project-1", "limit": 2, "org_id": "other-org"}

    first = client.get(
        "/read-models/analysis/supplier",
        params=params,
        headers=_headers("user-1"),
    )

    assert first.status_code == 200
    payload = first.json()["payload"]
    assert payload["view_key"] == "supplier"
    assert payload["project_ids"] == ["project-1"]
    assert payload["component_revisions"] == {
        "supplier_rollup": 12,
        "vendor_resolution": 11,
        "vendor_master_count": 2,
        "vendor_master_revision_sum": 7,
        "project_count": 1,
        "project_revision_sum": 2,
    }
    assert payload["has_more"] is True
    assert payload["next_cursor"]
    assert first.json()["snapshot_version"] == payload["projection_revision"]
    assert payload["rows"] == [
        {
            "row_key": "supplier:master:V-1",
            "section": "confirmed",
            "group_key": "master:V-1",
            "values": {
                "vendor_id": "V-1",
                "vendor_number": "V-001",
                "vendor_name": "Home Depot",
                "vendor_scope_of_work": "Materials",
                "flow_count": 2,
                "split_amount": 15.0,
            },
        },
        {
            "row_key": "supplier:master:V-2",
            "section": "confirmed",
            "group_key": "master:V-2",
            "values": {
                "vendor_id": "V-2",
                "vendor_number": "V-002",
                "vendor_name": "Zero Flow Vendor",
                "vendor_scope_of_work": "Other",
                "flow_count": 0,
                "split_amount": 0.0,
            },
        },
    ]
    etag = first.headers["etag"]
    assert etag == f'"{payload["canonical_hash"]}"'
    cached = client.get(
        "/read-models/analysis/supplier",
        params=params,
        headers=_headers("user-1") | {"If-None-Match": etag},
    )
    assert cached.status_code == 304

    second = client.get(
        "/read-models/analysis/supplier",
        params={
            "project_ids": "project-1",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert second.status_code == 200
    assert second.json()["snapshot_version"] == payload["projection_revision"]
    assert second.json()["payload"]["rows"] == [
        {
            "row_key": "supplier:unmatched:Mystery Payee",
            "section": "unconfirmed",
            "group_key": "unmatched:Mystery Payee",
            "values": {
                "vendor_id": "",
                "vendor_number": "",
                "vendor_name": "Mystery Payee",
                "vendor_scope_of_work": "",
                "flow_count": 1,
                "split_amount": 7.0,
            },
        }
    ]
    cross_scope = client.get(
        "/read-models/analysis/supplier",
        params={
            "project_ids": "project-2",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert cross_scope.status_code == 400
    assert cross_scope.json()["code"] == "invalid_cursor"
    supplier_sql = next(
        sql for sql, _params in runner.calls if "business_supplier_rollup_rows" in sql
    )
    assert "project_id=any" in supplier_sql.replace(" ", "")
    assert " offset " not in f" {supplier_sql} "
    assert " limit %s" in supplier_sql
    assert all("other-org" not in str(call_params) for _sql, call_params in runner.calls)


def test_cost_code_analysis_projection_is_bounded_revisioned_and_keyset_paginated() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    first = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 2, "org_id": "other-org"},
        headers=_headers("user-1"),
    )
    replay = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 2},
        headers=_headers("user-1"),
    )

    assert first.status_code == 200
    payload = first.json()["payload"]
    assert payload["schema_version"] == "analysis_projection.v1"
    assert payload["view_key"] == "cost_code"
    assert payload["project_ids"] == ["project-1"]
    assert payload["component_revisions"]["flow"] == 7
    assert payload["component_revisions"]["project_count"] == 1
    assert payload["projection_revision"] == replay.json()["payload"]["projection_revision"]
    assert payload["canonical_hash"] == replay.json()["payload"]["canonical_hash"]
    assert payload["has_more"] is True
    assert payload["next_cursor"]
    assert [row["row_key"] for row in payload["rows"]] == [
        "scope:01-00-0010",
        "scope:01-00-0020",
    ]
    assert payload["rows"][0]["values"] == {
        "scope_cost_code": "01-00-0010",
        "flow_count": 2,
        "split_amount": 30.0,
        "flow_cost_codes": "01-00-0010",
    }

    second = client.get(
        "/read-models/analysis/cost_code",
        params={
            "project_ids": "project-1",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert second.status_code == 200
    assert [row["row_key"] for row in second.json()["payload"]["rows"]] == ["scope:__unmatched__"]
    data_sql = [sql for sql, _params in runner.calls if "business_flow_projection_rows" in sql]
    assert data_sql
    assert all(" offset " not in f" {sql} " for sql in data_sql)
    assert all(" limit %s" in sql for sql in data_sql)
    assert all("org_id=%s" in sql.replace(" ", "") for sql in data_sql)
    assert all("other-org" not in str(params) for _sql, params in runner.calls)
    metadata_params = next(
        params for sql, params in runner.calls if "business_flow_projection_outputs" in sql
    )
    assert ["project-1"] in metadata_params
    assert ["project-2"] not in metadata_params


def test_fee_category_analysis_projection_matches_local_no_contract_oracle() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/fee_category",
        params={"project_ids": "project-1", "limit": 10},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["view_key"] == "fee_category"
    expected = [
        classify_fee_category("01-00-0020", "Framing Material"),
        classify_fee_category("01-00-0010", "Framing Labor"),
        classify_fee_category("99-99-9999", "Unknown"),
    ]
    assert [row["values"]["fee_category"] for row in payload["rows"]] == expected
    assert [row["values"]["split_amount"] for row in payload["rows"]] == [20.0, 30.0, 5.0]
    assert FEE_SUBCONTRACTOR not in expected
    fee_sql = next(
        sql
        for sql, _params in runner.calls
        if "business_flow_projection_rows" in sql and "fee_category_key" in sql
    )
    assert all(token in fee_sql for token in ("0010", "labor", "0020", "material"))
    assert "contract" not in fee_sql
    assert " offset " not in f" {fee_sql} "


def test_metrics_analysis_projection_matches_local_cost_summary_mapping() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/metrics",
        params={"project_ids": "project-1", "limit": 10},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["view_key"] == "metrics"
    assert payload["component_revisions"]["project_rollup"] == 9
    oracle_summary = SimpleNamespace(
        confirmed_rows=(
            SimpleNamespace(
                row_key="project-1",
                values={
                    "summary_project_id": "project-1",
                    "summary_project_name": "Project One",
                    "summary_area": 120,
                    "summary_budget_amount": 1000,
                    "summary_dynamic_cost": 400,
                    "summary_budget_unit_metric": 1000 / 120,
                    "summary_dynamic_unit_metric": 400 / 120,
                },
            ),
        )
    )
    expected = dict(build_cost_metrics_analysis_view(oracle_summary).rows[0].values)
    assert payload["rows"] == [
        {
            "row_key": "metrics:project-1",
            "section": "confirmed",
            "group_key": "project-1",
            "values": expected,
        }
    ]
    metric_sql = next(sql for sql, _params in runner.calls if "business_project_rollup_rows" in sql)
    assert "cloud_project_master" in metric_sql
    assert " offset " not in f" {metric_sql} "
    assert " limit %s" in metric_sql


def test_analysis_projection_etag_and_cursor_fail_closed_across_scope_and_revision() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)
    params = {"project_ids": "project-1", "limit": 2}

    first = client.get(
        "/read-models/analysis/cost_code",
        params=params,
        headers=_headers("user-1"),
    )

    assert first.status_code == 200
    payload = first.json()["payload"]
    expected_etag = f'"{payload["canonical_hash"]}"'
    assert first.headers["etag"] == expected_etag
    assert first.headers["x-projection-revision"] == payload["projection_revision"]

    conditional_headers = _headers("user-1") | {"If-None-Match": expected_etag}
    not_modified = client.get(
        "/read-models/analysis/cost_code",
        params=params,
        headers=conditional_headers,
    )
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert not_modified.headers["etag"] == expected_etag

    cross_scope = client.get(
        "/read-models/analysis/cost_code",
        params={
            "project_ids": "project-2",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert cross_scope.status_code == 400
    assert cross_scope.json()["code"] == "invalid_cursor"

    runner.flow_metadata["output_revision"] = 8
    stale_revision = client.get(
        "/read-models/analysis/cost_code",
        params={**params, "cursor": payload["next_cursor"]},
        headers=_headers("user-1"),
    )
    assert stale_revision.status_code == 400
    assert stale_revision.json()["code"] == "invalid_cursor"


def test_analysis_projection_empty_authorization_never_queries_domain_rows() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/metrics",
        headers=_headers("no-projects"),
    )

    assert response.status_code == 200
    assert response.json()["payload"]["rows"] == []
    assert not any("business_project_rollup_rows" in sql for sql, _params in runner.calls)


def test_payment_projection_is_flat_zero_filled_and_revision_scoped() -> None:
    def payment_runner(query: str, _params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 7,
                    "generated_at": "2026-07-11T10:00:00+00:00",
                    "project_rollup_revision": 3,
                }
            ]
        if "from business_flow_projection_leaf_rows" in normalized:
            return [
                {
                    "project_id": "project-1",
                    "cost_code": "01",
                    "split_amount": 10,
                    "record_key": "r1",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "request_no": "20260105",
                    "dynamic_override": "",
                    "project_name": "Project One",
                    "cost_code_description": "Labor",
                    "cost_code_description_zh": "人工",
                    "budget_amount": "100",
                    "dynamic_cost": "20",
                    "incurred_cost": "10",
                }
            ]
        if "from cloud_off_process_cost" in normalized:
            return []
        raise AssertionError(normalized)

    payload = read_analysis_projection(
        payment_runner,
        org_id="local",
        view_key="payment",
        project_ids=("project-1",),
        limit=10,
        cursor="",
        granularity="month",
        record_keys=("r1",),
    )
    assert payload["rows"] == [
        {
            "row_key": "payment:project-1\x1f01\x1f2026-01-01",
            "section": "confirmed",
            "group_key": "project-1",
            "values": {
                "project_id": "project-1",
                "project_name": "Project One",
                "cost_code": "01",
                "cost_code_description": "Labor",
                "cost_code_description_zh": "人工",
                "budget_amount": 100.0,
                "dynamic_cost": 20.0,
                "incurred_cost": 10.0,
                "period_start": "2026-01-01",
                "period_label": "26M1",
                "payment_amount": 10.0,
            },
        }
    ]
    assert payload["component_revisions"] == {"flow": 7, "project_rollup": 3}

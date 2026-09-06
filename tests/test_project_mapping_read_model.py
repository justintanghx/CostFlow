from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from business_api import create_app
from business_api.config import Settings
from business_api.models import ProjectMappingsBatchRequest, TokenResponse, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.read_models import ReadModelUnavailable


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        raise AssertionError("sign-in is outside this contract")

    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(
            user_id=token,
            role="editor",
            project_ids=["project-allowed"] if token == "allowed" else ["project-other"],
        )


class _Runner:
    def __call__(self, query: str, params: tuple[object, ...]):
        normalized = " ".join(query.lower().split())
        if normalized == "select project_id from cloud_project_master where org_id=%s and coalesce(is_deleted,0)=0 order by project_id":
            assert params == ("local",)
            return [{"project_id": "project-allowed"}]
        if "p.raw_json as project_raw_json" in normalized:
            return [
                {
                    "project_uid": "project-allowed",
                    "project_number": "P-1",
                    "project_name": "Project One",
                    "project_raw_json": {},
                    "revision": 1,
                }
            ]
        if (
            "from cloud_cost_code_dict" in normalized
            and "from cloud_worker_master" not in normalized
            and "from cloud_contract_ledger_lines" not in normalized
        ):
            if "max(revision)" in normalized:
                return [{"revision": 7, "generated_at": "2026-07-11T12:00:00+00:00"}]
            return [
                {
                    "row_key": "01-00-0010",
                    "code": "01-00-0010",
                    "description": "Concrete",
                    "desc_zh": "混凝土",
                    "scope_en": "Foundation",
                    "scope_zh": "基础",
                    "level": 3,
                    "sort_index": 1,
                    "source": "manual",
                    "revision": 7,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if "from cloud_worker_master" in normalized:
            if "max(worker.revision)" in normalized:
                return [
                    {
                        "worker_revision": 5,
                        "worker_generated_at": "2026-07-11T12:00:00+00:00",
                        "flow_revision": 9,
                        "flow_generated_at": "2026-07-11T12:01:00+00:00",
                        "vendor_resolution_revision": 5,
                        "vendor_resolution_batch_row_count": 3,
                        "vendor_master_revision": 0,
                    }
                ]
            if "max(revision)" in normalized:
                return [{"revision": 5, "generated_at": "2026-07-11T12:00:00+00:00"}]
            return [
                {
                    "row_key": "worker-1",
                    "id": "worker-1",
                    "worker_name": "Jane",
                    "labor_trade": "Concrete",
                    "day_rate": 400,
                    "hour_rate": 50,
                    "scope_cost_code": "01-00-0010",
                    "scope_cost_code_description": "Concrete",
                    "revision": 5,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if "as active_identity_count" in normalized:
            return [
                {
                    "active_identity_count": 3,
                    "current_resolution_count": 3,
                    "missing_resolution_count": 0,
                    "duplicate_resolution_count": 0,
                    "stale_batch_count": 0,
                    "stale_revision_count": 0,
                    "missing_match_key_count": 0,
                }
            ]
        if "from business_flow_projection_leaf_rows leaf" in normalized:
            return []
        if "with requested(source_project_token, ordinal)" in normalized:
            assert params == (["Project Two", "Unmapped"], "local")
            return [
                {
                    "source_project_token": "Project Two",
                    "project_id": "project-allowed",
                    "mapping_state": "manual_override",
                    "mapping_method": "manual",
                    "confidence": 1,
                    "flow_count": 1,
                    "split_amount_total": 20,
                    "revision": 4,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                },
                {
                    "source_project_token": "Unmapped",
                    "project_id": "",
                    "mapping_state": "unmatched",
                    "mapping_method": "system",
                    "confidence": 0,
                    "flow_count": 0,
                    "split_amount_total": 0,
                    "revision": 0,
                    "updated_at": "",
                },
            ]
        if "from cloud_project_mapping" in normalized:
            return [
                {
                    "source_project_token": "Project Two",
                    "project_id": "project-allowed",
                    "mapping_state": "manual_override",
                    "mapping_method": "manual",
                    "confidence": 1,
                    "flow_count": 1,
                    "split_amount_total": 20,
                    "revision": 4,
                    "is_deleted": 0,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if "from source_transactions" in normalized:
            return [
                {
                    "source_key": "speed",
                    "record_key": "record-1",
                    "desc_project": "",
                    "desc_project_addr": "",
                    "sw_project_addr": "Project Two",
                    "raw_json": {},
                }
            ]
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 9,
                    "created_at": "2026-07-11T12:01:00+00:00",
                    "source_key": "speed",
                    "source_batch_id": "batch-1",
                }
            ]
        if "from cloud_project_budget_versions" in normalized:
            if "max(revision)" in normalized:
                return [{"revision": 8, "generated_at": "2026-07-11T12:00:00+00:00"}]
            return [
                {
                    "version_id": "budget-v1",
                    "imported_at": "2026-07-11T11:00:00+00:00",
                    "imported_by": "user-1",
                    "budget_amount": 1000,
                    "source_file_name": "budget.xlsx",
                    "source_sheet_name": "Project One",
                    "header_row_number": 1,
                    "summary_row_index": 10,
                    "summary_row_manual": 0,
                    "original_columns_json": {},
                    "snapshot_json": {"rows": []},
                    "column_label_map_json": {},
                    "recognized_json": {},
                    "is_current": 1,
                    "revision": 8,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if "from cloud_project_budget_tabs" in normalized:
            if "max(revision)" in normalized:
                return [{"revision": getattr(self, "tab_revision", 8)}]
            return [
                {
                    "tab_alias": "Project One",
                    "tab_order": 0,
                    "revision": 8,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if (
            "select id, contract_id, project_id" in normalized
            and "from cloud_contract_ledger_lines" in normalized
        ):
            if "max(revision)" in normalized:
                return [{"revision": 3}]
            assert params == ("local", ["contract-1"])
            return [
                {
                    "id": "line-1",
                    "contract_id": "contract-1",
                    "project_id": "project-allowed",
                    "scope_cost_code": "01-00-0010",
                    "scope_cost_code_description": "Concrete",
                    "split_amount": 100,
                    "revision": 3,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if (
            "from cloud_custom_cell_values" in normalized
            and "view_key='contract_ledger'" in normalized
            and "column_key='recognized_vendor_id'" in normalized
            and "max(revision)" in normalized
        ):
            return [{"revision": 0}]
        if "from cloud_contract_ledger" in normalized:
            if "max(revision)" in normalized:
                return [{"revision": 3, "generated_at": "2026-07-11T12:00:00+00:00"}]
            return [
                {
                    "row_key": "contract-1",
                    "id": "contract-1",
                    "project_id": "project-allowed",
                    "contract_no": "C-1",
                    "contract_name": "Concrete",
                    "vendor_id": "vendor-1",
                    "vendor_name": "Vendor",
                    "contract_amount": 100,
                    "payment_terms": "",
                    "signed_date": "",
                    "remark": "",
                    "contract_plan_no": "",
                    "contract_plan_name": "",
                    "contract_type": "",
                    "contract_status": "",
                    "contract_kind": "",
                    "contracting_method": "",
                    "attachment_url": "",
                    "preview_url": "",
                    "download_url": "",
                    "revision": 3,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if "from cloud_cost_snapshots" in normalized:
            if "max(revision)" in normalized:
                return [{"revision": 6, "generated_at": "2026-07-11T12:00:00+00:00"}]
            return [
                {
                    "row_key": "snapshot-1",
                    "id": "snapshot-1",
                    "project_id": "project-allowed",
                    "label": "July",
                    "snapshot_json": {"codes": []},
                    "budget_version_id": "budget-v1",
                    "author": "user-1",
                    "total_budget": 1000,
                    "total_dynamic": 250,
                    "created_at": "2026-07-11T12:00:00+00:00",
                    "updated_at": "2026-07-11T12:00:00+00:00",
                    "revision": 6,
                }
            ]
        raise AssertionError(normalized)


def _client() -> TestClient:
    app = create_app(
        Settings(
            api_version="0.1.0", min_client_version="2.2.0", supabase_url="x", supabase_anon_key="x"
        ),
        auth_backend=_Auth(),
        read_model_provider=PostgresReadModelProvider(
            "postgresql://offline", query_runner=_Runner()
        ),
    )
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-CostFlow-Client-Version": "2.2.0"}


def test_project_mapping_read_model_is_scoped_revisioned_and_cacheable() -> None:
    client = _client()
    first = client.get("/read-models/project-mappings/Project%20Two", headers=_headers("allowed"))
    assert first.status_code == 200
    payload = first.json()["payload"]
    assert payload["mapping"]["revision"] == 4
    assert payload["affected_sources"] == [{"source_key": "speed", "record_key": "record-1"}]
    assert payload["projection_refresh"]["output_revision"] == 9
    assert (
        client.get(
            "/read-models/project-mappings/Project%20Two",
            headers=_headers("allowed") | {"If-None-Match": first.headers["etag"]},
        ).status_code
        == 304
    )
    cross_project = client.get(
        "/read-models/project-mappings/Project%20Two",
        headers=_headers("denied"),
    )
    assert cross_project.status_code == 200


def test_project_mapping_batch_is_complete_revisioned_and_hash_bound() -> None:
    client = _client()

    response = client.post(
        "/read-models/project-mappings/batch",
        headers=_headers("allowed"),
        json={"source_project_tokens": ["Project Two", "Unmapped"]},
    )

    assert response.status_code == 200
    envelope = response.json()
    assert envelope["read_model"] == "project_mappings"
    assert envelope["scope"] == {"source_project_tokens": ["Project Two", "Unmapped"]}
    payload = envelope["payload"]
    assert payload["schema_version"] == "project_mappings.v1"
    assert [row["source_project_token"] for row in payload["mappings"]] == [
        "Project Two",
        "Unmapped",
    ]
    assert payload["mappings"][1]["mapping_state"] == "unmatched"
    assert envelope["snapshot_version"] == payload["projection_revision"]
    assert response.headers["etag"] == f'"{payload["canonical_hash"]}"'
    assert len(payload["canonical_hash"]) == 64


def test_project_mapping_batch_rejects_duplicate_request_identity() -> None:
    response = _client().post(
        "/read-models/project-mappings/batch",
        headers=_headers("allowed"),
        json={"source_project_tokens": ["Project Two", "Project Two"]},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_project_mapping_tokens"


def test_project_mapping_batch_contract_covers_complete_snapshot_capacity() -> None:
    tokens = [f"Project Token {index}" for index in range(30_685)]

    request = ProjectMappingsBatchRequest(source_project_tokens=tokens)

    assert len(request.source_project_tokens) == 30_685


def test_unmatched_project_mapping_read_returns_authoritative_revision_zero() -> None:
    class _MissingMappingRunner(_Runner):
        def __call__(self, query: str, params: tuple[object, ...]):
            normalized = " ".join(query.lower().split())
            if "from cloud_project_mapping" in normalized:
                return []
            return super().__call__(query, params)

    app = create_app(
        Settings(
            api_version="0.1.0",
            min_client_version="2.2.0",
            supabase_url="x",
            supabase_anon_key="x",
        ),
        auth_backend=_Auth(),
        read_model_provider=PostgresReadModelProvider(
            "postgresql://offline",
            query_runner=_MissingMappingRunner(),
        ),
    )

    response = TestClient(app).get(
        "/read-models/project-mappings/New%20Token",
        headers=_headers("allowed"),
    )

    assert response.status_code == 200
    assert response.json()["payload"]["mapping"] == {
        "source_project_token": "New Token",
        "project_id": "",
        "mapping_state": "unmatched",
        "mapping_method": "system",
        "confidence": 0,
        "flow_count": 0,
        "split_amount_total": 0,
        "revision": 0,
        "is_deleted": 0,
        "updated_at": "1970-01-01T00:00:00+00:00",
    }


def test_postgres_project_mapping_batch_rejects_incomplete_provider_identity() -> None:
    provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=lambda _query, _params: [
            {
                "source_project_token": "Project Two",
                "mapping_state": "unmatched",
                "revision": 0,
            }
        ],
    )

    with pytest.raises(ReadModelUnavailable, match="missing, duplicated, or reordered"):
        provider.project_mappings(source_project_tokens=("Project Two", "Unmapped"))


def test_a8_global_read_models_are_revisioned_keyset_ready_and_cacheable() -> None:
    client = _client()

    codes = client.get("/read-models/cost-code-dict", headers=_headers("allowed"))
    assert codes.status_code == 200
    code_payload = codes.json()["payload"]
    assert code_payload["schema_version"] == "a8_read_model.v1"
    assert code_payload["projection_revision"] == 7
    assert codes.json()["snapshot_version"] == "7"
    assert code_payload["rows"][0]["code"] == "01-00-0010"
    assert codes.headers["etag"] == f'"{code_payload["canonical_hash"]}"'
    assert (
        client.get(
            "/read-models/cost-code-dict",
            headers=_headers("allowed") | {"If-None-Match": codes.headers["etag"]},
        ).status_code
        == 304
    )

    workers = client.get("/read-models/worker-roster", headers=_headers("denied"))
    assert workers.status_code == 200
    worker_payload = workers.json()["payload"]
    assert worker_payload["projection_revision"]
    assert worker_payload["component_revisions"] == {
        "worker": 5,
        "flow": 9,
        "vendor_resolution": 5,
        "vendor_master": 0,
    }
    assert workers.json()["snapshot_version"] == worker_payload["projection_revision"]
    assert worker_payload["rows"][0]["worker_name"] == "Jane"
    assert workers.headers["x-projection-revision"] == worker_payload["projection_revision"]


def test_a8_project_read_models_are_scoped_cacheable_and_desktop_consumable() -> None:
    client = _client()

    budget = client.get("/read-models/project-budgets/project-allowed", headers=_headers("allowed"))
    assert budget.status_code == 200
    budget_payload = budget.json()["payload"]
    assert budget_payload["versions"][0]["snapshot_json"] == {"rows": []}
    assert budget_payload["tabs"][0]["tab_alias"] == "Project One"
    assert budget.headers["etag"] == f'"{budget_payload["canonical_hash"]}"'
    assert (
        client.get(
            "/read-models/project-budgets/project-allowed",
            headers=_headers("allowed") | {"If-None-Match": budget.headers["etag"]},
        ).status_code
        == 304
    )
    assert (
        client.get(
            "/read-models/project-budgets/project-other",
            headers=_headers("allowed"),
        ).status_code
        == 200
    )

    ledger = client.get("/read-models/contract-ledger", headers=_headers("allowed"))
    assert ledger.status_code == 200
    ledger_payload = ledger.json()["payload"]
    assert ledger_payload["contracts"][0]["id"] == "contract-1"
    assert ledger_payload["lines"] == [
        {
            "id": "line-1",
            "line_id": "line-1",
            "contract_id": "contract-1",
            "contract_amount": 100,
            "project_id": "project-allowed",
            "scope_cost_code": "01-00-0010",
            "scope_cost_code_description": "Concrete",
            "split_amount": 100,
            "revision": 3,
            "updated_at": "2026-07-11T12:00:00+00:00",
        }
    ]

    report = client.get("/read-models/cost-report", headers=_headers("allowed"))
    assert report.status_code == 200
    report_payload = report.json()["payload"]
    assert report_payload["snapshots"][0]["snapshot_json"] == {"codes": []}
    assert (
        client.get(
            "/read-models/cost-report?project_ids=project-other",
            headers=_headers("allowed"),
        ).status_code
        == 200
    )


def test_a8_child_revision_changes_budget_etag() -> None:
    runner = _Runner()
    app = create_app(
        Settings(
            api_version="0.1.0", min_client_version="2.2.0", supabase_url="x", supabase_anon_key="x"
        ),
        auth_backend=_Auth(),
        read_model_provider=PostgresReadModelProvider("postgresql://offline", query_runner=runner),
    )
    client = TestClient(app)
    first = client.get("/read-models/project-budgets/project-allowed", headers=_headers("allowed"))
    runner.tab_revision = 9
    second = client.get("/read-models/project-budgets/project-allowed", headers=_headers("allowed"))
    assert first.headers["etag"] != second.headers["etag"]
    assert first.headers["x-projection-revision"] != second.headers["x-projection-revision"]

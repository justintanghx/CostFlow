from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.read_models import ReadModelUnavailable
from business_api.runtime_snapshots import normalize_runtime_snapshot
from business_api.source_data_read import (
    PostgresSourceDataProvider,
    create_source_data_router,
)
from costflow.services.business_api_client import ConditionalReadResult
from costflow.services.cloud_runtime import canonical_content_hash
from costflow.services.source_data_read import (
    SourceDataReadService,
    validate_flow_record_snapshot,
)


def _source_row() -> dict[str, Any]:
    return {
        "source_key": "speed_lark",
        "record_key": "record-1",
        "flow_type": "Payment",
        "request_no": "REQ-1",
        "status": "Approved",
        "desc_project": "Original Project",
        "desc_cost_code": "01-00-0010",
        "sw_cost_code": "01-00-0010",
        "payer": "Payer",
        "payee": "Original Vendor",
        "amount": "100.00",
        "source_artifact_path": "cloud://speed.xlsx",
        "source_sheet": "Requests",
        "source_row": 8,
        "source_record_id": "external-1",
        "source_batch_id": "batch-1",
        "imported_at": 1234.0,
        "updated_at": 1240.0,
        "revision": 3,
        "content_hash": "d" * 64,
        "fingerprint_revision": 73,
        "raw_json": {"Request No": "REQ-1", "Amount": "100.00"},
        "recognition_rows": [
            {
                "project_id": "project-a",
                "project_name": "Project A",
                "cost_code": "01-00-0010",
                "cost_code_state": "confirmed",
            },
            {
                "project_id": "project-b",
                "project_name": "Project B",
                "cost_code": "02-00-0010",
                "cost_code_state": "confirmed",
            },
        ],
    }


def _leaf(
    row_id: str,
    project_id: str,
    cost_code: str,
    amount: str,
    revision: int,
) -> dict[str, Any]:
    return {
        "source_key": "speed_lark",
        "record_key": "record-1",
        "record_id": 7,
        "row_id": row_id,
        "parent_row_id": "record-1-L2",
        "level": 3,
        "sort_order": revision,
        "is_leaf": True,
        "record_project_ids": ["project-a", "project-b"],
        "project_name": "Original Project",
        "cost_code": "01-00-0010",
        "recognized_project_id": project_id,
        "recognized_project_state": "confirmed",
        "recognized_project_name": f"Project {project_id[-1].upper()}",
        "recognized_cost_code": cost_code,
        "recognized_cost_code_state": "confirmed",
        "recognized_cost_code_desc": "English description",
        "recognized_cost_code_description": "English description",
        "split_amount": amount,
        "row_revision": revision,
        "output_revision": 73,
        "flow_amount": "100.00",
        "raw_payee": "Original Vendor",
        "vendor_name": "Recognized Vendor",
        "flow_type": "Payment",
        "request_no": "REQ-1",
        "flow_status": "Approved",
        "include_in_dynamic": "yes",
        "contract_ids_json": [],
    }


def _candidate_sources() -> dict[str, Any]:
    return {
        "project_info": {
            "state": "ready",
            "options": [{"label": "Project A", "value": "Project A"}],
            "revision": "projects:1",
            "message": "",
        },
        "vendor_master": {
            "state": "ready",
            "options": [{"label": "Recognized Vendor", "value": "Recognized Vendor"}],
            "revision": "vendors:1",
            "message": "",
        },
        "cost_code_dict": {
            "state": "ready",
            "options": [
                {
                    "label": "01-00-0010 English description",
                    "value": "01-00-0010",
                }
            ],
            "revision": "codes:1",
            "message": "",
        },
        "contract_ledger": {
            "state": "ready_empty",
            "options": [],
            "entries": [],
            "revision": "contracts:1",
            "message_key": "",
        },
    }


class _FlowRecordRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def __call__(
        self,
        query: str,
        params: tuple[Any, ...],
    ) -> Sequence[Mapping[str, Any]]:
        self.calls.append((query, params))
        if "from business_flow_projection_outputs" in query:
            return [
                {
                    "output_revision": 73,
                    "source_key": "speed_lark",
                    "source_batch_id": "batch-1",
                    "detail_rows": 2,
                    "rollup_rows": 2,
                    "created_at": "2026-09-03T00:00:00+00:00",
                }
            ]
        if "max(delivery_sequence)" in query:
            return [{"event_sequence": 91}]
        if "fingerprint.row_fingerprint" in query:
            return [_source_row()]
        if "business_flow_projection_leaf_rows leaf" in query:
            return [
                _leaf("leaf-a", "project-a", "01-00-0010", "40.00", 9),
                _leaf("leaf-b", "project-b", "02-00-0010", "60.00", 10),
            ]
        raise AssertionError(f"unexpected query: {query}")


class _MixedRecordIdentityRunner(_FlowRecordRunner):
    def __call__(
        self,
        query: str,
        params: tuple[Any, ...],
    ) -> Sequence[Mapping[str, Any]]:
        rows = super().__call__(query, params)
        if (
            "business_flow_projection_leaf_rows leaf" not in query
            or "fingerprint.row_fingerprint" in query
        ):
            return rows
        return [dict(rows[0]), {**dict(rows[1]), "record_id": 8}]


def test_exact_flow_record_returns_every_sibling_leaf_with_typed_mutations() -> None:
    runner = _FlowRecordRunner()
    provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=runner,
    )

    native = provider.flow_record(source_key="speed_lark", record_key="record-1")
    snapshot = normalize_runtime_snapshot("flow", native)

    assert native["source"]["canonical_fields"]["amount"] == "100.00"
    assert native["projection_revision"] == 73
    assert native["event_sequence"] == 91
    assert native["source_complete"] is True
    assert [row["row_id"] for row in native["details"]] == ["leaf-a", "leaf-b"]
    assert [row["recognized_project_id"] for row in native["details"]] == [
        "project-a",
        "project-b",
    ]
    assert snapshot["total_count"] == 2
    assert [row["entity_id"] for row in snapshot["rows"]] == ["leaf-a", "leaf-b"]
    assert [
        row["field_mutations"]["split_amount"]["expected_revision"]
        for row in snapshot["rows"]
    ] == [9, 10]
    detail_query, detail_params = next(
        (query, params)
        for query, params in runner.calls
        if "business_flow_projection_leaf_rows leaf" in query
        and "fingerprint.row_fingerprint" not in query
    )
    assert "leaf.source_key=%s" in detail_query
    assert "leaf.record_key=%s" in detail_query
    assert detail_params[-2:] == ("speed_lark", "record-1")


def test_exact_flow_record_fails_closed_when_siblings_disagree_on_record_identity() -> None:
    provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=_MixedRecordIdentityRunner(),
    )

    with pytest.raises(ReadModelUnavailable, match="record identity"):
        provider.flow_record(source_key="speed_lark", record_key="record-1")


def test_authenticated_flow_record_endpoint_publishes_verified_leaf_snapshot() -> None:
    runner = _FlowRecordRunner()
    read_provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=runner,
    )
    provider = PostgresSourceDataProvider(
        query_runner=runner,
        flow_record_reader=read_provider.flow_record,
    )
    user = UserContext(
        user_id="editor-1",
        role="editor",
        org_id="local",
        project_ids=["project-a"],
    )

    async def require_user() -> UserContext:
        return user

    async def candidate_sources_reader() -> dict[str, Any]:
        return _candidate_sources()

    app = FastAPI()
    app.include_router(
        create_source_data_router(
            provider,
            require_user=require_user,
            candidate_sources_reader=candidate_sources_reader,
        )
    )

    response = TestClient(app).get(
        "/read-models/source-data/flow-records/speed_lark/record-1"
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    content_hash = payload.pop("content_hash")
    assert content_hash == canonical_content_hash(payload)
    assert payload["schema_version"] == "source_data.flow_record.v1"
    assert payload["source"]["record_key"] == "record-1"
    assert payload["event_sequence"] == 91
    assert payload["snapshot"]["complete"] is True
    candidates = payload["snapshot"]["candidate_sources"]
    base_candidates = _candidate_sources()
    assert {key: candidates[key] for key in base_candidates} == base_candidates
    contract_scopes = {
        row["field_mutations"]["attributed_contract"]["options_source"]
        for row in payload["snapshot"]["rows"]
    }
    assert len(contract_scopes) == 2
    assert set(candidates) == set(base_candidates) | contract_scopes
    for key in contract_scopes:
        assert key.startswith("contract_ledger:")
        assert candidates[key] == {
            "state": "ready_empty",
            "revision": "contracts:1",
            "message_key": "",
            "options": [],
        }
    assert [row["entity_id"] for row in payload["snapshot"]["rows"]] == [
        "leaf-a",
        "leaf-b",
    ]
    assert all(not row["values"]["is_group"] for row in payload["snapshot"]["rows"])
    assert payload["source"] not in payload["snapshot"]["rows"]


class _DesktopFlowRecordClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.paths: list[str] = []

    def read_model_conditional(self, path: str, *, params=None, etag: str = ""):
        del params, etag
        self.paths.append(path)
        return ConditionalReadResult(
            not_modified=False,
            envelope={"payload": dict(self.payload)},
            etag="record-etag",
            status=200,
        )


def test_desktop_flow_record_read_verifies_identity_and_content_hash() -> None:
    native = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=_FlowRecordRunner(),
    ).flow_record(source_key="speed_lark", record_key="record-1")
    payload = {
        "schema_version": "source_data.flow_record.v1",
        "source_key": "speed_lark",
        "record_key": "record/1",
        "record_id": 7,
        "projection_revision": "73",
        "event_sequence": 91,
        "source": {**native["source"], "record_key": "record/1"},
        "snapshot": normalize_runtime_snapshot(
            "flow",
            {
                **{key: value for key, value in native.items() if key != "source"},
                "record_key": "record/1",
                "details": [
                    {**row, "record_key": "record/1"}
                    for row in native["details"]
                ],
            },
            candidate_sources=_candidate_sources(),
        ),
    }
    payload["content_hash"] = canonical_content_hash(payload)
    client = _DesktopFlowRecordClient(payload)

    result = SourceDataReadService(client).read_flow_record(
        source_key="speed_lark",
        record_key="record/1",
    )

    assert result["projection_revision"] == "73"
    assert client.paths == [
        "/read-models/source-data/flow-records/speed_lark/record%2F1"
    ]

    tampered = dict(payload)
    tampered["record_key"] = "record/2"
    tampered["content_hash"] = canonical_content_hash(
        {key: value for key, value in tampered.items() if key != "content_hash"}
    )
    with pytest.raises(RuntimeError, match="identity"):
        SourceDataReadService(_DesktopFlowRecordClient(tampered)).read_flow_record(
            source_key="speed_lark",
            record_key="record/1",
        )


def test_desktop_flow_record_snapshot_uses_standard_cloud_validation() -> None:
    native = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=_FlowRecordRunner(),
    ).flow_record(source_key="speed_lark", record_key="record-1")
    snapshot_payload = normalize_runtime_snapshot(
        "flow",
        {key: value for key, value in native.items() if key != "source"},
        candidate_sources=_candidate_sources(),
    )
    payload = {
        "schema_version": "source_data.flow_record.v1",
        "source_key": "speed_lark",
        "record_key": "record-1",
        "record_id": 7,
        "projection_revision": "73",
        "event_sequence": 91,
        "source": native["source"],
        "snapshot": snapshot_payload,
    }
    payload["content_hash"] = canonical_content_hash(payload)

    validated = validate_flow_record_snapshot(
        payload,
        account_id="account-1",
        org_id="local",
    )

    assert validated.scope.project_id == "__org__"
    assert validated.revision == "73"
    assert validated.event_sequence == 91
    assert validated.page_cursor == "exact-record"
    assert [row["entity_id"] for row in validated.rows] == ["leaf-a", "leaf-b"]
    assert [
        row["field_mutations"]["split_amount"]["expected_revision"]
        for row in validated.rows
    ] == [9, 10]

    tampered = dict(payload)
    tampered["source"] = {**payload["source"], "canonical_fields": {"amount": "999"}}
    with pytest.raises(RuntimeError, match="content hash"):
        SourceDataReadService(_DesktopFlowRecordClient(tampered)).read_flow_record(
            source_key="speed_lark",
            record_key="record/1",
        )



@pytest.mark.parametrize("vendor_state", ["suggested", "user", "ignored"])
@pytest.mark.parametrize("version", ["vendor_names.v6", "vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"])
def test_exact_record_hash_retains_vendor_authority_before_runtime_fallback(vendor_state, version):
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    runner = _FlowRecordRunner()

    def with_vendor_state(query, params):
        return [{**row, "vendor_id": "", "vendor_state": vendor_state, "vendor_recognition_schema_version": version} if "row_id" in row else row
                for row in runner(query, params)]

    native = PostgresReadModelProvider("postgresql://offline", query_runner=with_vendor_state).flow_record(
        source_key="speed_lark", record_key="record-1")
    packet = normalize_runtime_snapshot("flow", native)
    expected_hash = canonical_flow_content_hash(packet["rows"])
    assert native["schema_version"] == "flow_record.v1"
    for key in ("full_content_hash", "result_content_hash", "logical_hash", "base_logical_hash"):
        assert native[key] == expected_hash
    for row in packet["rows"]:
        values = row["values"]
        assert values["recognized_vendor_name"] == ("Recognized Vendor" if vendor_state == "user" or version in ("vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16") else "Original Vendor")
        assert values["_source_recognized_vendor_name"] == values["vendor_name"] == "Recognized Vendor"


@pytest.mark.parametrize("version", ["vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"])
def test_empty_supplier_preserves_raw_payee_in_its_own_column(version):
    from costflow.services.runtime_presentation import flow_display_aliases

    values = {"vendor_recognition_schema_version": version, "vendor_state": "unmatched",
              "recognized_vendor_name": "", "raw_payee": "50% of remaining balance"}
    assert flow_display_aliases(values)["recognized_vendor_name"] == ""
    assert values["raw_payee"] == "50% of remaining balance"
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    detail = {**values, "row_id": "r", "payee": values["raw_payee"], "_source_recognized_vendor_name": ""}
    repopulated = {**detail, "_source_recognized_vendor_name": values["raw_payee"]}
    assert canonical_flow_content_hash([detail]) != canonical_flow_content_hash([repopulated])

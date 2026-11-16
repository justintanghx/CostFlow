from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from business_api import create_app
from business_api.config import Settings
from business_api.models import TokenResponse, UserContext
from business_api.postgres_read_models import (
    PostgresReadModelProvider,
    _flow_effective_in_dynamic_value_sql,
)
from business_api.project_grouping import project_group_sql
from business_api.runtime_snapshots import normalize_runtime_snapshot


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        raise AssertionError("sign-in is outside this read-model contract")

    async def user_from_bearer(self, token: str) -> UserContext:
        scopes = {
            "user-1": ["project-1", "project-2"],
            "user-2": ["project-2"],
            "no-projects": [],
        }
        return UserContext(
            user_id=token,
            role="editor",
            project_ids=scopes[token],
        )


class _ProjectionRunner:
    def __init__(self) -> None:
        self.output = {
            "output_revision": 7,
            "source_key": "speed_lark",
            "source_batch_id": "batch-7",
            "detail_rows": 4,
            "rollup_rows": 2,
            "created_at": "2026-07-11T10:00:00+00:00",
        }
        self.project_heads = {
            project: {"project_id": project, "revision": 7, "generated_at": "2026-07-11T10:00:00+00:00"}
            for project in ("project-1", "project-2")
        }
        self.details = [
            {
                "recognized_project_id": "project-1",
                "source_key": "speed_lark",
                "record_key": "r-1",
                "row_id": "r-1:0",
                "recognized_cost_code": "01-00",
                "split_amount": 10,
                "source_batch_id": "batch-7",
                "output_revision": 7,
                "raw_payee": "Vendor A",
                "vendor_id": "vendor-1",
                "vendor_name": "Vendor One",
                "desc_reason": "Foundation",
                "desc_details": "Concrete pour",
            },
            {
                "recognized_project_id": "project-1",
                "source_key": "speed_lark",
                "record_key": "r-2",
                "row_id": "r-2:0",
                "recognized_cost_code": "02-00",
                "split_amount": 20,
                "source_batch_id": "batch-7",
                "output_revision": 7,
                "flow_type": "Speed Lark",
                "flow_status": "Rejected",
                "include_in_dynamic": "no",
                "_source_include_in_dynamic": "",
            },
            {
                "recognized_project_id": "project-1",
                "source_key": "speed_lark",
                "record_key": "r-3",
                "row_id": "r-3:0",
                "recognized_cost_code": "03-00",
                "split_amount": 30,
                "source_batch_id": "batch-7",
                "output_revision": 7,
            },
            {
                "recognized_project_id": "project-2",
                "source_key": "speed_lark",
                "record_key": "r-4",
                "row_id": "r-4:0",
                "recognized_cost_code": "04-00",
                "split_amount": 40,
                "source_batch_id": "batch-7",
                "output_revision": 7,
            },
        ]
        for record_id, row in enumerate(self.details, start=1):
            row["cursor_project_id"] = row["recognized_project_id"]
            row["record_id"] = record_id
            row["sort_order"] = 0
            row.setdefault("is_leaf", True)
            # The native SQL always resolves this column, including rows with
            # no source override. Keep the query-runner fixture faithful.
            row.setdefault("include_in_dynamic", "yes")
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def __call__(self, query: str, params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        self.calls.append((normalized, params))
        if "from cloud_project_master p" in normalized:
            return [
                {"project_uid": "project-1", "project_number": "P-1", "project_name": "One"},
                {"project_uid": "project-2", "project_number": "P-2", "project_name": "Two"},
            ]
        if "from business_flow_projection_outputs" in normalized:
            return [self.output] if self.output else []
        if "from business_project_analysis_heads" in normalized:
            assert params[0] == "local"
            return [self.project_heads[project] for project in sorted(set(params[1])) if project in self.project_heads]
        project_ids = (
            set(params[1])
            if "from scoped_records scope" in normalized
            else {row["recognized_project_id"] for row in self.details}
        )
        assert project_ids
        if "from business_flow_projection_leaf_rows" in normalized and (
            "sum(split_amount)" in normalized or "sum(leaf.split_amount)" in normalized
        ):
            aggregate_rows = [
                row
                for row in self.details
                if row.get("is_leaf", True)
                and row["recognized_project_id"] in project_ids
            ]
            return [
                {
                    "recognized_project_id": project_id,
                    "split_amount": sum(
                        row["split_amount"]
                        for row in aggregate_rows
                        if row["recognized_project_id"] == project_id
                    ),
                    "row_count": sum(
                        1
                        for row in aggregate_rows
                        if row["recognized_project_id"] == project_id
                    ),
                    "output_revision": 7,
                }
                for project_id in sorted(project_ids)
            ]
        if (
            "from business_flow_projection_rows" in normalized
            or "from business_flow_projection_leaf_rows" in normalized
        ):
            if "from business_flow_projection_leaf_rows" in normalized:
                assert "left join cell_state cell on cell.org_id=leaf.org_id" in normalized
                if "from scoped_records scope" in normalized:
                    assert "leaf.source_key=scope.source_key" in normalized
                    assert "leaf.record_key=scope.record_key" in normalized
            rows = [row for row in self.details if row["recognized_project_id"] in project_ids]
            final_leaf_filter = "where leaf.org_id=%s and leaf.is_leaf=true" in normalized
            page_leaf_filter = (
                "select * from business_flow_projection_leaf_rows "
                "where org_id=%s and is_leaf=true"
            ) in normalized
            if final_leaf_filter or page_leaf_filter:
                rows = [row for row in rows if row.get("is_leaf", True)]
            rows.sort(
                key=lambda row: (
                    row["recognized_project_id"],
                    row["source_key"],
                    row["record_key"],
                    row.get("row_id", ""),
                )
            )
            if "select * from business_flow_projection_leaf_rows where org_id=%s" in normalized:
                return rows[: int(params[-2])]
            if "canonical_rows order by" in normalized:
                return rows
            if normalized.endswith("leaf.source_key asc"):
                rows.sort(key=lambda row: row["split_amount"], reverse=True)
                return rows
            if "count(*) over() as query_total_count" in normalized:
                assert "as _query_split_amount" in normalized
                assert "(flow._query_split_amount) ~" in normalized
                assert " desc" in normalized
                assert normalized.endswith("limit %s offset %s")
                rows.sort(key=lambda row: row["split_amount"], reverse=True)
                total_count = len(rows)
                offset = int(params[-1])
                rows = rows[offset : offset + int(params[-2])]
                return [dict(row, query_total_count=total_count) for row in rows]
            if len(params) == 3:
                return rows
            if "leaf.source_key) > (%s,%s,%s,%s,%s)" in normalized:
                key = tuple(params[-6:-1])
                rows = [
                    row
                    for row in rows
                    if (
                        row["recognized_project_id"],
                        row["record_id"],
                        row["sort_order"],
                        row.get("row_id", ""),
                        row["source_key"],
                    )
                    > key
                ]
            return rows[: int(params[-1])]
        if "from business_flow_projection_rollups" in normalized:
            return [
                {
                    "recognized_project_id": project_id,
                    "split_amount": sum(
                        row["split_amount"]
                        for row in self.details
                        if row["recognized_project_id"] == project_id
                    ),
                    "row_count": sum(
                        1 for row in self.details if row["recognized_project_id"] == project_id
                    ),
                    "output_revision": 7,
                }
                for project_id in sorted(project_ids)
            ]
        raise AssertionError(f"unexpected projection query: {normalized}")


def _client(runner: _ProjectionRunner) -> TestClient:
    provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=runner,
    )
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
        "X-CostFlow-Client-Version": "2.2.1",
    }


def test_flow_projection_defaults_ineligible_statuses_to_no_but_explicit_override_wins() -> None:
    sql = " ".join(_flow_effective_in_dynamic_value_sql().casefold().split())

    assert "not in ('rejected','recalled')" not in sql
    assert "in ('approved','under review','ramp')" in sql
    assert "in ('yes','true','1','y','on'" in sql
    assert "not in ('yes','true','1','y','on'" in sql
    assert "then 'yes' else 'no' end" in sql
    assert all(token in sql for token in ("'y'", "'on'", "'n'", "'off'"))


def test_flow_detail_keeps_source_project_and_cost_code_on_every_split_leaf() -> None:
    from business_api.postgres_read_models import _flow_detail

    detail = _flow_detail(
        {
            "row_id": "split-leaf-1",
            "is_leaf": True,
            "project_name": "Split Project Token",
            "cost_code": "01-00-0010",
            "split_project_name": "Split Project Token",
            "split_cost_code": "01-00-0010",
            "sw_project_addr": "Original Project A | Original Project B",
            "sw_cost_code": "02-00-0020",
            "flow_cost_code_description": "Original Source Code",
            "recognized_project_name": "Canonical Project",
            "recognized_cost_code": "01-00-0010",
            "recognized_cost_code_description": "Recognized Split Code",
        }
    )

    assert detail["project_name"] == "Original Project A | Original Project B"
    assert detail["cost_code"] == "02-00-0020"
    assert detail["sw_cost_code"] == "02-00-0020 Original Source Code"
    assert detail["recognized_project_name"] == "Canonical Project"
    assert detail["recognized_cost_code"] == "01-00-0010 Recognized Split Code"
    assert detail["split_project_name"] == "Split Project Token"
    assert detail["split_cost_code"] == "01-00-0010"


def test_flow_projection_empty_filter_reads_all_non_hidden_projects() -> None:
    runner = _ProjectionRunner()
    client = _client(runner)

    first = client.get("/read-models/flow-projection", headers=_headers("user-1"))
    second = client.get("/read-models/flow-projection", headers=_headers("user-2"))
    cross_project = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-1"},
        headers=_headers("user-2"),
    )

    assert first.status_code == 200
    assert {row["recognized_project_id"] for row in first.json()["payload"]["details"]} == {
        "project-1",
        "project-2",
    }
    assert second.status_code == 200
    assert {row["recognized_project_id"] for row in second.json()["payload"]["details"]} == {
        "project-1",
        "project-2",
    }
    assert cross_project.status_code == 200
    assert {row["recognized_project_id"] for row in cross_project.json()["payload"]["details"]} == {
        "project-1"
    }
    first_rows = {
        row["record_key"]: row["include_in_dynamic"]
        for row in first.json()["payload"]["details"]
    }
    assert first_rows["r-2"] == "no"
    organization_detail_sql = [
        sql
        for sql, _params in runner.calls
        if "where leaf.org_id=%s and leaf.is_leaf=true" in sql
        and " as recognized_project_id" in sql
        and "from scoped_records scope" not in sql
        and "sum(leaf.split_amount) as split_amount,count(*) as row_count" not in sql
    ]
    assert organization_detail_sql
    assert all(
        "select leaf.recognized_project_id as recognized_project_id" in sql
        for sql in organization_detail_sql
    )
    assert all(
        "min(nullif(scoped.recognized_project_id,''))" not in sql
        for sql in organization_detail_sql
    )
    project_detail_sql = [
        sql
        for sql, _params in runner.calls
        if "from scoped_records scope" in sql
        and "where leaf.org_id=%s and leaf.is_leaf=true" in sql
        and "leaf.record_id, leaf.row_id" in sql
    ]
    assert project_detail_sql
    assert all(
        "leaf.recognized_project_id as recognized_project_id" in sql
        and "leaf.recognized_project_name as recognized_project_name" in sql
        and "join cloud_project_master scoped_project" not in sql
        for sql in project_detail_sql
    )


def test_flow_projection_exposes_only_split_leaf_rows_in_all_and_project_scopes() -> None:
    runner = _ProjectionRunner()
    runner.details.extend(
        [
            {
                "recognized_project_id": "project-1",
                "source_key": "speed_lark",
                "record_key": "split-record",
                "record_id": 91,
                "row_id": "split-record-L1",
                "parent_row_id": None,
                "sort_order": 0,
                "is_leaf": False,
                "recognized_cost_code": "01-00",
                "split_amount": 60,
                "source_batch_id": "batch-7",
                "output_revision": 7,
            },
            {
                "recognized_project_id": "project-1",
                "source_key": "speed_lark",
                "record_key": "split-record",
                "record_id": 91,
                "row_id": "split-record-L3-0",
                "parent_row_id": "split-record-L1",
                "flow_type": "Speed Lark",
                "flow_status": "Approved",
                "include_in_dynamic": "yes",
                "level": 3,
                "sort_order": 1,
                "is_leaf": True,
                "recognized_cost_code": "01-00-0010",
                "split_amount": 60,
                "source_batch_id": "batch-7",
                "output_revision": 7,
            },
        ]
    )
    client = _client(runner)

    for params in ({"limit": 20}, {"project_ids": "project-1", "limit": 20}):
        response = client.get(
            "/read-models/flow-projection",
            params=params,
            headers=_headers("user-1"),
        )
        assert response.status_code == 200
        payload = response.json()["payload"]
        details = payload["details"]
        assert any(row["row_id"] == "split-record-L3-0" for row in details)
        assert all(row["is_leaf"] is True for row in details)
        # The first runtime page must publish split leaves even though source
        # parents are intentionally absent from the leaf-only FLOW view.
        snapshot = normalize_runtime_snapshot("flow", payload)
        leaf = next(row for row in snapshot["rows"] if row["row_id"] == "split-record-L3-0")
        assert leaf["values"]["parent_row_id"] == "split-record-L1"
        assert leaf["parent_row_key"] == ""
        from costflow.services.cloud_runtime import _canonical_flow_row_bytes

        source_leaf = next(row for row in details if row["row_id"] == leaf["row_id"])
        assert _canonical_flow_row_bytes(leaf) == _canonical_flow_row_bytes(source_leaf)


def test_flow_projection_uses_keyset_cursor_and_stable_revision_hash() -> None:
    from business_api.postgres_read_models import (
        _apply_flow_query,
        _flow_detail,
        _flow_text_condition,
        _normalize_flow_query,
    )
    from costflow.services.cloud_runtime import _canonical_flow_row_bytes

    runner = _ProjectionRunner()
    stable_filter = _normalize_flow_query(
        {
            "filters": {
                "request_no": {
                    "text_mode": "starts_with",
                    "text_query": "REQ",
                    "text_mode2": "ends_with",
                    "text_query2": "01",
                    "text_join": "and",
                }
            },
            "sorts": [],
            "search": "",
        }
    )
    legacy_filter = _normalize_flow_query(
        {
            "filters": {
                "request_no": {
                    "text_mode": "开头是",
                    "text_query": "REQ",
                    "text_mode2": "结尾是",
                    "text_query2": "01",
                    "text_join": "与",
                }
            },
            "sorts": [],
            "search": "",
        }
    )
    assert stable_filter == legacy_filter
    assert stable_filter["filters"]["request_no"]["text_mode"] == "starts_with"
    assert stable_filter["filters"]["request_no"]["text_join"] == "and"
    assert _flow_text_condition("starts_with", "req", "REQ-01") is True
    runner.details[0].update(
        {
            "cost_code": "01-00-0020",
            "flow_cost_code_description": "Framing Material",
            "recognized_cost_code": "01-00-0010",
            "recognized_cost_code_description": "Framing Labor",
        }
    )
    for row in runner.details:
        row["canonical_content_row"] = _canonical_flow_row_bytes(_flow_detail(row)).decode("utf-8")
    client = _client(runner)

    first = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-1", "limit": 2},
        headers=_headers("user-1"),
    )
    replay = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-1", "limit": 2},
        headers=_headers("user-1"),
    )
    reordered_scope = client.get(
        "/read-models/flow-projection",
        params=[("project_ids", "project-2"), ("project_ids", "project-1"), ("limit", "2")],
        headers=_headers("user-1"),
    )
    canonical_scope = client.get(
        "/read-models/flow-projection",
        params=[("project_ids", "project-1"), ("project_ids", "project-2"), ("limit", "2")],
        headers=_headers("user-1"),
    )
    cursor = first.json()["payload"]["next_cursor"]
    second = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-1", "limit": 2, "cursor": cursor},
        headers=_headers("user-1"),
    )
    query = {
        "filters": {},
        "sorts": [["split_amount", "desc"]],
        "search": "",
    }
    query_cursor = "fq1." + base64.urlsafe_b64encode(
        json.dumps(query, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    queried = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-1", "limit": 2, "cursor": query_cursor},
        headers=_headers("user-1"),
    )

    first_body = first.json()
    assert first.status_code == 200
    assert [row["record_key"] for row in first_body["payload"]["details"]] == ["r-1", "r-2"]
    assert first_body["payload"]["output_revision"] == 7
    assert first_body["payload"]["schema_version"] == "flow_projection.v1"
    assert first_body["generated_at"] == "2026-07-11T10:00:00+00:00"
    assert first_body["snapshot_version"] == replay.json()["snapshot_version"]
    assert first_body["payload"]["canonical_hash"] == replay.json()["payload"]["canonical_hash"]
    assert first.headers["etag"] == f'"{first_body["payload"]["canonical_hash"]}"'
    assert first.headers["x-projection-revision"] == "7"
    assert (
        client.get(
            "/read-models/flow-projection",
            params={"project_ids": "project-1", "limit": 2},
            headers=_headers("user-1") | {"If-None-Match": first.headers["etag"]},
        ).status_code
        == 304
    )
    assert first_body["payload"]["details"][0]["vendor_name"] == "Vendor One"
    assert first_body["payload"]["details"][0]["desc_reason"] == "Foundation"
    assert first_body["payload"]["details"][0]["sw_cost_code"] == (
        "01-00-0020 Framing Material"
    )
    assert first_body["payload"]["details"][0]["recognized_cost_code"] == (
        "01-00-0010 Framing Labor"
    )
    runner.details[0]["desc_details"] = "Revised concrete pour"
    changed = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-1", "limit": 2},
        headers=_headers("user-1"),
    )
    assert changed.headers["etag"] != first.headers["etag"]
    assert reordered_scope.json()["snapshot_version"] == canonical_scope.json()["snapshot_version"]
    assert [row["record_key"] for row in second.json()["payload"]["details"]] == ["r-3"]
    assert queried.status_code == 200
    assert [row["split_amount"] for row in queried.json()["payload"]["details"]] == [
        30.0,
        20.0,
    ]
    assert queried.json()["payload"]["total_count"] == 3
    flow_cache = client.app.state.read_model_provider._flow_base_cache_payload
    assert flow_cache is not None
    assert "query_inventory_rows" not in flow_cache
    cross_scope = client.get(
        "/read-models/flow-projection",
        params={"project_ids": "project-2", "limit": 2, "cursor": cursor},
        headers=_headers("user-1"),
    )
    assert cross_scope.status_code == 400
    assert cross_scope.json()["code"] == "invalid_cursor"
    detail_sql = [
        sql
        for sql, _params in runner.calls
        if "join business_flow_projection_leaf_rows leaf" in sql
    ]
    base_detail_sql = [
        sql for sql in detail_sql if "count(*) over() as query_total_count" not in sql
    ]
    assert all(" offset " not in f" {sql} " for sql in base_detail_sql)
    assert any(
        f"({project_group_sql()}, leaf.record_id, leaf.sort_order, leaf.row_id, leaf.source_key) >"
        in sql
        for sql in detail_sql
    )
    assert any(
        "count(*) over() as query_total_count" in sql
        and "as _query_split_amount" in sql
        and "(flow._query_split_amount) ~" in sql
        and " desc" in sql
        and sql.endswith("limit %s offset %s")
        for sql in detail_sql
    )
    amount_detail_sql = [sql for sql in detail_sql if " as flow_amount" in sql]
    assert amount_detail_sql
    assert all("amount_override.column='amount'" in sql for sql in amount_detail_sql)
    assert all("flow_code_dictionary on true" in sql for sql in amount_detail_sql)
    assert all(
        "left join cloud_cost_code_dict recognized_code_dictionary" in sql
        for sql in amount_detail_sql
    )
    assert all("source.sw_project_addr" in sql for sql in amount_detail_sql)
    assert all("source.desc_project_addr" in sql for sql in amount_detail_sql)
    assert all("regexp_split_to_array" in sql for sql in amount_detail_sql)
    assert all("chr(10) || chr(13)" in sql for sql in amount_detail_sql)
    assert all("[[:space:]]*[|;,；，]+[[:space:]]*" in sql for sql in amount_detail_sql)
    assert all("as source_code(token, ordinal)" in sql for sql in amount_detail_sql)
    assert all("source_code_identity.normalized_code" in sql for sql in amount_detail_sql)
    assert all(
        "dictionary.code=source_code_identity.normalized_code" in sql
        for sql in amount_detail_sql
    )
    assert all(
        "dictionary.code, nullif(btrim(source_code.token), '')" in sql
        for sql in amount_detail_sql
    )
    assert not any(
        "dictionary.code=btrim(source_code.token)" in sql for sql in amount_detail_sql
    )
    assert all(
        "coalesce(nullif(amount_override.value, ''), source.amount) as flow_amount"
        in sql
        for sql in amount_detail_sql
    )
    assert all(
        "'flow_amount_override:' || leaf.record_id::text" in sql
        for sql in amount_detail_sql
    )
    assert not any(
        "as _query_split_amount" in sql and "count(*) over() as query_total_count" not in sql
        for sql in detail_sql
    )

    numeric_contract_rows = [
        {"row_id": str(index), "request_no": value}
        for index, value in enumerate(("$2", "2.0", " 2", "2", "1,000", "10", "abc"))
    ]
    assert [
        row["request_no"]
        for row in _apply_flow_query(
            numeric_contract_rows,
            {"filters": {}, "sorts": [["request_no", "asc"]], "search": ""},
        )
    ] == ["2", "2.0", "10", " 2", "$2", "1,000", "abc"]
    assert [
        row["request_no"]
        for row in _apply_flow_query(
            numeric_contract_rows,
            {
                "filters": {"request_no": {"num_min": 2.0, "num_max": 2.0}},
                "sorts": [],
                "search": "",
            },
        )
    ] == ["2.0", "2"]
    stable_contract_rows = [
        {
            "recognized_project_id": project_id,
            "record_id": record_id,
            "sort_order": 0,
            "row_id": row_id,
            "source_key": "speed_lark",
            "request_no": "stable match",
        }
        for project_id, record_id, row_id in (
            ("project-2", 1, "row-c"),
            ("project-1", 2, "row-b"),
            ("project-1", 1, "row-a"),
        )
    ]
    assert [
        row["row_id"]
        for row in _apply_flow_query(
            stable_contract_rows,
            {"filters": {}, "sorts": [], "search": "stablematch"},
        )
    ] == ["row-a", "row-b", "row-c"]

    from unittest.mock import Mock

    for operation in ("upsert", "delete", "restore"):
        metadata_runner = Mock(
            return_value=[
                {
                    "event_sequence": 11,
                    "operation": operation,
                    "entity_type": "source_version_record",
                    "field_key": "",
                    "authoritative_result": {},
                }
            ]
        )
        advanced = PostgresReadModelProvider(
            "postgresql://example",
            query_runner=metadata_runner,
        )._advance_flow_content_cache(
            {"event_sequence": 10, "full_content_hash": "stable-flow-hash"},
            unpaged_detail_query="select 1",
            detail_params=(),
            project_ids=(),
            event_sequence=11,
        )
        assert advanced == {
            "event_sequence": 11,
            "full_content_hash": "stable-flow-hash",
        }
        assert metadata_runner.call_count == 1


def test_flow_projection_user_without_edit_scope_still_reads_non_hidden_rows() -> None:
    runner = _ProjectionRunner()
    client = _client(runner)

    response = client.get(
        "/read-models/flow-projection",
        headers=_headers("no-projects"),
    )

    assert response.status_code == 200
    assert len(response.json()["payload"]["details"]) == 4
    assert len(response.json()["payload"]["rollups"]) == 2
    assert any("from business_flow_projection_leaf_rows" in sql for sql, _params in runner.calls)


def test_flow_projection_fails_closed_without_migration_or_output() -> None:
    class UndefinedTable(Exception):
        sqlstate = "42P01"

    def missing_migration(_query, _params):
        raise UndefinedTable("projection table missing")

    missing_provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=missing_migration,
    )
    missing_app = create_app(
        Settings(),
        auth_backend=_Auth(),
        read_model_provider=missing_provider,
    )
    missing = TestClient(missing_app).get(
        "/read-models/flow-projection",
        headers=_headers("user-1"),
    )

    runner = _ProjectionRunner()
    runner.output = {}
    unavailable = _client(runner).get(
        "/read-models/flow-projection",
        headers=_headers("user-1"),
    )

    assert missing.status_code == 503
    assert missing.json()["code"] == "read_model_unavailable"
    assert unavailable.status_code == 503
    assert unavailable.json()["code"] == "read_model_unavailable"


@pytest.mark.parametrize("old_amount,new_amount,target,project,record_delta,flow_amount,expected", [
    ("1.005", "1.015", "A", "A", 0, "2.005", ("0.00", "0.02", 0)),
    ("1.005", "1.005", "B", "A", 0, "2.005", ("0.00", "-1.00", -1)),
    ("1.005", "1.005", "B", "B", 1, "2.005", ("2.01", "1.00", 1)),
    ("1.005", "1.005", "B", "A", -1, "-2.005", ("2.01", "-1.00", -1)),
    ("4000", "3500", "A", "A", 0, "10000", ("0.00", "-500.00", 0)),
])
def test_scalar_footer_delta_preserves_visible_precision_and_source_membership(
        old_amount, new_amount, target, project, record_delta, flow_amount, expected):
    from business_api.financial_edit import scalar_flow_footer_delta

    delta = scalar_flow_footer_delta({"project_id": "A", "split_amount": old_amount},
        {"project_id": target, "split_amount": new_amount}, project_id=project,
        flow_amount=flow_amount, record_count_delta=record_delta)
    assert (delta["flow_amount"], delta["split_amount"], delta["leaf_count_delta"]) == expected



@pytest.mark.parametrize("project", ["S0118", "raw:125 Kirk Ave.", "raw:125 Kirk Ave"])
def test_flow_cursor_roundtrip_keeps_standard_and_exact_original_name_scopes(project):
    from business_api.postgres_read_models import (
        _decode_flow_cursor,
        _encode_flow_cursor,
        _flow_scope_hash,
    )
    from business_api.read_models import InvalidReadModelCursor

    key = (project, 4386556858176671931, 1, "raw-second-leaf", "speed_lark")
    scope = _flow_scope_hash((project,))
    token = _encode_flow_cursor(output_revision=54, scope_hash=scope, key=key)
    assert _decode_flow_cursor(token, output_revision=54, scope_hash=scope) == key
    # A blank standard recognition cannot become the routing key for a raw leaf.
    invalid = _encode_flow_cursor(output_revision=54, scope_hash=scope, key=("", *key[1:]))
    with pytest.raises(InvalidReadModelCursor):
        _decode_flow_cursor(invalid, output_revision=54, scope_hash=scope)
    for other in {"S0118", "raw:125 Kirk Ave.", "raw:125 Kirk Ave"} - {project}:
        with pytest.raises(InvalidReadModelCursor):
            _decode_flow_cursor(token, output_revision=54, scope_hash=_flow_scope_hash((other,)))

from __future__ import annotations

import asyncio
from typing import Any

from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import apply_typed_mutation
from business_api.runtime_snapshots import normalize_runtime_snapshot
from business_api.widget_projections import metrics_widget_payload, payment_widget_payload


def _fetchall(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
    normalized = " ".join(query.casefold().split())
    if "from cloud_cost_code_dict" in normalized:
        return [{"code": "01-100", "description": "Concrete", "desc_zh": "混凝土"}]
    if "from cloud_project_master" in normalized:
        return [{"project_id": "p1", "project_name": "Alpha"}]
    if "from cloud_budget_rows" in normalized:
        return [{"project_id": "p1", "cost_code": "01-100", "budget": 5000}]
    if "from business_flow_projection_leaf_rows" in normalized:
        return []
    if "from cloud_off_process_cost" in normalized:
        return []
    if "from business_project_rollup_rows" in normalized:
        return [{"project_id": "p1", "incurred_total": 1200}]
    if "from cloud_custom_cell_values" in normalized:
        return [
            {
                "row_key": "code-01-100",
                "column_key": "mx_benchmark",
                "value": "外墙面积",
                "revision": 4,
            },
            {
                "row_key": "contract-c1",
                "column_key": "mc_benchmark",
                "value": "生活面积",
                "revision": 5,
            },
        ]
    if "from cloud_contract_ledger c" in normalized:
        return [
            {
                "contract_id": "c1",
                "contract_name": "Main contract",
                "vendor_name": "Vendor",
                "signed_date": "2026-01-01",
                "remark": "cloud remark",
                "contract_revision": 6,
                "line_id": "l1",
                "project_id": "p1",
                "cost_code": "01-100",
                "split_amount": 1000,
            }
        ]
    raise AssertionError(normalized)


def test_payment_and_metrics_widgets_are_complete_cloud_payloads() -> None:
    payment = payment_widget_payload(_fetchall, org_id="local", project_ids=("p1",))
    metrics = metrics_widget_payload(
        _fetchall,
        org_id="local",
        project_ids=("p1",),
        project_info={
            "rows": [
                {
                    "values": {
                        "project_id": "p1",
                        "building_area": 100,
                        "living_area": 80,
                        "exterior_wall_area": 50,
                    }
                }
            ]
        },
    )

    assert payment["schema_version"] == "payment_widget.v1"
    assert set(payment["timelines_by_granularity"]) == {
        "month",
        "week",
        "half_month",
        "quarter",
    }
    benchmark = metrics["benchmark"]["rows"][0]
    assert metrics["schema_version"] == "metrics_widget.v1"
    assert benchmark["cells"]["mx_benchmark"] == "外墙面积"
    assert benchmark["cells"]["p1::qty"] == 50.0
    assert benchmark["cells"]["p1::budget_per_benchmark"] == 100.0
    assert benchmark["field_mutations"]["mx_benchmark"] == {
        "operation": "upsert",
        "entity_type": "custom_cell_value",
        "entity_id": "metrics:code-01-100:mx_benchmark",
        "field_key": "mx_benchmark",
        "expected_revision": 4,
        "payload": {
            "view_key": "metrics",
            "row_key": "code-01-100",
            "column_key": "mx_benchmark",
        },
    }
    contract = metrics["contract"]["rows"][0]
    assert contract["cells"]["mc_benchmark"] == "生活面积"
    assert contract["cells"]["mc_per_benchmark"] == 12.5
    assert contract["field_mutations"]["mc_remark"]["entity_type"] == "contract_ledger"
    assert contract["field_mutations"]["mc_remark"]["expected_revision"] == 6


def test_budget_and_report_widget_actions_are_in_normalized_contract() -> None:
    budget = normalize_runtime_snapshot(
        "project_budget",
        {
            "schema_version": "project_budget.v1",
            "project_id": "p1",
            "projection_revision": "8",
            "versions": [{"version_id": "v1", "revision": 3, "is_current": 1}],
            "tabs": [{"version_id": "v1", "tab_alias": "Current"}],
        },
    )
    report = normalize_runtime_snapshot(
        "cost_report",
        {
            "schema_version": "cost_report.v1",
            "project_id": "p1",
            "projection_revision": "9",
            "snapshots": [{"id": "s1", "project_id": "p1", "revision": 2}],
        },
    )

    assert budget["presentation"]["widget_payload"]["schema_version"] == (
        "project_budget_widget.v1"
    )
    assert budget["presentation"]["metadata"] == {"project_id": "p1"}
    assert budget["rows"][0]["row_key"] == "v1"
    assert budget["rows"][0]["row_actions"]["budget_version"]["payload"] == {
        "project_id": "p1",
        "version_id": "v1",
    }
    report_widget = report["presentation"]["widget_payload"]
    assert report_widget["schema_version"] == "cost_report_widget.v1"
    assert report_widget["capture_action"]["job_type"] == "capture_cost_report_snapshot"
    assert report_widget["history_action"]["path"] == "/runtime/snapshots"
    assert report_widget["export_authority"] == "cloud_snapshot_payload"
    assert report["rows"][0]["row_actions"]["snapshot_lifecycle"] == {
        "entity_type": "cost_report_snapshot",
        "entity_id": "s1",
        "expected_revision": 2,
        "operations": ["delete", "restore"],
        "payload": {"project_id": "p1"},
    }


def test_contract_ledger_snapshot_publishes_authoritative_editable_ui_values() -> None:
    snapshot = normalize_runtime_snapshot(
        "contract_ledger",
        {
            "contracts": [
                {
                    "id": "contract-1",
                    "project_id": "project-1",
                    "contract_name": "Main scope",
                    "vendor_name": "Vendor A",
                    "contracting_method": "Tender",
                    "award_status": "Awarded",
                    "contract_amount": "125.50",
                    "signed_date": "2026-07-14",
                    "remark": "Cloud authority",
                    "revision": 7,
                }
            ],
            "lines": [
                {
                    "id": "line-1",
                    "contract_id": "contract-1",
                    "project_id": "project-1",
                    "scope_cost_code": "01-100",
                    "split_amount": "25.50",
                    "revision": 8,
                }
            ],
        },
    )

    contract, line = snapshot["rows"]
    expected_contract_values = {
        "led_projects": "project-1",
        "led_scope": "Main scope",
        "led_vendor_name": "Vendor A",
        "led_contracting_method": "Tender",
        "led_award_status": "Awarded",
        "led_contract_amount": "125.50",
        "led_signed_date": "2026-07-14",
        "led_remark": "Cloud authority",
    }
    expected_line_values = {
        "led_split_project": "project-1",
        "led_scope_code": "01-100",
        "led_scope_split_amount": "25.50",
    }
    assert {
        field: contract["values"][field] for field in expected_contract_values
    } == expected_contract_values
    assert {field: line["values"][field] for field in expected_line_values} == (
        expected_line_values
    )
    for row in (contract, line):
        for field in row["editable_fields"]:
            assert field in row["values"]
            assert field in row["field_revisions"]
            assert row["field_mutations"][field]["field_key"] == field


class _Cursor:
    def __init__(self, fetchones: list[dict[str, Any] | None]) -> None:
        self.fetchones = list(fetchones)
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(query.casefold().split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.fetchones.pop(0) if self.fetchones else None


def _body(entity_type: str, entity_id: str, *, field_key: str, payload: dict[str, Any]):
    return MutationDryRunRequest(
        operation="upsert",
        entity_type=entity_type,
        entity_id=entity_id,
        field_key=field_key,
        expected_revision=0,
        client_mutation_id=f"widget-{entity_id}",
        payload=payload,
    )


def test_metrics_retained_edits_have_cloud_only_typed_handlers() -> None:
    user = UserContext(user_id="u1", role="editor", project_ids=["p1"])
    override_cursor = _Cursor([])
    asyncio.run(
        apply_typed_mutation(
            override_cursor,
            _body(
                "custom_cell_value",
                "metrics:code-01-100:mx_benchmark",
                field_key="mx_benchmark",
                payload={
                    "view_key": "metrics",
                    "row_key": "code-01-100",
                    "column_key": "mx_benchmark",
                    "new_value": "外墙面积",
                },
            ),
            user,
        )
    )
    contract_cursor = _Cursor(
        [
            {"id": "c1", "project_id": "p1", "contract_name": "Contract"},
            {"exists": 1},
        ]
    )
    asyncio.run(
        apply_typed_mutation(
            contract_cursor,
            _body(
                "contract_ledger",
                "c1",
                field_key="remark",
                payload={
                    "id": "c1",
                    "project_id": "p1",
                    "field_key": "remark",
                    "new_value": "server note",
                },
            ),
            user,
        )
    )

    assert any("insert into cloud_custom_cell_values" in query for query, _ in override_cursor.calls)
    contract_sql = " ".join(query for query, _ in contract_cursor.calls)
    assert "update cloud_contract_ledger set remark=%s" in contract_sql
    assert "insert into cloud_contract_ledger" not in contract_sql

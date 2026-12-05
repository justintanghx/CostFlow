from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

import pytest

from business_api.analysis_projections import exact_metrics_widget_payload
from business_api.app import _runtime_org_project_budget_payload
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import apply_typed_mutation
from business_api.project_rollup_jobs import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
from business_api.runtime_snapshots import merge_runtime_pages, normalize_runtime_snapshot
from business_api.widget_projections import (
    _dynamic_events,
    _legacy_payment_timeline,
    _p1_financial_amounts,
    _timelines,
    metrics_widget_payload,
    payment_widget_payload,
)
from costflow import ui_colors
from costflow.app.controllers.cloud_authority import (
    _metric_table_from_payload,
    _payment_timelines_from_payload,
)
from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.services.cloud_runtime import CloudScope, SnapshotEnvelope, SnapshotManifest
from costflow.services.cloud_view_authority import (
    COMPOSITE_WIDGET_FIELDS,
    canonical_snapshot_content_hash,
    validate_view_snapshot,
)
from costflow.services.runtime_presentation import (
    LEGACY_PRESENTATION_CONTRACT_VERSION,
    PRESENTATION_CONTRACT_VERSION,
    SUPPORTED_PRESENTATION_CONTRACT_VERSIONS,
    presentation_contract_payload,
    presentation_filter_values,
    presentation_widget_fields,
)


@pytest.mark.parametrize("version", sorted(SUPPORTED_PRESENTATION_CONTRACT_VERSIONS))
def test_off_process_registry_preserves_shipped_wire_contract(version):
    from costflow.services.runtime_presentation import VIEW_PRESENTATION_CONTRACTS

    assert "op_attributed_contract" in VIEW_PRESENTATION_CONTRACTS["off_process_cost"].display_fields
    payload = presentation_contract_payload("off_process_cost", version)
    shipped_fields = [
        "op_project", "op_cost_code", "op_amount", "op_paid_amount", "op_cost_item",
        "op_cost_desc", "op_payee", "op_pay_date", "op_include_dynamic",
    ]
    assert payload["display_fields"] == payload["required_fields"] == shipped_fields
    assert payload["optional_value_fields"] == shipped_fields[1:]
    assert payload["column_title_keys"] == {field: f"column.{field}" for field in shipped_fields}
    assert presentation_contract_payload(" off_process_cost ", version) == payload


def test_payment_project_names_use_authorized_original_name_directory():
    from business_api.project_grouping import project_directory_sql
    from business_api.widget_projections import _project_names

    projects = ("S0118", "raw:125 Kirk Ave.", "raw:125 Kirk Ave", "raw:345 Morse", "missing")
    expected = {"S0118": "Standard project", "raw:125 Kirk Ave.": "125 Kirk Ave.",
                "raw:125 Kirk Ave": "125 Kirk Ave", "raw:345 Morse": "345 Morse"}

    def fetchall(sql, params):
        assert f"from {project_directory_sql()} project" in sql
        assert "project.org_id=%s" in sql and "project.project_id=any(%s::text[])" in sql
        assert params == ("local", list(projects))
        return [{"project_id": key, "project_name": name} for key, name in expected.items()]

    assert _project_names(fetchall, org_id="local", project_ids=projects) == expected


def test_presentation_registry_covers_every_view_and_matches_grid_fields() -> None:
    from costflow.services.i18n import translator
    from costflow.services.runtime_presentation import (
        VIEW_PRESENTATION_CONTRACTS,
        presentation_contract_payload,
    )
    from costflow.views.grid_columns import ViewMode, visible_columns

    assert set(VIEW_PRESENTATION_CONTRACTS) == {mode.value for mode in ViewMode}
    composite_views = {"metrics", "payment", "project_budget", "cost_report"}
    for mode in ViewMode:
        contract = VIEW_PRESENTATION_CONTRACTS[mode.value]
        payload = presentation_contract_payload(mode.value)
        assert translator().has(payload["title_key"])
        assert all(translator().has(key) for key in payload["column_title_keys"].values())
        if mode.value in composite_views:
            assert contract.widget_fields
            continue
        assert contract.display_fields == tuple(
            column.key for column in visible_columns(mode, hidden_keys=set())
        )

    dictionary_aliases = dict(VIEW_PRESENTATION_CONTRACTS["cost_code_dict"].field_aliases)
    assert dictionary_aliases["ccd_code"] == ("code",)
    assert "fee_notes" in VIEW_PRESENTATION_CONTRACTS["fee_category"].display_fields
    expected_project_fields = {
        "cost_summary": ("summary_project_name",),
        "project_info": ("project_info_project_name",),
        "cost_code": ("project_name", "recognized_project_name"),
        "flow": ("project_name", "recognized_project_name"),
        "contract_ledger": ("led_projects", "led_split_project"),
        "off_process_cost": ("op_project",),
    }
    for view_key, contract in VIEW_PRESENTATION_CONTRACTS.items():
        assert contract.project_name_fields == expected_project_fields.get(view_key, ())
        assert set(contract.project_name_fields).issubset(contract.display_fields)
        assert contract.flow_source_field == ("flow_type" if view_key == "flow" else "")
        assert contract.flow_status_field == ("flow_status" if view_key == "flow" else "")
        assert "project_name_fields" not in presentation_contract_payload(view_key)

    assert presentation_filter_values(
        "contract_ledger",
        {
            "led_projects": "Project A",
            "led_split_project": "Project B",
            "project_name": "undeclared alias",
        },
    ) == {
        "project_names": ("Project A", "Project B"),
        "flow_source": "",
        "flow_status": "",
    }
    assert presentation_filter_values(
        "flow",
        {
            "project_name": "Project A",
            "recognized_project_name": "Project A",
            "flow_type": "Speed Lark",
            "flow_status": "Approved",
        },
    ) == {
        "project_names": ("Project A",),
        "flow_source": "Speed Lark",
        "flow_status": "Approved",
    }


@pytest.mark.parametrize(
    ("view_key", "native", "expected_state", "expected_reason"),
    [
        (
            "flow",
            {"view_key": "flow"},
            "incomplete",
            "empty.authority_unverified",
        ),
        (
            "project_info",
            {
                "view_key": "project_info",
                "project_id": "project-1",
                "empty_authority_verified": True,
            },
            "incomplete",
            "empty.active_scope_missing_rows",
        ),
        (
            "off_process_cost",
            {
                "view_key": "off_process_cost",
                "project_id": "project-1",
                "empty_authority_verified": True,
            },
            "verified_empty",
            "",
        ),
        (
            "fee_category",
            {
                "view_key": "fee_category",
                "project_id": "project-1",
                "empty_authority_verified": True,
            },
            "verified_empty",
            "",
        ),
        (
            "cost_code_dict",
            {
                "view_key": "cost_code_dict",
                "empty_authority_verified": True,
            },
            "incomplete",
            "empty.not_allowed",
        ),
    ],
)
def test_zero_rows_require_view_specific_authority_evidence(
    view_key: str,
    native: dict[str, Any],
    expected_state: str,
    expected_reason: str,
) -> None:
    from costflow.services.runtime_presentation import presentation_state

    state, missing = presentation_state(native, total_count=0, missing_requirements=())

    assert state == expected_state
    if expected_reason:
        assert expected_reason in missing
    else:
        assert missing == ()


def _fetchall(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
    normalized = " ".join(query.casefold().split())
    if "from cloud_cost_code_dict" in normalized:
        return [{"code": "01-100", "description": "Concrete", "desc_zh": "混凝土"}]
    if "from cloud_project_master" in normalized:
        return [{"project_id": "p1", "project_name": "Alpha"}]
    if "from cloud_project_budget_versions" in normalized:
        return [
            {
                "project_id": "p1",
                # The workbook's authoritative total may include a tail/markup
                # outside the recognized per-code rows.
                "budget_amount": 5500,
                "summary_row_index": -1,
                "summary_row_manual": 0,
                "snapshot_json": {
                    "values": [
                        ["Cost Code", "Item", "Qty", "Unit Price", "Budget"],
                        ["01-100", "Concrete", "1", "5000", "5000"],
                    ]
                },
                "column_label_map_json": {
                    "0": "cost_code",
                    "1": "item",
                    "2": "quantity",
                    "3": "unit_price",
                    "4": "budget",
                },
                "recognized_json": {"1": {"cost_code": "01-100 Concrete"}},
            }
        ]
    if "from business_flow_projection_leaf_rows" in normalized:
        return []
    if "from cloud_off_process_payments" in normalized:
        return []
    if "from cloud_off_process_cost" in normalized:
        return []
    if "from business_project_financial_current_read" in normalized:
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


def test_payment_and_metrics_widgets_are_complete_cloud_payloads(request) -> None:
    from costflow.services import i18n

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")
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
    assert payment["amounts_by_project"]["p1"]["01-100"]["budget"] == 5000.0
    assert payment["budget_total_by_project"] == {"p1": 5500.0}
    assert payment["budget_total_by_project"]["p1"] - sum(
        item["budget"] for item in payment["amounts_by_project"]["p1"].values()
    ) == 500.0, "The source total and allocated code detail retain their distinct grains"
    assert set(payment["timelines_by_granularity"]) == {
        "month",
        "week",
        "half_month",
        "quarter",
    }
    assert payment["timelines"] == payment["timelines_by_granularity"]["month"]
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

    exact_metrics = exact_metrics_widget_payload(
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
        payment=payment,
    )
    exact_benchmark = exact_metrics["benchmark"]["rows"][0]
    assert exact_metrics["available_benchmarks"] == [
        "建筑面积",
        "生活面积",
        "外墙面积",
    ]
    assert exact_metrics["available_benchmark_keys"] == [
        "building_area",
        "living_area",
        "exterior_wall_area",
    ]
    assert exact_benchmark["cells"]["mx_benchmark"] == "建筑面积"
    assert exact_benchmark["semantic_cells"]["mx_benchmark"] == "building_area"
    first_mid = next(iter(exact_metrics["building"]["mid_labels"].values()))
    first_mid_semantic = next(
        iter(exact_metrics["building"]["mid_label_semantics"].values())
    )
    assert first_mid[0].startswith("建筑面积")
    assert first_mid_semantic["area_type_key"] == "building_area"
    decoded_benchmark = _metric_table_from_payload(
        exact_metrics["benchmark"],
        kind="benchmark",
        mutation_descriptors={},
    )
    decoded_building = _metric_table_from_payload(
        exact_metrics["building"],
        kind="building",
        mutation_descriptors={},
    )
    assert decoded_benchmark.rows[0].cells["mx_benchmark"] == "building_area"
    assert next(iter(decoded_building.mid_labels.values()))[0] == "100.00"

    payment_snapshot = normalize_runtime_snapshot(
        "payment",
        {
            "schema_version": "analysis_projection.v1",
            "view_key": "payment",
            "project_ids": ["p1"],
            "rows": [],
            "widget_payload": payment,
            "source_complete": True,
            "empty_authority_verified": True,
            "projection_revision": "payment:1",
        },
    )
    assert payment_snapshot["state"] == "ready"
    assert payment_snapshot["total_count"] == 1
    assert payment_snapshot["missing_requirements"] == []

    metrics_snapshot = normalize_runtime_snapshot(
        "metrics",
        {
            "schema_version": "analysis_projection.v1",
            "view_key": "metrics",
            "project_ids": ["p1"],
            "rows": [
                {
                    "row_key": "metrics:p1",
                    "values": {
                        "project_id": "p1",
                        "project_name": "Alpha",
                    },
                }
            ],
            "widget_payload": metrics,
            "component_revisions": {"project_count": 1},
            "source_complete": True,
            "empty_authority_verified": True,
            "projection_revision": "metrics:1",
        },
    )
    assert metrics_snapshot["state"] == "ready"
    assert metrics_snapshot["missing_requirements"] == []

    legacy_payment_snapshot = normalize_runtime_snapshot(
        "payment",
        {
            "schema_version": "analysis_projection.v1",
            "view_key": "payment",
            "project_ids": ["p1"],
            "rows": [],
            "widget_payload": payment,
            "source_complete": True,
            "empty_authority_verified": True,
            "projection_revision": "payment:legacy",
        },
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    legacy_metrics_snapshot = normalize_runtime_snapshot(
        "metrics",
        {
            "schema_version": "analysis_projection.v1",
            "view_key": "metrics",
            "project_ids": ["p1"],
            "rows": [
                {
                    "row_key": "metrics:p1",
                    "values": {"project_id": "p1", "project_name": "Alpha"},
                }
            ],
            "widget_payload": metrics,
            "component_revisions": {"project_count": 1},
            "source_complete": True,
            "empty_authority_verified": True,
            "projection_revision": "metrics:legacy",
        },
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    for view_key, snapshot in (
        ("payment", legacy_payment_snapshot),
        ("metrics", legacy_metrics_snapshot),
    ):
        assert snapshot["state"] == "ready"
        assert snapshot["missing_requirements"] == []
        widget = snapshot["presentation"]["widget_payload"]
        assert set(widget) == set(
            presentation_widget_fields(view_key, LEGACY_PRESENTATION_CONTRACT_VERSION)
        )
        assert set(snapshot["presentation"]["contract"]["widget_fields"]) == set(widget)
        assert snapshot["presentation_contract_version"] == (
            LEGACY_PRESENTATION_CONTRACT_VERSION
        )
        assert snapshot["presentation"]["contract"] == presentation_contract_payload(
            view_key, LEGACY_PRESENTATION_CONTRACT_VERSION
        )
    assert "semantic_contract_version" not in legacy_payment_snapshot["presentation"][
        "widget_payload"
    ]
    assert "available_benchmark_keys" not in legacy_metrics_snapshot["presentation"][
        "widget_payload"
    ]
    assert set(payment_snapshot["presentation"]["widget_payload"]) == set(
        presentation_widget_fields("payment", PRESENTATION_CONTRACT_VERSION)
    )
    assert set(metrics_snapshot["presentation"]["widget_payload"]) == set(
        presentation_widget_fields("metrics", PRESENTATION_CONTRACT_VERSION)
    )


def test_payment_v1_wire_stays_legacy_while_new_client_uses_semantic_keys() -> None:
    semantic = _timelines(
        [("p1", UNCATEGORIZED_COST_CODE_BUCKET_ID, date(2026, 4, 16), 12.5)],
        granularity="half_month",
    )["p1"]
    wire = _legacy_payment_timeline(semantic, granularity="half_month")

    assert wire["months"] == ["26M4下"]
    assert wire["period_keys"] == ["26M4H2"]
    assert wire["by_code"] == {"(未识别)": {"26M4下": 12.5}}
    assert wire["cost_code_keys"] == {
        "(未识别)": UNCATEGORIZED_COST_CODE_BUCKET_ID
    }

    decoded = _payment_timelines_from_payload({"p1": wire})["p1"]
    assert decoded.months == ["26M4H2"]
    assert decoded.by_code == {
        UNCATEGORIZED_COST_CODE_BUCKET_ID: {"26M4H2": 12.5}
    }


def test_dynamic_events_keep_each_leaf_amount_in_its_own_requested_project() -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    def fetchall(query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        calls.append((" ".join(query.casefold().split()), params))
        if "canonical_flow_cost_facts.v1" in query.casefold():
            return [
                {
                    "project_id": "p1",
                    "cost_code": "01-100",
                    "split_amount": 125,
                    "request_no": "20260715",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "dynamic_override": "",
                },
                {
                    "project_id": "p2",
                    "cost_code": "01-100",
                    "split_amount": 875,
                    "request_no": "20260715",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "dynamic_override": "",
                },
                {
                    "project_id": "p1",
                    "cost_code": "01-200",
                    "split_amount": 25,
                    "request_no": "20260716",
                    "flow_type": "Payment - Project Expense (Soft Cost)",
                    "status": "Approved",
                    "dynamic_override": " YES ",
                },
            ]
        return []

    assert _dynamic_events(fetchall, org_id="local", project_ids=("p1",)) == [
        ("p1", "01-100", date(2026, 7, 15), 125.0),
        ("p1", "01-200", date(2026, 7, 16), 25.0),
    ]

    query, params = calls[0]
    assert "canonical_flow_cost_facts.v1" in query
    assert "fact.project_id=any(%s::text[])" in query
    assert "include_state.column='include_in_dynamic'" in query
    assert "fact.include_in_dynamic='yes'" in query
    assert "sum(fact.split_amount) as split_amount" in query
    assert "group by fact.project_id" in query
    assert params == ("local", ["p1"], "local", ["p1"])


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
    assert budget["presentation"]["widget_payload"]["project_ids"] == ["p1"]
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


def test_project_budget_widget_preserves_source_authority_and_diagnostic_detail() -> None:
    financial = {
        "budget_diagnostics": {"p1": {"version_id": "v1", "rows": [{"row_index": 7}]}},
        "metrics": {"budget_amount": 1000.0},
        "warnings": [
            {
                "code": "budget.declared_total_mismatch",
                "project_id": "p1",
                "source_declared_total": 1000.0,
                "calculated_detail_total": 1200.0,
                "difference": 200.0,
            }
        ],
    }
    normalized = normalize_runtime_snapshot(
        "project_budget",
        {
            "project_id": "p1",
            "projection_revision": "budget-r1",
            "source_complete": True,
            "financial_contract": financial,
            "versions": [
                {
                    "project_id": "p1",
                    "version_id": "v1",
                    "is_current": 1,
                    "budget_amount": 1000.0,
                }
            ],
            "tabs": [],
        },
    )

    widget = normalized["presentation"]["widget_payload"]
    assert widget["summary"]["budget_amount"] == 1000.0
    assert widget["summary"]["source_declared_budget_amount"] == 1000.0
    assert widget["summary"]["budget_total_difference"] == 200.0
    assert widget["summary"]["budget_warnings"] == financial["warnings"]
    current = widget["current_version"]
    assert current["budget_amount"] == 1000.0
    assert current["source_declared_budget_amount"] == 1000.0
    assert current["authoritative_budget_amount"] == 1000.0
    assert current["calculated_detail_budget_amount"] == 1200.0
    assert current["budget_total_difference"] == 200.0
    assert current["budget_contribution_diagnostics"]["rows"] == [{"row_index": 7}]


def test_budget_widget_never_attaches_another_versions_diagnostics():
    from business_api.widget_projections import project_budget_widget_payload

    widget = project_budget_widget_payload({
        "project_id": "p1", "versions": [{"project_id": "p1", "version_id": "v2", "is_current": 1}],
        "financial_contract": {"budget_diagnostics": {"p1": {"version_id": "v1", "rows": []}}},
    })
    assert "budget_contribution_diagnostics" not in widget["current_version"]


def test_org_budget_snapshot_matches_desktop_composite_contract() -> None:
    class BudgetProvider:
        def project_budget(
            self, *, project_id: str, limit: int = 1000, cursor: str = ""
        ) -> dict[str, Any]:
            assert limit == 1000
            assert cursor == ""
            return {
                "schema_version": "a8_project_budget.v1",
                "project_id": project_id,
                "projection_revision": f"budget:{project_id}:1",
                "versions": [
                    {
                        "version_id": f"{project_id}-v1",
                        "revision": 1,
                        "is_current": 1,
                    }
                ],
                "tabs": [
                    {
                        "version_id": f"{project_id}-v1",
                        "tab_alias": "Current",
                    }
                ],
                    "has_more": False,
                    "next_cursor": "",
                    "source_complete": True,
                    "empty_authority_verified": False,
                    "generated_at": "2026-07-14T00:00:00Z",
                }

    native = asyncio.run(
        _runtime_org_project_budget_payload(
            BudgetProvider(),
            project_ids=("project-1", "project-2"),
            limit=1000,
        )
    )
    payload = normalize_runtime_snapshot(
        "project_budget", merge_runtime_pages("project_budget", [native])
    )
    scope = CloudScope("account-1", "local", "__org__", "project_budget")
    envelope = SnapshotEnvelope(
        manifest=SnapshotManifest(
            scope=scope,
            revision="budget-org:1",
            content_hash=canonical_snapshot_content_hash(payload),
            event_sequence=1,
            state=payload["state"],
            presentation_contract_version=payload["presentation_contract_version"],
            missing_requirements=tuple(payload["missing_requirements"]),
            total_count=payload["total_count"],
        ),
        payload=payload,
    )

    validated = validate_view_snapshot(envelope, expected_scope=scope)

    widget_payload = validated.presentation["widget_payload"]
    assert frozenset(widget_payload) == COMPOSITE_WIDGET_FIELDS["project_budget"]
    assert widget_payload["project_ids"] == ["project-1", "project-2"]
    assert [row["project_id"] for row in widget_payload["current_versions"]] == [
        "project-1",
        "project-2",
    ]
    assert widget_payload["current_version"] is None
    assert native["project_ids"] == ["project-1", "project-2"]


def test_contract_ledger_snapshot_publishes_authoritative_editable_ui_values() -> None:
    snapshot = normalize_runtime_snapshot(
        "contract_ledger",
        {
            "contracts": [
                {
                    "id": "contract-1",
                    "project_id": "project-1",
                    "project_name": "1049 Woodland AVE Menlo Park CA 95025",
                    "contract_name": "Main scope",
                    "vendor_name": "Vendor A",
                    "contracting_method": "Tender",
                    "award_status": "Awarded",
                    "contract_amount": "125.50",
                    "signed_date": "2026-07-14",
                    "remark": "Cloud authority",
                    "preview_url": "https://example.test/contracts/1/preview",
                    "download_url": "https://example.test/contracts/1/download",
                    "background": "#eef8f1",
                    "cell_backgrounds": {"led_contract_amount": "#fff59d"},
                    "cell_fg": {"led_contract_amount": "#8a1c1c"},
                    "cell_bold": ["led_contract_amount"],
                    "tooltips": {"led_contract_amount": "Authoritative contract amount"},
                    "revision": 7,
                }
            ],
            "lines": [
                {
                    "id": "line-1",
                    "contract_id": "contract-1",
                    "project_id": "project-1",
                    "project_name": "1049 Woodland AVE Menlo Park CA 95025",
                    "scope_cost_code": "01-100",
                    "split_amount": "25.50",
                    "revision": 8,
                }
            ],
        },
    )

    contract, line = snapshot["rows"]
    expected_contract_values = {
        "led_seq": "1",
        "led_projects": "1049 Woodland AVE Menlo Park CA 95025",
        "led_scope": "Main scope",
        "led_vendor_name": "Vendor A",
        "led_recognized_vendor": "Vendor A",
        "led_contracting_method": "Tender",
        "led_award_status": "Awarded",
        "led_contract_amount": "125.50",
        "led_signed_date": "2026-07-14",
        "led_remark": "Cloud authority",
        "led_preview_link": "https://example.test/contracts/1/preview",
        "led_download_link": "https://example.test/contracts/1/download",
    }
    expected_line_values = {
        "led_split_project": "1049 Woodland AVE Menlo Park CA 95025",
        "led_scope_code": "01-100",
        "led_scope_split_amount": "25.50",
    }
    assert {
        field: contract["values"][field] for field in expected_contract_values
    } == expected_contract_values
    assert {field: line["values"][field] for field in expected_line_values} == (
        expected_line_values
    )
    assert contract["background"] == "#eef8f1"
    assert contract["cell_backgrounds"] == {"led_contract_amount": "#fff59d"}
    assert contract["cell_fg"] == {"led_contract_amount": "#8a1c1c"}
    assert set(contract["cell_bold"]) == {
        "led_seq",
        "led_projects",
        "led_scope",
        "led_vendor_name",
        "led_contract_amount",
    }
    assert contract["tooltips"] == {
        "led_contract_amount": "Authoritative contract amount"
    }
    for row in (contract, line):
        for field in row["editable_fields"]:
            assert field in row["values"]
            assert field in row["field_revisions"]
            assert row["field_mutations"][field]["field_key"] == field


@pytest.mark.parametrize(
    ("view_key", "native", "row_index", "field"),
    [
        (
            "contract_ledger",
            {
                "contracts": [{"id": "contract-1", "project_id": "project-1"}],
                "lines": [
                    {
                        "id": "line-1",
                        "contract_id": "contract-1",
                        "project_id": "project-1",
                        "scope_cost_code": "01-100",
                        "scope_cost_code_description": "Concrete Labor",
                        "revision": 2,
                    }
                ],
            },
            1,
            "led_scope_code",
        ),
    ],
)
def test_cloud_contract_and_worker_cost_codes_use_dictionary_description_without_changing_identity(
    view_key: str,
    native: dict[str, Any],
    row_index: int,
    field: str,
) -> None:
    row = normalize_runtime_snapshot(view_key, native)["rows"][row_index]

    assert row["values"][field] == "01-100 Concrete Labor"
    assert row["values"]["scope_cost_code"] == "01-100"
    assert row["field_mutations"][field]["payload"]["field_key"] == "scope_cost_code"
    assert field not in row["cell_backgrounds"]


@pytest.mark.parametrize(
    ("view_key", "native", "row_index", "field"),
    [
        (
            "contract_ledger",
            {
                "contracts": [{"id": "contract-1", "project_id": "project-1"}],
                "lines": [
                    {
                        "id": "line-1",
                        "contract_id": "contract-1",
                        "project_id": "project-1",
                        "scope_cost_code": "99-999",
                        "revision": 2,
                    }
                ],
            },
            1,
            "led_scope_code",
        ),
    ],
)
def test_cloud_contract_and_worker_unmatched_cost_codes_keep_source_and_show_yellow(
    view_key: str,
    native: dict[str, Any],
    row_index: int,
    field: str,
) -> None:
    row = normalize_runtime_snapshot(view_key, native)["rows"][row_index]
    raw_code = row["values"]["scope_cost_code"]

    assert row["values"][field] == raw_code
    assert row["cell_backgrounds"][field] == ui_colors.RECOGNITION_UNMATCHED
    assert row["tooltips"][field]["message_key"] == "grid.tooltip.cost_code.unmatched"


def test_cost_code_snapshot_publishes_authoritative_editable_ui_values() -> None:
    snapshot = normalize_runtime_snapshot(
        "cost_code_dict",
        {
            "rows": [
                {
                    "code": "01-100",
                    "description": "Concrete",
                    "desc_zh": "混凝土",
                    "scope_en": "Foundation",
                    "scope_zh": "基础",
                    "revision": 4,
                }
            ]
        },
    )

    row = snapshot["rows"][0]
    expected_values = {
        "ccd_code": "01-100 Concrete",
        "ccd_desc": "Concrete",
        "ccd_desc_zh": "混凝土",
        "ccd_scope_en": "Foundation",
        "ccd_scope_zh": "基础",
    }
    assert {field: row["values"][field] for field in expected_values} == expected_values
    for field in row["editable_fields"]:
        assert field in row["values"]
        assert field in row["field_revisions"]
        assert row["field_mutations"][field]["field_key"] == field


@pytest.mark.parametrize(
    ("view_key", "native", "field", "raw_field"),
    [
        (
            "cost_code_dict",
            {
                "rows": [
                    {
                        "code": "99-999",
                        "description": "",
                        "revision": 1,
                    }
                ]
            },
            "ccd_code",
            "code",
        ),
        (
            "off_process_cost",
            {
                "rows": [
                    {
                        "id": "off-1",
                        "project_id": "project-1",
                        "cost_code": "99-999",
                        "cost_code_description": "",
                        "revision": 1,
                    }
                ]
            },
            "op_cost_code",
            "cost_code",
        ),
    ],
)
def test_other_unmatched_cost_code_cells_preserve_raw_identity_and_show_yellow(
    view_key: str,
    native: dict[str, Any],
    field: str,
    raw_field: str,
) -> None:
    row = normalize_runtime_snapshot(view_key, native)["rows"][0]

    assert row["values"][field] == "99-999"
    assert row["values"][raw_field] == "99-999"
    assert row["cell_backgrounds"][field] == ui_colors.RECOGNITION_UNMATCHED


def test_remaining_editable_snapshots_publish_authoritative_ui_values(request) -> None:
    from costflow.services import i18n

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")
    project_values = {
        "project_id": "project-1",
        "project_number": "P-001",
        "project_name": "Alpha",
        "is_sub_row": "Sub",
        "project_type": "Residential",
        "project_cost_owner": "Owner A",
        "project_latest_progress": "Framing",
        "area_type": "building_area",
        "house_type": "Detached",
        "floor_count": 2,
        "construction_type": "Wood",
        "zone": "Z1",
        "occupancy_group": "R3",
        "plot_area": 100,
        "building_area": 140,
        "main_building_area": 110,
        "adu_building_area": 30,
        "living_area": 110,
        "garage_area": 30,
        "porch_balcony_deck_area": 11,
        "exterior_wall_area": 170,
        "roof_area": 85,
        "main_living_area": 80,
        "main_floor_1_area": 40,
        "main_floor_2_area": 40,
        "main_floor_3_area": 0,
        "main_garage_area": 20,
        "main_porch_area": 5,
        "main_balcony_deck_area": 3,
        "main_exterior_wall_area": 120,
        "main_roof_area": 60,
        "adu_living_area": 30,
        "adu_garage_area": 10,
        "adu_porch_area": 2,
        "adu_balcony_deck_area": 1,
        "adu_exterior_wall_area": 50,
        "adu_roof_area": 25,
        "show_in_cost_summary": "yes",
    }
    cases = {
        "flow": {
            "native": {
                "details": [
                    {
                        "row_id": "flow-row-1",
                        "record_id": 1,
                        "recognized_project_id": "project-1",
                        "project_name": "Alpha",
                        "cost_code": "01-100",
                        "cost_code_description": "Concrete",
                        "split_amount": 125.5,
                        "split_basis": "amount",
                        "include_in_dynamic": "yes",
                        "contract_ids": ["contract-1"],
                        "row_revision": 5,
                    }
                ]
            },
            "expected": {"attributed_contract": "归属合同信息暂不可用"},
        },
        "off_process_cost": {
            "native": {
                "rows": [
                    {
                        "id": "off-1",
                        "project_id": "project-1",
                        "project_name": "Alpha",
                        "cost_code": "01-100",
                        "cost_code_description": "Concrete",
                        "payee": "Vendor A",
                        "amount": "125.50",
                        "cost_item": "Permit",
                        "cost_desc": "City permit",
                        "pay_date": "20260714",
                        "include_in_dynamic": "yes",
                        "revision": 5,
                    }
                ]
            },
            "expected": {
                "op_project": "Alpha",
                "op_cost_code": "01-100 Concrete",
                "op_payee": "Vendor A",
                "op_amount": "125.50",
                "op_cost_item": "Permit",
                "op_cost_desc": "City permit",
                "op_pay_date": "20260714",
                "op_include_dynamic": "yes",
            },
        },
        "project_info": {
            "native": {
                "rows": [
                    {
                        "row_key": "project-1",
                        "values": project_values,
                        "project_revision": 2,
                        "profile_revision": 3,
                    }
                ]
            },
            "expected": {
                "project_info_project_id": "P-001",
                "project_info_project_name": "Alpha",
                "project_info_is_sub_row": "Sub",
                "project_info_project_type": "Residential",
                "project_info_cost_owner": "Owner A",
                "project_info_latest_progress": "Framing",
                "project_info_area_type": "building_area",
                "project_info_house_type": "Detached",
                "project_info_floor_count": 2,
                "project_info_construction_type": "Wood",
                "project_info_zone": "Z1",
                "project_info_occupancy_group": "R3",
                "project_info_plot_area": 100,
                "project_info_building_area": 140,
                "project_info_main_building_area": 110,
                "project_info_adu_building_area": 30,
                "project_info_living_area": 110,
                "project_info_garage_area": 30,
                "project_info_porch_balcony_deck_area": 11,
                "project_info_exterior_wall_area": 170,
                "project_info_roof_area": 85,
                "project_info_main_living_area": 80,
                "project_info_main_floor_1_area": 40,
                "project_info_main_floor_2_area": 40,
                "project_info_main_floor_3_area": 0,
                "project_info_main_garage_area": 20,
                "project_info_main_porch_area": 5,
                "project_info_main_balcony_deck_area": 3,
                "project_info_main_exterior_wall_area": 120,
                "project_info_main_roof_area": 60,
                "project_info_adu_living_area": 30,
                "project_info_adu_garage_area": 10,
                "project_info_adu_porch_area": 2,
                "project_info_adu_balcony_deck_area": 1,
                "project_info_adu_exterior_wall_area": 50,
                "project_info_adu_roof_area": 25,
                "project_info_show_in_cost_summary": "yes",
            },
        },
        "supplier": {
            "native": {
                "rows": [
                    {
                        "row_key": "vendor-1",
                        "vendor_id": "vendor-1",
                        "vendor_name": "Vendor A",
                        "scope_of_work": "Framing",
                        "scope_cost_codes": "06-11-0000; 06-11-0010",
                        "split_amount": "125.00",
                        "revision": 6,
                    }
                ]
            },
            "expected": {
                "supplier_name": "Vendor A",
                "vendor_scope_of_work": "Framing",
                "vendor_scope_cost_codes": "06-11-0000; 06-11-0010",
                "split_amount": "125.00",
            },
        },

    }

    for view_key, case in cases.items():
        row = normalize_runtime_snapshot(view_key, case["native"])["rows"][0]
        expected = case["expected"]
        assert {field: row["values"][field] for field in expected} == expected
        if view_key == "flow":
            assert row["values"]["contract_ids"] == ["contract-1"]
            assignment = row["field_mutations"]["attributed_contract"]
            assert assignment["entity_type"] == "split_row"
            assert assignment["payload"]["row_id"] == "flow-row-1"
            assert assignment["payload"]["field_key"] == "attributed_contract"
        for field in row["editable_fields"]:
            assert field in row["values"]
            assert field in row["field_revisions"]
            assert row["field_mutations"][field]["field_key"] == field
        if view_key == "off_process_cost":
            assert row["field_mutations"]["op_project"]["field_key"] == "op_project"
            assert row["field_mutations"]["op_project"]["payload"]["field_key"] == "project_id"
            assert row["field_mutations"]["op_project"]["payload"]["project_id"] == "project-1"


def test_released_client_wire_keeps_legacy_display_aliases_for_semantic_values() -> None:
    project_native = {
        "rows": [
            {
                "row_key": "project-1",
                "values": {
                    "project_id": "project-1",
                    "project_number": "P-001",
                    "project_name": "Alpha",
                    "is_sub_row": True,
                    "area_type": "building_area",
                    "show_in_cost_summary": "yes",
                },
            }
        ]
    }
    legacy_project = normalize_runtime_snapshot(
        "project_info",
        project_native,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )["rows"][0]["values"]
    current_project = normalize_runtime_snapshot("project_info", project_native)["rows"][0][
        "values"
    ]

    assert legacy_project["project_info_is_sub_row"] == "子行"
    assert legacy_project["project_info_area_type"] == "建筑面积"
    assert legacy_project["project_info_show_in_cost_summary"] == "是"
    assert current_project["project_info_is_sub_row"] is True
    assert current_project["project_info_area_type"] == "building_area"
    assert current_project["project_info_show_in_cost_summary"] == "yes"

    cost_summary_native = {
        "rows": [
            {
                "row_key": "project-1",
                "values": {
                    "summary_project_id": "project-1",
                    "summary_project_name": "Alpha",
                    "summary_area_type": "living_area",
                },
            }
        ]
    }
    legacy_summary = normalize_runtime_snapshot(
        "cost_summary",
        cost_summary_native,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )["rows"][0]["values"]
    current_summary = normalize_runtime_snapshot("cost_summary", cost_summary_native)["rows"][
        0
    ]["values"]
    assert legacy_summary["summary_area_type"] == "生活面积"
    assert current_summary["summary_area_type"] == "living_area"

    off_process_native = {
        "rows": [
            {
                "id": "off-1",
                "project_id": "project-1",
                "project_name": "Alpha",
                "include_in_dynamic": "no",
            }
        ]
    }
    legacy_off_process = normalize_runtime_snapshot(
        "off_process_cost",
        off_process_native,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )["rows"][0]["values"]
    current_off_process = normalize_runtime_snapshot(
        "off_process_cost", off_process_native
    )["rows"][0]["values"]
    assert legacy_off_process["op_include_dynamic"] == "否"
    assert current_off_process["op_include_dynamic"] == "no"


def test_payment_p1_amounts_are_sparse_without_losing_dictionary_or_contract_semantics() -> None:
    calls: list[str] = []

    def fetchall(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
        normalized = " ".join(query.casefold().split())
        calls.append(normalized)
        if "from cloud_cost_code_dict" in normalized:
            return [
                {"code": "01-100", "description": "Concrete", "desc_zh": "混凝土"},
                {"code": "02-00-0000", "description": "Steel", "desc_zh": "钢材"},
                {
                    "code": "02-10-0010",
                    "description": "Steel detail",
                    "desc_zh": "钢材明细",
                },
            ]
        if "from cloud_project_master" in normalized:
            return [{"project_id": "p1", "project_name": "Alpha"}]
        if "from business_project_financial_current_read" in normalized:
            return [
                {
                    "project_id": "p1",
                    "output_revision": 7,
                    "values": {
                        "financial_authority_profile": "calculation_2_2_0_p1",
                        "financial_by_cost_code_schema_version": (
                            COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
                        ),
                        "summary_budget_amount": 100,
                        "summary_incurred_cost": 20,
                        "financial_by_cost_code": [
                            {
                                "cost_code": "01-100",
                                "own_budget_amount": 100,
                                "own_incurred_amount": 20,
                                "own_contract_amount": 50,
                                "pending_amount": 80,
                                "budget_overrun": 0,
                                "budget_surplus": 0,
                                "dynamic_amount": 100,
                            },
                            {
                                "cost_code": "02-00-0000",
                                "own_budget_amount": 0,
                                "has_own_budget": True,
                                "own_incurred_amount": 25,
                                "own_contract_amount": 0,
                                "pending_amount": 0,
                                "budget_overrun": 25,
                                "budget_surplus": 0,
                                "dynamic_amount": 25,
                            }
                        ],
                    },
                }
            ]
        if "canonical_flow_cost_facts.v1" in normalized or "cloud_off_process_payments" in normalized:
            return []
        raise AssertionError(normalized)

    payment = payment_widget_payload(fetchall, org_id="local", project_ids=("p1",))

    assert payment["all_codes"] == ["01-100", "02-00-0000", "02-10-0010"]
    assert set(payment["amounts_by_project"]["p1"]) == {"01-100", "02-00-0000"}
    assert payment["amounts_by_project"]["p1"]["01-100"]["fee_category"] == "分包商费用"
    explicit_zero = payment["amounts_by_project"]["p1"]["02-00-0000"]
    assert explicit_zero["budget"] == 0
    assert explicit_zero["incurred"] == 25
    assert explicit_zero["has_budget"] is True
    assert not any("contract_ids_json" in query for query in calls)


def test_payment_p1_amounts_reject_stale_cost_code_formula_schema() -> None:
    def fetchall(_query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
        return [
            {
                "project_id": "p1",
                "output_revision": 7,
                "values": {
                    "financial_authority_profile": "calculation_2_2_0_p1",
                    "financial_by_cost_code_schema_version": "stale-formula",
                    "financial_by_cost_code": [],
                },
            }
        ]

    assert _p1_financial_amounts(
        fetchall,
        org_id="local",
        project_ids=("p1",),
        dictionaries={},
    ) == (None, {}, {})


def test_payment_p1_amounts_preserve_l2_variance_and_hide_l3_variance() -> None:
    def fetchall(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
        normalized = " ".join(query.casefold().split())
        if "from cloud_cost_code_dict" in normalized:
            return [
                {"code": "03-00-0000", "description": "Concrete"},
                {"code": "03-10-0000", "description": "Concrete Labor"},
                {"code": "03-10-0010", "description": "Concrete Detail"},
            ]
        if "from cloud_project_master" in normalized:
            return [{"project_id": "p1", "project_name": "Alpha"}]
        if "from business_project_financial_current_read" in normalized:
            return [
                {
                    "project_id": "p1",
                    "output_revision": 7,
                    "values": {
                        "financial_authority_profile": "calculation_2_2_0_p1",
                        "financial_by_cost_code_schema_version": (
                            COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
                        ),
                        "summary_budget_amount": 100,
                        "summary_incurred_cost": 55,
                        "financial_by_cost_code": [
                            {
                                "cost_code": "03-00-0000",
                                "level": 1,
                                "own_budget_amount": 30,
                                "own_incurred_amount": 20,
                                "pending_amount": 45,
                                "budget_overrun": None,
                                "budget_surplus": 35,
                                "dynamic_amount": 65,
                            },
                            {
                                "cost_code": "03-10-0000",
                                "level": 2,
                                "own_budget_amount": 60,
                                "own_incurred_amount": 30,
                                "pending_amount": 30,
                                "budget_overrun": 999,
                                "budget_surplus": 888,
                                "dynamic_amount": 60,
                            },
                            {
                                "cost_code": "03-10-0010",
                                "level": 3,
                                "own_budget_amount": 10,
                                "own_incurred_amount": 5,
                                "pending_amount": None,
                                "budget_overrun": 777,
                                "budget_surplus": 666,
                                "dynamic_amount": 5,
                            },
                        ],
                    },
                }
            ]
        if (
            "from canonical_flow_cost_facts fact" in normalized
            or "from cloud_off_process_payments" in normalized
        ):
            return []
        raise AssertionError(normalized)

    payment = payment_widget_payload(fetchall, org_id="local", project_ids=("p1",))
    amounts = payment["amounts_by_project"]["p1"]

    assert amounts["03-00-0000"]["overrun_display"] is None
    assert amounts["03-00-0000"]["surplus_display"] == 35
    # The adapter preserves the authoritative L2 scope; it never recalculates it.
    assert amounts["03-10-0000"]["overrun_display"] == 999
    assert amounts["03-10-0000"]["surplus_display"] == 888
    assert amounts["03-10-0010"]["overrun_display"] is None
    assert amounts["03-10-0010"]["surplus_display"] is None
    assert amounts["03-00-0000"]["unincurred"] == 45
    assert amounts["03-00-0000"]["dynamic"] == 65
    assert amounts["03-10-0000"]["unincurred"] == 0
    assert amounts["03-10-0000"]["dynamic"] == 30
    assert amounts["03-10-0000"]["unincurred_display"] == 30
    assert amounts["03-10-0000"]["dynamic_display"] == 60
    assert amounts["03-10-0010"]["unincurred"] is None
    assert amounts["03-10-0010"]["incurred"] == 5
    assert amounts["03-10-0010"]["dynamic"] == 5
    assert amounts["03-10-0010"]["unincurred_display"] is None
    assert amounts["03-10-0010"]["dynamic_display"] == 5


@pytest.mark.parametrize(
    ("view_key", "native_row", "derived_field", "editable_field"),
    [
        (
            "off_process_cost",
            {
                "id": "off-1",
                "project_id": "project-1",
                "project_name": "Alpha",
                "cost_code": "01-100",
                "payee": "Vendor A",
                "amount": "125.50",
                "op_paid_amount": 25.0,
                "revision": 5,
            },
            "op_paid_amount",
            "op_amount",
        ),
    ],
)
def test_runtime_derived_display_amounts_are_visible_but_never_mutable(
    view_key: str,
    native_row: dict[str, Any],
    derived_field: str,
    editable_field: str,
) -> None:
    row = normalize_runtime_snapshot(view_key, {"rows": [native_row]})["rows"][0]

    assert row["values"][derived_field] == native_row[derived_field]
    assert derived_field not in row["editable_fields"]
    assert derived_field not in row["field_revisions"]
    assert derived_field not in row["field_mutations"]
    assert editable_field in row["editable_fields"]
    assert editable_field in row["field_revisions"]
    assert editable_field in row["field_mutations"]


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

    assert any(
        "insert into cloud_custom_cell_values" in query for query, _ in override_cursor.calls
    )
    contract_sql = " ".join(query for query, _ in contract_cursor.calls)
    assert "update cloud_contract_ledger set remark=%s" in contract_sql
    assert "insert into cloud_contract_ledger" not in contract_sql


def test_empty_metrics_require_the_same_disabled_financial_scope():
    from costflow.services.runtime_presentation import presentation_state
    from costflow.services.scope_status_summary import build_flow_only_status_summary

    scope = {"scope_key": "p1", "authorized_project_ids": ["p1"]}
    summary = build_flow_only_status_summary(
        **scope, view_key="metrics", flow_identity={**scope, "flow_projection_revision": "3", "flow_count": 19}
    )
    native = dict(project_id="p1", view_key="metrics", scope_status_summary=summary,
                  source_complete=True, empty_authority_verified=True)
    assert presentation_state(native, total_count=0, missing_requirements=()) == ("verified_empty", ())
    for change in ({"scope_status_summary": {}}, {"source_complete": False},
                   {"scope_status_summary": {**summary, "flow_count": 20}}, {"project_id": "p2"}):
        assert presentation_state({**native, **change}, total_count=0, missing_requirements=())[0] == "incomplete"

"""Source totals and parent/child budgets are facts, never balancing targets."""

from decimal import Decimal

import pytest

from business_api.financial_authority import calculate_p1_project_financial_facts
from costflow.services.project_budget_projection import (
    budget_rows_by_project_and_code,
    reconciled_budget_allocation,
)


def test_source_total_and_each_entered_parent_survive_disagreement():
    source = {"01-52-0000": 2000, "01-52-0019": 800,
              "26-08-0000": 3200, "26-08-0020": 4000}
    allocation = reconciled_budget_allocation(
        {code: [{"budget": amount}] for code, amount in source.items()},
        authoritative_total=6000,
    )
    assert allocation.authoritative_total == 6000
    assert allocation.amounts == source
    assert allocation.diagnostics["calculated_total"] == 4800
    assert allocation.diagnostics["difference"] == -1200
    assert [d["difference"] for d in allocation.diagnostics["parent_differences"]] == [-1200, 800]


def test_financial_projection_preserves_parent_and_child_including_zero():
    source = {"01-52-0000": Decimal("2000"), "01-52-0019": Decimal("800"),
              "26-08-0000": Decimal("3200"), "26-08-0020": Decimal("0")}
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("6000"), budget_by_code=source,
        incurred_by_code={}, paid_by_code={},
    )
    assert facts.budget == Decimal("6000")
    rows = {row["cost_code"]: row for row in facts.cost_codes}
    for code, value in source.items():
        assert rows[code]["source_budget_amount"] == float(value)
        assert rows[code]["budget_amount"] == float(value)
        assert rows[code]["has_source_budget"] is True
    assert sum(row["own_budget_amount"] for row in facts.cost_codes) == 5200


def test_outline_is_not_permission_to_replace_a_source_parent():
    version = {
        "project_id": "fixture", "budget_amount": 1200,
        "snapshot": {"values": [["Code", "Budget"], ["01-10-0000", 1200],
                                ["01-10-0010", 800]], "outline": [0, 1, 2]},
        "column_label_map": {"0": "cost_code", "1": "budget"},
        "recognized": {"1": {"cost_code": "01-10-0000"},
                       "2": {"cost_code": "01-10-0010"}},
    }
    rows = budget_rows_by_project_and_code([version])["fixture"]
    allocation = reconciled_budget_allocation(rows, authoritative_total=1200)
    assert allocation.amounts == {"01-10-0000": 1200, "01-10-0010": 800}
    assert allocation.authoritative_total == 1200
    assert allocation.diagnostics["parent_differences"][0]["difference"] == -400


def test_same_code_outline_keeps_parent_value_and_raw_breakdown():
    version = {
        "project_id": "fixture", "budget_amount": 1200,
        "snapshot": {"values": [["Code", "Budget"], ["01-10-0000", 1200],
                                ["01-10-0000", 800]], "outline": [0, 1, 2]},
        "column_label_map": {"0": "cost_code", "1": "budget"},
        "recognized": {"1": {"cost_code": "01-10-0000"},
                       "2": {"cost_code": "01-10-0000"}},
    }
    rows = budget_rows_by_project_and_code([version])["fixture"]
    allocation = reconciled_budget_allocation(rows, authoritative_total=1200)
    assert [row["budget"] for row in rows["01-10-0000"]] == [1200, 800]
    assert allocation.amounts == {"01-10-0000": 1200}


def test_uncoded_breakdown_cannot_add_to_or_replace_entered_parent():
    from costflow.services.project_budget_projection import code_budget_amount

    for parent in (1200, 0):
        rows = [{"budget": parent, "quantity": 1, "unit_price": parent},
                {"budget": 800, "is_breakdown": True}]
        assert code_budget_amount(rows) == parent
        assert rows[1]["budget"] == 800
        result = reconciled_budget_allocation({"01-10-0000": rows}, authoritative_total=parent)
        assert result.diagnostics["parent_differences"][0]["difference"] == 800 - parent


def test_indicator_parent_uses_source_amount_not_child_sum():
    from costflow.services.indicator_views import rollup_subject_amounts

    result = rollup_subject_amounts({
        "01-10-0000": {"budget": 1200, "has_budget": True},
        "01-10-0010": {"budget": 800, "has_budget": True},
    })
    assert result["01-10-0000"]["budget"] == 1200
    assert result["01-10-0010"]["budget"] == 800


def test_snapshot_freezes_source_total_and_values_without_summing_hierarchy():
    from costflow.services.cost_report_data import aggregate_by_l1
    from costflow.services.cost_snapshot import build_cost_snapshot, patch_snapshot_budget

    source = {
        "01-10-0000": {"budget": 1200, "has_budget": True, "override": "500"},
        "01-10-0010": {"budget": 800, "has_budget": True},
    }
    snap = build_cost_snapshot("fixture", "Fixture", source, source_budget_total=6000)
    assert snap["totals"]["budget"] == snap["source_budget_total"] == 6000
    by_code = {row["code"]: row for row in snap["codes"]}
    assert by_code["01-10-0000"]["budget"] == 1200
    assert by_code["01-10-0000"]["budget_display"] == 1200
    assert by_code["01-10-0010"]["budget"] == 800
    assert aggregate_by_l1(snap)["01-00-0000"]["budget"] == 1200
    patched = patch_snapshot_budget(snap, source, source_budget_total=7000)
    assert patched["totals"]["budget"] == 7000
    assert snap["totals"]["budget"] == 6000
    assert next(row for row in patched["codes"] if row["code"] == "01-10-0000")["pending_override"] == 500


def test_historical_snapshots_are_not_rewritten_by_new_budget_policy():
    from copy import deepcopy

    from costflow.services.cost_snapshot import upgrade_snapshot_in_place

    for schema in (4, 5):
        snap = {"schema": schema, "codes": [{"code": "01-10-0000", "budget": 800}],
                "totals": {"budget": 800}}
        original = deepcopy(snap)
        assert upgrade_snapshot_in_place(snap) == original


def test_widget_uses_source_summary_and_keeps_detail_difference_separate():
    from business_api.widget_projections import project_budget_widget_payload

    payload = project_budget_widget_payload({
        "project_id": "fixture", "versions": [{"version_id": "v1", "is_current": 1,
                                                  "budget_amount": 6000}],
        "financial_contract": {"metrics": {"budget_amount": 6000}, "warnings": [{
            "code": "budget.declared_total_mismatch", "project_id": "fixture",
            "calculated_detail_total": 4800, "difference": -1200,
        }]},
    })
    assert payload["summary"]["budget_amount"] == 6000
    assert payload["summary"]["budget_total_difference"] == -1200
    assert payload["current_version"]["authoritative_budget_amount"] == 6000
    assert payload["current_version"]["calculated_detail_budget_amount"] == 4800


def test_retired_widget_version_is_history_and_cannot_replace_current_contract():
    from business_api.widget_projections import project_budget_widget_payload

    payload = project_budget_widget_payload({
        "project_id": "fixture", "versions": [{"version_id": "old", "is_current": 0,
                                                  "budget_amount": 100}],
        "financial_contract": {"metrics": {"budget_amount": 0}},
    })
    assert payload["summary"]["budget_amount"] == 0
    assert payload["current_version"] is None
    assert payload["current_versions"] == []
    assert len(payload["versions"]) == 1


def test_pre_v4_historical_normalization_keeps_its_former_budget_policy():
    from costflow.services.cost_snapshot import upgrade_snapshot_in_place

    snap = {"schema": 3, "codes": [
        {"code": "01-10-0000", "budget": 1200, "has_budget": True},
        {"code": "01-10-0010", "budget": 800, "has_budget": True}],
        "totals": {"budget": 800}}
    upgraded = upgrade_snapshot_in_place(snap)
    assert upgraded["totals"]["budget"] == 800
    assert upgraded["schema"] == 5
    assert upgraded["codes"][1]["budget_display"] == 800


def test_report_reader_uses_project_source_summary_without_adding_parent_and_child():
    from business_api.semantic_view_surface import _canonical_cost_report_snapshot

    report = _canonical_cost_report_snapshot({
        "project_id": "fixture", "budget_version_id": "v1",
        "snapshot_json": {"project_rollup": {
            "summary_budget_amount": 6000,
            "financial_by_cost_code": [{"own_budget_amount": 1200}, {"own_budget_amount": 800}],
        }},
    })
    assert Decimal(report["totals"]["budget"]) == Decimal("6000")


def test_formal_payment_reader_separates_source_display_from_additive_contribution():
    from costflow.services.payment_timeline import MonthlyPaymentTimeline
    from costflow.services.project_fact_payment import payment_financial_values
    from costflow.services.project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
    from costflow.views.payment_view import build_payment_rows

    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("6000"),
        budget_by_code={"01-10-0000": Decimal("1200"), "01-10-0010": Decimal("800")},
        incurred_by_code={}, paid_by_code={},
    )
    values = {"financial_authority_profile": "calculation_2_2_0_p1",
              "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
              "financial_by_cost_code": list(facts.cost_codes), "summary_budget_amount": 6000}
    amounts, totals, _ = payment_financial_values(
        [{"project_id": "fixture", "values": values}], project_ids=("fixture",), dictionaries={},
    )
    assert totals["fixture"] == 6000
    assert amounts["fixture"]["01-10-0000"]["budget_display"] == 1200
    assert amounts["fixture"]["01-10-0010"]["budget_display"] == 800
    assert amounts["fixture"]["01-10-0010"]["budget"] == 0
    assert amounts["fixture"]["01-10-0010"]["source_budget_amount"] == 800
    assert amounts["fixture"]["01-10-0010"]["has_budget_display"] is True
    displayed = build_payment_rows(
        MonthlyPaymentTimeline(project_id="fixture", months=[], by_code={}, code_total={}),
        amounts_by_code=amounts["fixture"], budget_total=totals["fixture"],
        all_codes=list(amounts["fixture"]), language="en",
    )
    child = next(row for row in displayed if row.row_id == "pay-fixture-01-10-0010")
    assert child.cells["pay_budget"] == "800.00"
    values["financial_by_cost_code_schema_version"] = "costflow.project_cost_code_financial_fact.v12"
    assert payment_financial_values(
        [{"project_id": "fixture", "values": values}], project_ids=("fixture",), dictionaries={},
    ) == (None, {}, {})


def test_current_financial_contract_rejects_old_budget_policy():
    from costflow.services.financial_contract import (
        FinancialConsistencyError,
        build_financial_contract,
    )

    with pytest.raises(FinancialConsistencyError, match="obsolete budget policy"):
        build_financial_contract([{"project_id": "fixture", "output_revision": 1, "values": {
            "financial_by_cost_code_schema_version": "costflow.project_cost_code_financial_fact.v12",
        }}], scope_key="fixture")


def test_report_capture_rejects_old_budget_policy_before_writing(monkeypatch):
    import asyncio

    from business_api import authority_jobs

    async def noop(*args, **kwargs):
        return 1

    monkeypatch.setattr(authority_jobs, "checkpoint_job", noop)
    monkeypatch.setattr(authority_jobs, "_next_projection_revision", noop)

    class Cursor:
        def __init__(self):
            self.calls = []
            self.reads = iter([None, {"output_revision": 1, "values": {
                "financial_authority_profile": "calculation_2_2_0_p1",
                "financial_by_cost_code_schema_version": "costflow.project_cost_code_financial_fact.v12",
            }}])

        async def execute(self, sql, params):
            self.calls.append(sql)

        async def fetchone(self):
            return next(self.reads)

    cursor = Cursor()
    with pytest.raises(ValueError, match="must be rebuilt before report capture"):
        asyncio.run(authority_jobs.capture_cost_report_snapshot(
            cursor, {"job_id": "fixture-job", "project_ids": ["fixture"]},
        ))
    assert all("insert into cloud_cost_snapshots" not in sql.lower() for sql in cursor.calls)


def test_desktop_subject_display_preserves_source_parent():
    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.views.presenter import _build_cost_code_view, subject_amounts_by_code

    index = CostCodeIndex([CostCodeEntry(code=code, description=code, level=level)
                           for code, level in [("01-00-0000", 1), ("01-10-0000", 2),
                                               ("01-10-0010", 3)]])
    source = {"01-10-0000": [{"budget": 1200}], "01-10-0010": [{"budget": 800}]}
    amounts = subject_amounts_by_code([], index, {}, source, {})
    assert amounts["01-10-0000"]["budget"] == 1200
    assert amounts["01-10-0000"]["budget_display"] == 1200
    rows = _build_cost_code_view([], index, {}, {}, {}, project_budgets_by_code=source)
    parent = next(row for row in rows if row.row_id == "cc-01-10-0000")
    assert parent.cells["bg_amount"] == "1,200.00"


def test_diagnostics_text_color_and_navigation_do_not_change_source_values(qapp):
    from PyQt6.QtWidgets import QLabel

    from costflow.views.budget_diagnostics import BudgetDiagnosticsDialog

    allocation = reconciled_budget_allocation({
        "01-10-0000": [{"budget": 1200, "row_index": 1}],
        "01-10-0010": [{"budget": 800, "row_index": 2}],
    }, authoritative_total=6000)
    dialog = BudgetDiagnosticsDialog(allocation.diagnostics)
    dialog.show()
    qapp.processEvents()
    assert "6,000.00" in dialog.findChild(QLabel).text()
    assert "#b3261e" in dialog.findChild(QLabel).styleSheet()
    parent = dialog.tree.topLevelItem(0).child(0)
    assert parent.text(1) == "1,200.00"
    assert parent.text(3) == "-400.00"
    assert parent.foreground(3).color().name() == "#b3261e"
    assert allocation.amounts["01-10-0000"] == 1200
    dialog.close()

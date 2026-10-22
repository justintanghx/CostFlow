"""Only L1/L2 forecast and variance are active; L3 history is inert."""

from copy import deepcopy
from decimal import Decimal

from business_api.financial_authority import calculate_p1_project_financial_facts
from costflow.cost_rollup import three_cols_by_level


def test_only_first_two_levels_compute_and_third_level_override_is_inert():
    incurred = {"01-00-0000": 400, "01-10-0000": 400, "01-10-0010": 400}
    budget = {"01-00-0000": 1000, "01-10-0000": 1000, "01-10-0010": 1000}
    result = three_cols_by_level(incurred, budget, unincurred_override_by_code={
        "01-10-0010": "99999", "01-10-0000": "700",
    })
    assert result["01-10-0010"] == (None, None, None, 400)
    assert result["01-10-0000"] == (700, 100, None, 1100)
    assert result["01-00-0000"] == (700, 100, None, 1100)
    automatic = three_cols_by_level(incurred, budget, unincurred_override_by_code={
        "01-10-0010": "99999",
    })
    assert automatic["01-00-0000"] == automatic["01-10-0000"] == (600, None, None, 1000)


def test_server_facts_publish_blank_L3_and_L2_variances_without_double_count():
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("1000"),
        budget_by_code={"01-10-0000": Decimal("1000"), "01-10-0010": Decimal("1000")},
        incurred_by_code={"01-10-0010": Decimal("1200")}, paid_by_code={},
    )
    rows = {row["cost_code"]: row for row in facts.cost_codes}
    child = rows["01-10-0010"]
    assert (child["pending_amount"], child["budget_overrun"], child["budget_surplus"]) == (None, None, None)
    assert rows["01-10-0000"]["budget_overrun"] == 200
    assert rows["01-00-0000"]["budget_overrun"] == 200
    assert facts.overrun == Decimal("200")
    assert child["budget_amount"] == 1000
    assert child["incurred_amount"] == 1200


def test_current_report_and_frozen_history_have_distinct_level_policies():
    from costflow.services.cost_report_data import code_hierarchy_rows
    from costflow.services.cost_snapshot import build_cost_snapshot, upgrade_snapshot_in_place

    snapshot = build_cost_snapshot("P1", "Fixture", {
        "01-10-0000": {"budget": 1000, "has_budget": True, "override": "700"},
        "01-10-0010": {"budget": 1000, "has_budget": True, "incurred": 400, "override": "99999"},
    })
    assert snapshot["schema"] == 7
    codes = {row["code"]: row for row in snapshot["codes"]}
    assert [codes["01-10-0010"][k] for k in ("unincurred", "overrun", "surplus")] == [None] * 3
    assert codes["01-10-0010"]["budget"] == 1000
    assert codes["01-10-0010"]["incurred"] == 400
    assert codes["01-10-0000"]["overrun"] == 100
    assert snapshot["totals"]["unincurred"] == 700
    assert snapshot["totals"]["overrun"] == 100
    report = {row["code"]: row for row in code_hierarchy_rows(snapshot)}
    assert report["01-10-0000"]["overrun"] == 100
    assert report["01-10-0010"]["overrun"] is None
    assert report["01-10-0010"]["surplus"] is None
    for schema in (4, 5, 6):
        historical = {"schema": schema, "codes": [{"code": "01-10-0010", "unincurred": 123}], "totals": {}}
        original = deepcopy(historical)
        assert upgrade_snapshot_in_place(historical) == original
    legacy = {"schema": 3, "codes": [{"code": "01-10-0010", "budget": 100,
               "has_budget": True, "incurred": 130}], "totals": {}}
    normalized = upgrade_snapshot_in_place(legacy)
    by_code = {row["code"]: row for row in normalized["codes"]}
    assert by_code["01-10-0000"]["overrun"] is None
    assert by_code["01-00-0000"]["overrun"] == 30


def test_server_override_rebuild_ignores_l3_without_mutating_history():
    from business_api.project_rollup_jobs import _apply_p1_cost_code_overrides

    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("1000"),
        budget_by_code={"01-10-0010": Decimal("1000")},
        incurred_by_code={"01-10-0010": Decimal("400")}, paid_by_code={},
    )
    overrides = {"01-10-0010": {"unincurred": {"value": "99999", "id": "old-L3", "revision": 1}},
                 "01-10-0000": {"unincurred": {"value": "700", "id": "current-L2", "revision": 2}}}
    original = deepcopy(overrides)
    updated = _apply_p1_cost_code_overrides(facts, overrides, parent_codes=set())
    assert overrides == original
    rows = {row["cost_code"]: row for row in updated.cost_codes}
    assert rows["01-10-0010"]["pending_override_value"] is None
    assert rows["01-10-0010"]["pending_amount"] is None
    assert rows["01-10-0000"]["pending_amount"] == 700
    assert updated.pending == Decimal("700")
    assert updated.overrun == Decimal("100")


def test_legacy_settings_l3_history_is_migrated_but_not_activated(tmp_path):
    from costflow.db import open_db
    from costflow.services.cost_code_override_service import CostCodeOverrideService

    db = open_db(str(tmp_path / "inactive-legacy.db"))
    try:
        service = CostCodeOverrideService(db)
        assert service.snapshot_overrides_for_project("P1", legacy_analysis_overrides={
            "cc-01-10-0010": {"subject_unincurred_dynamic_cost": "99999"},
            "cc-01-10-0000": {"subject_unincurred_dynamic_cost": "700"},
        }) == {"cc-01-10-0000": {"subject_unincurred_dynamic_cost": "700"}}
        assert service.dao.get("local", "P1", "01-10-0010", "unincurred")["override_value"] == "99999"
    finally:
        db.close()


def test_payment_display_and_excel_export_keep_l3_blank(qapp, tmp_path):
    from openpyxl import load_workbook

    from costflow.services.excel_workbook_export import export_views
    from costflow.services.payment_timeline import MonthlyPaymentTimeline
    from costflow.services.project_fact_payment import payment_financial_values
    from costflow.services.project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
    from costflow.views.grid import Grid
    from costflow.views.grid_columns import ViewMode
    from costflow.views.payment_view import build_payment_columns, build_payment_rows

    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("1000"), budget_by_code={"01-10-0010": Decimal("1000")},
        incurred_by_code={"01-10-0010": Decimal("1200")}, paid_by_code={},
    )
    values = {"financial_authority_profile": "calculation_2_2_0_p1",
              "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
              "financial_by_cost_code": list(facts.cost_codes), "summary_budget_amount": 1000,
              "summary_incurred_cost": 1200}
    amounts, _, _ = payment_financial_values(
        [{"project_id": "P1", "values": values}], project_ids=("P1",), dictionaries={})
    child = amounts["P1"]["01-10-0010"]
    assert [child[key] for key in ("unincurred", "unincurred_display", "overrun_display", "surplus_display")] == [None] * 4
    rows = build_payment_rows(MonthlyPaymentTimeline(project_id="P1", months=[], by_code={}, code_total={}),
                              amounts_by_code=amounts["P1"], all_codes=list(amounts["P1"]), language="en")
    by_id = {row.row_id: row for row in rows}
    assert by_id["pay-P1-01-10-0000"].cells["pay_overrun"] == "200.00"
    assert by_id["pay-P1-01-10-0010"].cells["pay_overrun"] == ""
    assert rows[-1].cells["pay_overrun"] == "200.00"
    grid = Grid()
    try:
        grid.set_view_mode(ViewMode.PAYMENT)
        grid.set_matrix_columns(build_payment_columns([], language="en"))
        grid.set_rows(rows)
        sheet = grid.export_snapshot("Payment", language="en")
        output = tmp_path / "levels.xlsx"
        export_views([sheet], str(output))
        workbook = load_workbook(output)
        ws = workbook.active
        col = next(i + 1 for i, column in enumerate(sheet.columns) if column.key == "pay_overrun")
        row_index = next(i + 2 for i, row in enumerate(rows) if row.row_id == "pay-P1-01-10-0010")
        assert ws.cell(row_index, col).value is None
        workbook.close()
    finally:
        grid.deleteLater()


def test_single_project_ui_only_enables_l1_l2_pending(qapp):
    from costflow.app.main_window import MainWindow
    from costflow.views.grid_columns import GridRow, ViewMode

    window = MainWindow.__new__(MainWindow)
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_active_scope_single_project_id = lambda: "P1"
    rows = [GridRow("cc-" + code, -1, 0, is_group=True, raw_cells={"cc_code": code})
            for code in ("01-00-0000", "01-10-0000", "01-10-0010")]
    window._v2_apply_cost_code_pending_edit_scope(rows)
    key = "subject_unincurred_dynamic_cost"
    assert all(key in row.editable_override for row in rows[:2])
    assert key in rows[2].readonly_override
    assert not window._v2_cost_code_override_edit_allowed("cc-01-10-0010", key)

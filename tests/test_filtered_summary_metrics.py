from types import SimpleNamespace

import pytest

from business_api.financial_consistency import build_financial_contract
from costflow.app.controllers.cloud_authority import _budget_allocation_warning_message
from costflow.services.cloud_financial_display import build_cloud_financial_display
from costflow.views.grid import GridRow


@pytest.mark.parametrize("selected", [[], [0], [0, 1]])
def test_summary_cards_bind_to_the_same_visible_projects_as_footer(selected):
    projects = [{"project_id": f"p{i}", "output_revision": 7, "values": {
        "summary_budget_amount": 1000.25 * (i + 1), "summary_dynamic_cost": 300.12 * (i + 1),
        "summary_incurred_cost": 200, "summary_pending_cost": 100.12,
        "summary_remaining_payment": 250, "summary_budget_overrun": 0,
        "summary_budget_surplus": 700.13}} for i in range(2)]
    rows = [GridRow(row_id=p["project_id"], record_id=-1, level=0,
                    raw_cells={"project_id": p["project_id"], **p["values"]}) for p in projects]
    display = build_cloud_financial_display(
        rows=[rows[i] for i in selected], columns=[SimpleNamespace(key="summary_dynamic_cost", is_amount=True)],
        view_key="cost_summary", scope_key="org", snapshot_revision="7",
        financial_contract=build_financial_contract(projects, scope_key="org"))
    expected = round(sum(projects[i]["values"]["summary_dynamic_cost"] for i in selected), 2)
    assert display.project_count == len(selected)
    assert display.project_metrics["dynamic_cost"] == expected
    assert display.footer_raw_cells["summary_dynamic_cost"] == expected
    assert display.project_metrics["budget_amount"] == sum(projects[i]["values"]["summary_budget_amount"] for i in selected)


@pytest.mark.parametrize("view", ["flow", "cost_code", "cost_summary", "project_budget"])
def test_budget_warning_only_renders_in_budget_view(view):
    display = SimpleNamespace(view_key=view, budget_warnings=({"source_declared_total": 1000,
        "calculated_detail_total": 1200, "difference": 200},))
    assert bool(_budget_allocation_warning_message(display)) == (view == "project_budget")

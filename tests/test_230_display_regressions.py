"""The reported 2.3.0 menu and cloud summary paths, including painted cells."""

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest

from costflow.services.cost_summary_detail import build_cost_summary_detail
from costflow.views.grid_columns import ViewMode


@pytest.mark.parametrize("surface", ["code", "footer"])
def test_cloud_summary_detail_actual_grid_has_dictionary_label_and_area_totals(
    loaded_window, qapp, surface
):
    from tests.test_cloud_view_authority import (
        _Envelope,
        _hash,
        _Manifest,
        _payload,
        _row,
        _Runtime,
        _Scope,
        _wait_until,
    )

    scope = _Scope("acct", "org", "project", "cost_summary_detail")
    values = build_cost_summary_detail({
        "project_financial_rows": [{"values": {"summary_budget_amount": 400, "summary_dynamic_cost": 460}}],
        "entries": {"01": {"level": 1, "description": "General Requirements"},
                    "02": {"level": 1, "description": "Site Construction"}},
        "facts": {"01": {"budget_amount": 100, "dynamic_amount": 120},
                  "02": {"budget_amount": 300, "dynamic_amount": 340}},
    }, {"main_living_area": 80, "adu_living_area": 20, "main_garage_area": 25})
    payload = _payload(scope, rows=[_row(row["row_key"], values=row["values"]) for row in values])
    runtime = _Runtime({scope.view_key: _Envelope(_Manifest(scope, "detail:1", _hash(payload), 7), payload)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY_DETAIL)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    grid = window._v2_dyn_grid
    model = grid.grid_model() if surface == "code" else grid._footer_model
    assert model.rowCount() > 0
    fields = {column.key: index for index, column in enumerate(model.columns())}
    expected = {"csd_code": "01 General Requirements"} if surface == "code" else {
        "csd_rate": "15.00%", "csd_building_budget": "3.20", "csd_building_cost": "3.68",
        "csd_building_difference": "0.48", "csd_living_budget": "4.00",
        "csd_living_cost": "4.60", "csd_living_difference": "0.60",
    }
    for key, text in expected.items():
        assert model.data(model.index(0, fields[key]), Qt.ItemDataRole.DisplayRole) == text
    exported = grid.export_snapshot()
    export_fields = {column.key: index for index, column in enumerate(exported.columns)}
    export_row = exported.rows[0 if surface == "code" else -1]
    for key, text in expected.items():
        assert export_row[export_fields[key]].value == text
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers))


def test_top_download_opens_controls_and_tools_only_opens_combination_filter(loaded_window, qapp):
    window = loaded_window
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    window.show()
    window.controls_container.hide()
    button = window.menuWidget()._menu_buttons[-1]
    QTimer.singleShot(100, button.menu().close)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert window.controls_container.isVisible()
    assert window._v2_ribbon.pages.currentWidget() is window.download_tab
    assert not window._v2_ribbon._collapsed
    assert window._v2_dyn_grid.grid_model().download_selection.enabled
    tools = window.menuWidget()._menu_buttons[2].menu()
    action = next(action for action in tools.actions()
                  if action.property("costflow_action_id") == "panels.combined.toggle")
    assert "下载" not in action.text() and "download" not in action.text().lower()
    action.trigger()
    qapp.processEvents()
    assert window._v2_ribbon.pages.currentWidget() is window.combo_tab
    assert window.combo_tab.isVisible()

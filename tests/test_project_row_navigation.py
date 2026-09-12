from types import SimpleNamespace

import pytest

from costflow.app.controllers.navigation import NavigationMixin
from costflow.app.main_window import MainWindow


@pytest.mark.parametrize("cold_catalog", [False, True])
def test_project_double_click_commits_view_and_secondary_selection(loaded_window, qapp, cold_catalog):
    from costflow.views.grid_columns import GridRow, ViewMode
    from tests.test_cloud_view_authority import (
        _Envelope,
        _envelope,
        _hash,
        _Manifest,
        _payload,
        _row,
        _Runtime,
        _Scope,
        _wait_until,
    )

    window = loaded_window
    scope = _Scope("acct", "org", "P1", "cost_code")
    catalog_scope = _Scope("acct", "org", "__org__", "project_info")
    payload = _payload(catalog_scope, rows=[_row("project:P1", entity_type="project_profile",
        entity_id="P1", values={"project_info_project_id": "P1",
        "project_info_project_name": "Project One", "project_info_project_type": "SFH",
        "project_info_cost_owner": "Owner"})], presentation={"metadata": {"project_ids": ["P1"]}})
    runtime = _Runtime({"cost_code": _envelope(scope), "project_info": _Envelope(
        _Manifest(catalog_scope, "catalog:r1", _hash(payload), 8), payload)})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org",
        project_id="__org__", scope_factory=_Scope)
    if not cold_catalog:
        window._nav_cloud_project_catalog = {"P1": {"project_name": "Project One",
            "project_type": "SFH", "cost_owner": "Owner"}}
        window._nav_cloud_project_catalog_revision = "catalog:r1"
    window._v2_view_mode = ViewMode.COST_SUMMARY
    grid = window._v2_dyn_grid
    grid.set_rows([GridRow(row_id="P1", record_id=1, level=0,
        cells={"summary_project_name": "Project One"},
        raw_cells={"project_id": "P1", "summary_project_name": "Project One"})])
    window._v2_on_row_double_clicked("P1", "summary_project_name", grid=grid)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_view_mode == ViewMode.COST_CODE
    assert window._v2_cloud_project_id == "P1"
    assert window._nav_active_cascade["secondary_key"] == "P1"
    assert window._nav_active_cascade["branch"] == ("project_type", "SFH")
    assert window._nav_active_cascade["view_mode"] == "cost_code"


def test_cloud_metrics_picker_uses_catalog_without_local_sql(loaded_window, monkeypatch):
    window = loaded_window
    monkeypatch.setattr(window, "_nav_cloud_authority_active", lambda: True)
    window._nav_cloud_project_catalog_revision = "catalog:r1"
    window._nav_cloud_project_catalog = {
        "A": {"project_name": "A", "project_type": "SFH", "cost_owner": "Owner"},
        "B": {"project_name": "B", "project_type": "ADU", "cost_owner": "Owner"}}
    candidates, loads = [], []
    monkeypatch.setattr(window, "_v2_metrics_checklist_dialog",
        lambda title, choices: candidates.extend(choices) or ["SFH"])
    monkeypatch.setattr(window, "_v2_load_metrics_view", lambda: loads.append(True))
    window._v2_pick_metrics_scope("project_type", "Type")
    assert candidates == [("ADU", "ADU"), ("SFH", "SFH")]
    assert window._v2_metrics_scope_pids == {"A"}
    assert loads == [True]


def test_cloud_project_uuid_double_click_uses_main_window_scope():
    calls = []
    grid = object()
    project_id = "b8e63ce7-0036-490e-9ce0-f418239f1874"

    class Window(NavigationMixin):
        _v2_dyn_grid = grid

        def _v2_cloud_authority_active(self):
            return True

        def _v2_grid_row_values_for_context(self, row_id, *, grid):
            assert row_id == project_id and grid is self._v2_dyn_grid
            return {"project_id": project_id, "summary_project_name": "Project A"}

        def _nav_narrow_view_chosen(self, mode, sub_mode):
            calls.append((self._nav_pending_scope, self._nav_narrow_label, mode, sub_mode))

    window = Window()
    window.lbl_table_hint = SimpleNamespace(setText=lambda text: calls.append(text))
    MainWindow._v2_on_row_double_clicked(window, project_id, "summary_project_name", grid=grid)
    scope, name, mode, sub_mode = calls[0]
    assert scope.scope_type == "project_id" and scope.keys() == (project_id,)
    assert (name, mode, sub_mode) == ("Project A", "cost_code", "")

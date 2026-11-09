from types import SimpleNamespace

import pytest

from costflow.app.controllers.navigation import NavigationMixin
from costflow.app.main_window import MainWindow


@pytest.mark.parametrize("display_number", ["", "105"] )
@pytest.mark.parametrize("cold_catalog", [False, True])
@pytest.mark.parametrize("collapsed", [False, True])
def test_project_double_click_commits_view_and_secondary_selection(loaded_window, qapp, cold_catalog, collapsed, display_number):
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
        entity_id="P1", values={"project_uid": "P1", "project_info_project_id": "P1",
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
    window._v2_sidebar.set_collapsed(collapsed)
    grid = window._v2_dyn_grid
    grid.set_rows([GridRow(row_id="P1", record_id=1, level=0,
        cells={"summary_project_name": "Project One", "summary_project_id": display_number},
        raw_cells={"summary_project_id": "P1", "summary_project_name": "Project One"})])
    window._v2_on_row_double_clicked("P1", "summary_project_name", grid=grid)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_view_mode == ViewMode.COST_CODE
    assert window._v2_cloud_project_id == "P1"
    assert window._nav_active_cascade["secondary_key"] == "P1"
    assert window._nav_active_cascade["branch"] == ("project_type", "SFH")
    assert window._nav_active_cascade["view_mode"] == "cost_code"
    assert window._v2_sidebar._active_key == "project_type"
    assert any(button.property("scopeKey") == "SFH" and button.property("active") == "true"
               for button in window._v2_sidebar._scope_btns["project_type"])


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


def test_failed_project_read_does_not_save_successful_cascade(loaded_window, qapp):
    from costflow.views.grid_columns import GridRow, ViewMode
    from tests.test_cloud_view_authority import _Runtime, _Scope, _wait_until

    window = loaded_window
    class Unavailable(_Runtime):
        def load_authoritative_snapshot(self, scope):
            raise RuntimeError("project read unavailable")
    window._v2_configure_cloud_runtime(Unavailable({}), account_id="acct", org_id="org",
        project_id="__org__", scope_factory=_Scope)
    window._nav_cloud_project_catalog_revision = "catalog:r1"
    window._nav_cloud_project_catalog = {"P1": {"project_name": "One", "project_type": "SFH", "cost_owner": "Ann"}}
    window._v2_view_mode = ViewMode.COST_SUMMARY
    grid = window._v2_dyn_grid
    grid.set_rows([GridRow(row_id="P1", record_id=1, level=0,
        cells={"summary_project_name": "One"}, raw_cells={"project_id": "P1", "summary_project_name": "One"})])
    window._v2_on_row_double_clicked("P1", "summary_project_name", grid=grid)
    assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_snapshot_state_descriptor", {}).get("state") == "semantic_error")
    assert window._v2_cloud_snapshot is None
    assert not window._nav_active_cascade, "a failed data read must not record a successful navigation"


@pytest.mark.parametrize("blocked_view", ["project_info", "cost_code"])
def test_rapid_navigation_rejects_old_catalog_or_project_response(loaded_window, qapp, monkeypatch, blocked_view):
    import threading

    from costflow.services.runtime_presentation import (
        COST_CODE_BUDGET_SPAN_FIELDS,
        COST_CODE_FOOTER_FIELDS,
        COST_CODE_SHARED_COLUMNS,
    )
    from costflow.views.grid_columns import GridRow, ViewMode
    from tests.test_cloud_view_authority import (
        _Envelope,
        _hash,
        _Manifest,
        _payload,
        _row,
        _wait_until,
    )
    from tests.test_metrics_cloud_scope import configure

    w = loaded_window
    runtime = configure(w)
    # Seeded catalog represents a verified directory for this exact session.
    w._v2_cloud_project_owner_context = (
        w._v2_cloud_account_id, w._v2_cloud_org_id, w._v2_cloud_transport_epoch,
    )
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    read = runtime.load_authoritative_snapshot
    def load(scope):
        if scope.view_key == blocked_view and (blocked_view == "project_info" or scope.project_id == "A"):
            started.set()
            assert release.wait(5)
            finished.set()
        if scope.view_key == "cost_code":
            payload = _payload(scope, rows=[_row("cost:" + scope.project_id, values={"row_kind": "header", "is_group": True, "cc_code": "01-00-0000", "cost_code_level": 1, "marker": scope.project_id, "merge_group": "scope:01-00-0000", "shared_columns": sorted(COST_CODE_SHARED_COLUMNS), "span_overrides": {k: "budget" for k in COST_CODE_BUDGET_SPAN_FIELDS}, "footer_own": {k: 0 for k in COST_CODE_FOOTER_FIELDS}})])
            return _Envelope(_Manifest(scope, "cost:" + scope.project_id, _hash(payload), 7), payload)
        return read(scope)
    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load)
    if blocked_view == "project_info":
        w._nav_cloud_project_catalog_revision = ""
        w._nav_cloud_project_catalog = {}
    w._v2_view_mode = ViewMode.COST_SUMMARY
    grid = w._v2_dyn_grid
    grid.set_rows([GridRow(row_id=pid,record_id=i,level=0,cells={"summary_project_name":pid},
        raw_cells={"project_id":pid,"summary_project_name":pid}) for i,pid in enumerate(("A","C"))])
    w._v2_on_row_double_clicked("A","summary_project_name",grid=grid)
    assert _wait_until(qapp,started.is_set)
    assert not w._nav_active_cascade
    try:
        if blocked_view == "project_info":
            w._v2_on_row_double_clicked("C","summary_project_name",grid=grid)
        else:
            w._v2_second_sidebar.projectSelected.emit("C")
            w._v2_narrow_menu.viewChosen.emit("cost_code", "")
    finally:
        release.set()
    assert _wait_until(qapp,lambda:w._v2_cloud_snapshot is not None and w._v2_cloud_snapshot.scope.project_id=="C")
    assert _wait_until(qapp,finished.is_set)
    assert _wait_until(qapp,lambda:not any(worker.isRunning() for worker in w._v2_cloud_workers))
    qapp.processEvents()
    assert w._nav_active_cascade["secondary_key"]=="C"
    assert w._v2_cloud_project_id=="C"
    assert w._v2_cloud_snapshot.rows[0]["values"]["marker"]=="C"


def test_current_project_removed_from_catalog_cannot_restore_old_cascade(loaded_window,qapp,monkeypatch):
    from costflow.services.scoped_views import Scope
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_view_authority import _envelope, _wait_until
    from tests.test_metrics_cloud_scope import CATALOG, configure
    w=loaded_window
    runtime=configure(w)
    read=runtime.load_authoritative_snapshot
    monkeypatch.setattr(runtime,"load_authoritative_snapshot",lambda scope:
        _envelope(scope) if scope.view_key=="cost_code" else read(scope))
    w._nav_pending_scope=Scope("project_id","A")
    w._nav_narrow_label="Alpha"
    w._nav_narrow_view_chosen("cost_code","")
    assert _wait_until(qapp,lambda:w._v2_cloud_snapshot is not None)
    assert w._nav_active_cascade["secondary_key"]=="A"
    runtime.catalog={"C":CATALOG["C"]}
    assert w._v2_request_navigation_project_catalog(force=True)
    assert _wait_until(qapp,lambda:set(w._nav_cloud_project_catalog)=={"C"})
    assert w._v2_cloud_snapshot is None
    assert w._v2_cloud_project_id==""
    assert not w._nav_active_cascade
    w._v2_sidebar.set_collapsed(False)
    assert w._v2_view_mode==ViewMode.COST_CODE
    assert not w._v2_dyn_grid.grid_model().rows()

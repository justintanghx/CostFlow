"""Real metrics button and all three cloud tables use the selected scope."""
from decimal import Decimal

import pytest
from PyQt6.QtWidgets import QMenu

from business_api.analysis_projections import exact_metrics_widget_payload
from costflow.views.grid_columns import ViewMode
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

CATALOG = {
    "A": {"project_name": "Alpha", "project_type": "SFH", "cost_owner": "Ann"},
    "B": {"project_name": "Beta", "project_type": "ADU", "cost_owner": "Ben"},
    "C": {"project_name": "Gamma", "project_type": "SFH", "cost_owner": "Ben"},
}


def metric_payload(scope):
    ids = scope.project_ids or tuple(CATALOG)
    info = {"rows": [{"values": {"project_id": pid, "project_type": CATALOG[pid]["project_type"],
        "project_cost_owner": CATALOG[pid]["cost_owner"], "building_area": 10, "living_area": 5}}
        for pid in ids]}
    payment = {"project_names": {pid: CATALOG[pid]["project_name"] for pid in ids},
        "all_codes": ["01-01-0010"], "desc_by_code": {"01-01-0010": "Labor"},
        "amounts_by_project": {pid: {"01-01-0010": {"budget": 100, "dynamic": 80}} for pid in ids}}
    contracts = [{"id": "shared", "contract_name": "Shared", "contract_amount": 180, "award_status": "中标",
        "contract_project_id": "A", "line_id": pid, "line_project_id": pid,
        "scope_cost_code": "01-01-0010", "split_amount": 60} for pid in ids]
    widget = exact_metrics_widget_payload(lambda *_: contracts, org_id="org", project_ids=ids,
                                         project_info=info, payment=payment)
    return _payload(scope, rows=[], presentation={"metadata": {"project_ids": list(ids)}, "widget_payload": widget})


class MetricsRuntime(_Runtime):
    def __init__(self):
        super().__init__({})

    def load_authoritative_snapshot(self, scope):
        self.scopes.append(scope)
        if scope.view_key == "project_info":
            catalog = getattr(self, "catalog", CATALOG)
            payload = _payload(scope, rows=[_row("project:" + pid, entity_type="project_profile", entity_id=pid,
                values={"project_uid": pid, "project_info_project_id": pid, "project_info_project_name": item["project_name"],
                "project_info_project_type": item["project_type"], "project_info_cost_owner": item["cost_owner"]})
                for pid, item in catalog.items()], presentation={"metadata": {"project_ids": list(catalog)}})
        elif scope.view_key == "metrics":
            payload = metric_payload(scope)
        else:
            raise RuntimeError("No fixture for auxiliary read")
        return _Envelope(_Manifest(scope, "metrics:" + repr(scope.project_ids), _hash(payload), 7), payload)


def configure(window):
    runtime = MetricsRuntime()
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="__org__",
        authorized_project_ids=tuple(CATALOG), scope_factory=_Scope)
    window._nav_cloud_project_catalog = dict(CATALOG)
    window._nav_cloud_project_catalog_revision = "catalog:1"
    window._v2_view_mode = ViewMode.METRICS
    return runtime


def click_filter(window, monkeypatch, dimension, chosen):
    index = {"project_type": 0, "cost_owner": 1, "project_id": 2, "clear": 4}[dimension]
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_: menu.actions()[index].trigger())
    monkeypatch.setattr(window, "_v2_metrics_checklist_dialog", lambda *_: chosen)
    window._v2_metrics_scope_btn.click()


def assert_tables(window, ids):
    tables = window._v2_metrics_widget._loaded
    for name in ("building", "benchmark"):
        table = tables[name]
        assert table is not None
        assert set(table.project_meta) == set(ids)
        assert {col.key.split("::")[0] for col in table.columns if "::" in col.key} == set(ids)
        row = table.rows[0]
        total = table.rows[-1]
        for pid in ids:
            assert Decimal(str(row.cells[pid + "::budget"]).replace(",", "")) == 100
            assert Decimal(str(total.cells[pid + "::budget"]).replace(",", "")) == 100
    contract = tables["contract"]
    assert contract is not None
    assert {row.raw_cells["project_id"] for row in contract.rows if row.row_id != "__metric_total__"} == set(ids)
    assert Decimal(str(contract.rows[-1].cells["mc_amount"]).replace(",", "")) == 60 * len(ids)
    assert window._v2_center_stack.currentWidget() is window._v2_metrics_widget


@pytest.mark.parametrize("dimension,chosen,expected", [
    ("project_type", ["SFH"], ("A", "C")),
    ("cost_owner", ["Ben"], ("B", "C")),
    ("project_id", ["B"], ("B",)),
])
def test_metrics_button_filters_actual_three_tables(loaded_window, qapp, monkeypatch, dimension, chosen, expected):
    window = loaded_window
    runtime = configure(window)
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert_tables(window, CATALOG)
    click_filter(window, monkeypatch, dimension, chosen)
    assert _wait_until(qapp, lambda: any(s.project_ids == expected for s in runtime.scopes)), runtime.scopes
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert_tables(window, expected)


def test_cancel_empty_restore_and_view_switch(loaded_window, qapp, monkeypatch):
    window = loaded_window
    runtime = configure(window)
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert_tables(window, CATALOG)
    click_filter(window, monkeypatch, "project_id", ["B"])
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert_tables(window, ("B",))
    count = len(runtime.scopes)
    click_filter(window, monkeypatch, "project_type", None)
    assert len(runtime.scopes) == count
    assert_tables(window, ("B",))
    click_filter(window, monkeypatch, "project_id", [])
    assert window._v2_metrics_scope_pids == set()
    assert len(runtime.scopes) == count
    assert window._v2_cloud_snapshot is None
    assert all(value is None for value in window._v2_metrics_widget._loaded.values())
    assert window._v2_cloud_snapshot_state_descriptor["state"] == "verified_empty"
    # Actual toolbar switching must keep explicit empty distinct from all.
    window._v2_on_toolbar_action("view.project_info", {})
    window._v2_on_toolbar_action("view.metrics", {})
    assert window._v2_metrics_scope_pids == set()
    assert all(value is None for value in window._v2_metrics_widget._loaded.values())
    assert sum(s.view_key == "metrics" and not s.project_ids for s in runtime.scopes) == 1
    click_filter(window, monkeypatch, "clear", None)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_metrics_scope_pids is None
    assert_tables(window, CATALOG)


@pytest.mark.parametrize("next_action", ["new_selection", "empty", "view", "account", "project"])
def test_late_metrics_response_cannot_replace_new_scope(loaded_window, qapp, monkeypatch, next_action):
    import threading
    window = loaded_window
    runtime = configure(window)
    started, release, completed = threading.Event(), threading.Event(), threading.Event()
    read = runtime.load_authoritative_snapshot
    def blocked(scope):
        if scope.view_key == "metrics" and scope.project_ids == ("A",):
            started.set()
            assert release.wait(5)
            try:
                return read(scope)
            finally:
                completed.set()
        return read(scope)
    monkeypatch.setattr(runtime, "load_authoritative_snapshot", blocked)
    click_filter(window, monkeypatch, "project_id", ["A"])
    assert _wait_until(qapp, started.is_set)
    try:
        if next_action == "new_selection":
            click_filter(window, monkeypatch, "project_id", ["B"])
            assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
        elif next_action == "empty":
            click_filter(window, monkeypatch, "project_id", [])
        elif next_action == "view":
            window._v2_on_toolbar_action("view.project_info", {})
        elif next_action == "account":
            window._v2_configure_cloud_runtime(MetricsRuntime(), account_id="other", org_id="org",
                project_id="__org__", scope_factory=_Scope)
        else:
            window._v2_cloud_project_id = "B"
            window._v2_view_mode = ViewMode.COST_CODE
            window._v2_request_authoritative_view()
    finally:
        release.set()
    assert _wait_until(qapp, completed.is_set)
    # Drain queued Qt delivery from the superseded worker.
    assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window.__dict__.get("_v2_cloud_workers", ())))
    qapp.processEvents()
    if next_action == "new_selection":
        assert_tables(window, ("B",))
    else:
        assert window._v2_cloud_snapshot is None or window._v2_cloud_snapshot.scope.project_ids != ("A",)


def test_failed_new_filter_is_visible_and_clears_old_tables(loaded_window, qapp, monkeypatch):
    window = loaded_window
    runtime = configure(window)
    click_filter(window, monkeypatch, "project_id", ["A"])
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    read = runtime.load_authoritative_snapshot
    def failing(scope):
        if scope.project_ids == ("B",):
            raise RuntimeError("metrics fixture transport unavailable")
        return read(scope)
    monkeypatch.setattr(runtime, "load_authoritative_snapshot", failing)
    click_filter(window, monkeypatch, "project_id", ["B"])
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot_state_descriptor.get("state") == "semantic_error")
    assert window._v2_cloud_snapshot is None
    assert all(value is None for value in window._v2_metrics_widget._loaded.values())
    assert "#b3261e" in window.lbl_table_hint.styleSheet()


@pytest.mark.parametrize("navigate_away", [False, True])
def test_cold_catalog_resumes_only_current_metrics_dialog(loaded_window, qapp, monkeypatch, navigate_away):
    import threading
    window = loaded_window
    runtime = configure(window)
    window._nav_cloud_project_catalog = {}
    window._nav_cloud_project_catalog_revision = ""
    release, started = threading.Event(), threading.Event()
    read = runtime.load_authoritative_snapshot
    def blocked(scope):
        if scope.view_key == "project_info":
            started.set()
            assert release.wait(5)
        return read(scope)
    monkeypatch.setattr(runtime, "load_authoritative_snapshot", blocked)
    dialogs = []
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_: menu.actions()[0].trigger())
    monkeypatch.setattr(window, "_v2_metrics_checklist_dialog", lambda *_: dialogs.append(True) or ["SFH"])
    window._v2_metrics_scope_btn.click()
    assert _wait_until(qapp, started.is_set)
    try:
        assert not dialogs
        if navigate_away:
            window._v2_on_toolbar_action("view.project_info", {})
    finally:
        release.set()
    assert _wait_until(qapp, lambda: bool(window._nav_cloud_project_catalog_revision))
    if navigate_away:
        assert not dialogs
    else:
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
        assert dialogs == [True]
        assert_tables(window, ("A", "C"))


def test_catalog_shrink_removes_selected_values_and_totals(loaded_window, qapp, monkeypatch):
    window = loaded_window
    runtime = configure(window)
    assert window._v2_request_navigation_project_catalog()
    assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_project_catalog_ids") == frozenset(CATALOG))
    click_filter(window, monkeypatch, "project_type", ["SFH"])
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert_tables(window, ("A", "C"))
    runtime.catalog = {"C": CATALOG["C"]}
    assert window._v2_request_navigation_project_catalog(force=True)
    assert _wait_until(qapp, lambda: window._v2_metrics_scope_pids == {"C"})
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert_tables(window, ("C",))
    runtime.catalog = {}
    assert window._v2_request_navigation_project_catalog(force=True)
    assert _wait_until(qapp, lambda: window._v2_metrics_scope_pids == set())
    assert all(value is None for value in window._v2_metrics_widget._loaded.values())


@pytest.mark.parametrize("boundary", ["account", "catalog"])
def test_modal_selection_rechecks_its_identity_and_current_catalog(loaded_window, qapp, monkeypatch, boundary):
    window = loaded_window
    configure(window)
    def choose(*_):
        if boundary == "account":
            window._v2_configure_cloud_runtime(MetricsRuntime(), account_id="other", org_id="org",
                project_id="__org__", scope_factory=_Scope)
        else:
            window._nav_cloud_project_catalog = {"C": CATALOG["C"]}
        return ["A"]
    monkeypatch.setattr(window, "_v2_metrics_checklist_dialog", choose)
    window._v2_pick_metrics_scope("project_id", "Projects")
    assert window._v2_metrics_scope_pids == (None if boundary == "account" else set())
    assert window._v2_cloud_snapshot is None


def test_empty_cold_catalog_is_visible_without_all_project_fallback(loaded_window, qapp, monkeypatch):
    window = loaded_window
    runtime = configure(window)
    runtime.catalog = {}
    window._nav_cloud_project_catalog = {}
    window._nav_cloud_project_catalog_revision = ""
    click_filter(window, monkeypatch, "project_id", [])
    assert _wait_until(qapp, lambda: window._v2_metrics_scope_pids == set())
    assert not any(scope.view_key == "metrics" for scope in runtime.scopes)
    assert window._v2_cloud_snapshot_state_descriptor["state"] == "verified_empty"
    assert window._v2_center_stack.currentWidget() is window._v2_metrics_widget


@pytest.mark.parametrize("action", ["failure", "clear"])
def test_retired_cold_picker_does_not_open_on_later_catalog(loaded_window, qapp, monkeypatch, action):
    window = loaded_window
    runtime = configure(window)
    window._nav_cloud_project_catalog = {}
    window._nav_cloud_project_catalog_revision = ""
    dialogs = []
    read = runtime.load_authoritative_snapshot
    if action == "failure":
        def fail(scope):
            if scope.view_key == "project_info":
                raise RuntimeError("directory unavailable")
            return read(scope)
        monkeypatch.setattr(runtime, "load_authoritative_snapshot", fail)
    monkeypatch.setattr(window, "_v2_metrics_checklist_dialog", lambda *_: dialogs.append(True) or ["A"])
    window._v2_pick_metrics_scope("project_id", "Projects")
    if action == "clear":
        window._v2_clear_metrics_scope()
    assert _wait_until(qapp, lambda: window.__dict__.get("_v2_navigation_catalog_request") is None)
    assert not dialogs
    assert not window.__dict__.get("_v2_pending_metrics_scope")
    monkeypatch.setattr(runtime, "load_authoritative_snapshot", read)
    assert window._v2_request_navigation_project_catalog(force=True)
    assert _wait_until(qapp, lambda: bool(window._nav_cloud_project_catalog_revision))
    assert not dialogs

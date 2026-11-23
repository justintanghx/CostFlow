from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QDialogButtonBox

from costflow.services.cloud_runtime import MutationCommand
from costflow.views.combo_filter import ComboCondition
from costflow.views.excel_header_menu import ExcelHeaderMenu, HeaderFilterSpec
from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until


def test_header_sort_preserves_budget_only_subject(loaded_window, qapp, monkeypatch):
    from tests.test_cloud_view_authority import _editable_cost_code_split_envelope

    window = loaded_window
    scope = _Scope("acct", "org", "project", "cost_code")
    runtime = _Runtime({"cost_code": _editable_cost_code_split_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_base_grid_rows = [
        GridRow(
            row_id="scope:01",
            record_id=-1,
            level=1,
            is_group=True,
            cost_code_level=1,
            cells={"cc_code": "01", "bg_amount": "1000.00"},
            raw_cells={"row_kind": "header", "cc_code": "01", "bg_amount": 1000.0},
        )
    ]
    window._v2_project_filter = None
    window._v2_combo_panel = None
    monkeypatch.setattr(window, "selected_sources", lambda: set())
    monkeypatch.setattr(window, "selected_statuses", lambda: set())
    financial_rows = []

    def financial_binding(_snapshot, _mode, rows, **_kwargs):
        financial_rows.append(rows)
        return SimpleNamespace(), None

    monkeypatch.setattr(window, "_v2_cloud_financial_binding", financial_binding)
    monkeypatch.setattr(window, "_v2_publish_cloud_financial_surfaces", lambda _display: None)
    window._v2_grid_header_filters = {}
    window._v2_grid_header_sorts = {"cc_code": "asc"}
    window._v2_owner_on_header_changed(window)
    displayed = window._v2_dyn_grid.grid_model().rows()
    assert [row.row_id for row in displayed] == ["scope:01"]
    assert displayed[0].raw_cells["bg_amount"] == 1000.0
    assert [row.row_id for row in financial_rows[-1]] == ["scope:01"]


def test_unconfirmed_source_choices_are_not_used_or_persisted(loaded_window, monkeypatch):
    window = loaded_window
    window._v2_source_filter_pending = False
    before = window._v2_collect_source_filter_payload()
    summary_before = window._v2_active_filter_summary_lines()
    assert window.selected_sources() == set()
    chosen = before["flow_types"][0]
    window.cmb_source_filter.set_checked_data({chosen})
    window._on_source_filter_pending()
    assert window.selected_sources() == set()
    assert window._v2_collect_source_filter_payload() == before
    assert window._v2_active_filter_summary_lines() == summary_before
    monkeypatch.setattr(window, "apply_filters_from_user", lambda: None)
    window._on_source_filter_confirmed()
    assert window.selected_sources() == {chosen}


def test_unconfirmed_combo_edits_are_not_used_by_header_or_persistence(loaded_window):
    window = loaded_window
    panel = window._v2_combo_panel
    panel.apply_default_conditions([ComboCondition(keys=["flow_detail"], terms=["fram"])])
    before = window._v2_collect_combo_filter_payload()
    panel._rows[0].terms_edit.setText("plumbing")
    state = window._v2_cloud_panel_filter_state("flow")
    assert state[3][0].terms == ["fram"]
    assert window._v2_collect_combo_filter_payload() == before
    panel.btn_apply.click()
    state = window._v2_cloud_panel_filter_state("flow")
    assert state[3][0].terms == ["plumbing"]


def test_financial_scope_and_summary_use_confirmed_combo(loaded_window, monkeypatch):
    window = loaded_window
    window._v2_project_filter = None
    monkeypatch.setattr(window, "selected_sources", lambda: set())
    monkeypatch.setattr(window, "selected_statuses", lambda: set())
    panel = window._v2_combo_panel
    panel.clear()
    panel._rows[0].restore(ComboCondition(keys=["flow_detail"], terms=["fram"]))
    assert not window._v2_cost_code_external_filter_active()
    assert not any("组合筛选" in line for line in window._v2_active_filter_summary_lines())
    panel.apply()
    panel._rows[0].terms_edit.setText("")
    assert window._v2_cost_code_external_filter_active()
    assert any("组合筛选" in line for line in window._v2_active_filter_summary_lines())


@pytest.mark.parametrize("shared_flow_cells", [False, True])
def test_combo_then_header_keeps_intersection(loaded_window, qapp, monkeypatch, shared_flow_cells):
    from costflow.services.flow_column_values import (
        FlowCellOverlay,
        FlowDisplayCache,
        FlowDisplayCells,
        pack_flow_values,
    )

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    rows = []
    layouts = {}
    display_cache = FlowDisplayCache(lambda _key, value, _raw: str(value or ""))
    for i in range(500):
        cells = {
            "flow_detail": "fram" if i < 5 else "plumbing",
            "flow_status": ("Approved", "Under Review", "Rejected")[i % 3],
            "recognized_cost_code": "01-00-0000",
        }
        raw_cells = dict(cells)
        if shared_flow_cells:
            raw_cells = FlowCellOverlay(pack_flow_values(raw_cells, layouts))
            cells = FlowDisplayCells(raw_cells, cells, display_cache)
        rows.append(
            GridRow(
                row_id=f"flow-{i}", record_id=i + 1, level=1, cells=cells, raw_cells=raw_cells
            )
        )
    window._v2_base_grid_rows = rows
    window._v2_cloud_flow_base_rows = rows
    window._v2_cloud_flow_base_total_count = 500
    window._v2_cloud_flow_base_next_cursor = ""
    window._v2_cloud_flow_base_verified_complete = True
    monkeypatch.setattr(
        window, "_v2_cloud_financial_binding", lambda *a, **k: (SimpleNamespace(), None)
    )
    monkeypatch.setattr(window, "_v2_publish_cloud_financial_surfaces", lambda d: None)
    monkeypatch.setattr(window, "selected_sources", lambda: [])
    monkeypatch.setattr(window, "selected_statuses", lambda: [])
    window._v2_project_filter = None
    condition = ComboCondition(keys=["flow_detail"], terms=["fram"])
    window._v2_combo_panel = SimpleNamespace(conditions=lambda: [condition], logic=lambda: "all")
    window._v2_grid_header_filters = {}
    window._v2_grid_header_sorts = {}
    assert window._v2_apply_cloud_filters_locally()

    def displayed():
        return {
            r.raw_cells.get("_canonical_row_id", r.row_id)
            for r in window._v2_dyn_grid.grid_model().rows()
            if not r.is_group
        }

    assert displayed() == {f"flow-{i}" for i in range(5)}
    window._v2_grid_header_filters = {
        "flow_status": HeaderFilterSpec(
            column_key="flow_status", selected_values={"Approved", "Under Review"}
        )
    }
    window._v2_owner_on_header_changed(window)
    assert displayed() == {"flow-0", "flow-1", "flow-3", "flow-4"}
    assert window._v2_combo_panel.conditions() == [condition]

    inspected = []

    def inspect_menu(dialog):
        inspected.append(
            {
                dialog.list_widget.item(i).data(Qt.ItemDataRole.UserRole): dialog.list_widget.item(
                    i
                ).checkState()
                == Qt.CheckState.Checked
                for i in range(dialog.list_widget.count())
            }
        )
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(ExcelHeaderMenu, "exec", inspect_menu)
    window._v2_show_grid_header_menu("flow_status", QPoint(100, 100))
    assert inspected[-1] == {"Approved": True, "Under Review": True, "Rejected": False}
    window._v2_show_grid_header_menu("flow_detail", QPoint(100, 100))
    assert inspected[-1] == {"fram": True}
    assert displayed() == {"flow-0", "flow-1", "flow-3", "flow-4"}

    window._v2_grid_header_filters.clear()
    window._v2_owner_on_header_changed(window)
    assert displayed() == {f"flow-{i}" for i in range(5)}
    window._v2_grid_header_filters = {
        "flow_status": HeaderFilterSpec(column_key="flow_status", selected_values=set())
    }
    window._v2_owner_on_header_changed(window)
    assert displayed() == set()
    assert window._v2_combo_panel.conditions() == [condition]


def test_no_checked_values_does_not_mean_all(qapp):
    dlg = ExcelHeaderMenu("flow_status", "Status", ["Approved", "Under Review"])
    try:
        dlg._set_all(False)
        assert dlg.result_spec().selected_values == set()
    finally:
        dlg.deleteLater()


@pytest.mark.real_qt_input_dialog
def test_complete_shared_flow_queries_all_rows_locally(loaded_window, qapp, monkeypatch):
    """The shipped FLOW projection must remain queryable beyond the visible rows."""
    from costflow.services.flow_column_values import FlowDisplayCells, pack_flow_values

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    layouts = {}
    source_rows = [
        {"row_key": f"flow-{i}", "values": pack_flow_values({
            "flow_detail": f"Detail-{i:05d}", "request_no": f"REQ-{i:05d}",
            "payee": "Last payee" if i == 40_002 else "First payee",
            "flow_amount": -12.5 if i == 40_002 else 0,
        }, layouts)}
        for i in range(40_003)
    ]
    rows, _flat, _metadata = window._v2_cloud_grid_rows_with_metadata(
        SimpleNamespace(rows=source_rows, presentation={}, payload={}, revision="flow-r1"), ViewMode.FLOW,
    )
    assert all(isinstance(row.cells, FlowDisplayCells) for row in rows)
    window._v2_base_grid_rows = rows
    window._v2_cloud_flow_base_rows = rows
    window._v2_cloud_flow_base_total_count = len(rows)
    window._v2_cloud_flow_base_next_cursor = ""
    window._v2_cloud_flow_base_verified_complete = True
    window._v2_flow_group_by_cost_code = False
    window._v2_hide_split_rows = False
    window._v2_project_filter = None
    window._v2_combo_panel = None
    window._v2_grid_header_filters = {}
    window._v2_grid_header_sorts = {}
    monkeypatch.setattr(window, "selected_sources", lambda: [])
    monkeypatch.setattr(window, "selected_statuses", lambda: [])
    monkeypatch.setattr(window, "_v2_cloud_financial_binding", lambda *a, **k: (SimpleNamespace(), None))
    monkeypatch.setattr(window, "_v2_publish_cloud_financial_surfaces", lambda _display: None)

    def forbidden_io(*_args, **_kwargs):
        pytest.fail("complete local FLOW operation attempted cloud I/O")

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", forbidden_io)
    monkeypatch.setattr(window, "_v2_request_flow_query", forbidden_io)
    monkeypatch.setattr(window, "_v2_start_flow_prefetch", forbidden_io)
    assert window._v2_flow_base_is_complete()
    assert window._v2_apply_cloud_filters_locally()
    inspected = {}
    original_exec = ExcelHeaderMenu.exec

    def inspect_menu(dialog):
        inspected[dialog._column_key] = {
            dialog.list_widget.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(dialog.list_widget.count())
        }
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(ExcelHeaderMenu, "exec", inspect_menu)
    for key in ("flow_detail", "request_no", "payee", "flow_amount"):
        window._v2_show_grid_header_menu(key, QPoint(100, 100))
        assert inspected[key] == {str(row.cells.get(key, "")) for row in rows}
    assert len(inspected["request_no"]) == 40_003
    assert "REQ-40002" in inspected["request_no"]
    window.show_search_dialog()
    dialog = window.search_dialog
    dialog.txt_query.setText("REQ-40002")
    dialog.search_all()
    assert dialog._local_search is not None
    assert _wait_until(qapp, lambda: dialog._local_search is None, timeout=30.0)
    assert dialog._matches_context == dialog._current_result_context()
    assert dialog.matches == [("v2", "flow-40002", "request_no")]
    assert window._v2_dyn_grid.currentIndex().row() == 40_002
    dialog.close()

    def choose_payee(dialog):
        def confirm():
            dialog._set_all(False)
            for index in range(dialog.list_widget.count()):
                item = dialog.list_widget.item(index)
                if item.data(Qt.ItemDataRole.UserRole) == "Last payee":
                    item.setCheckState(Qt.CheckState.Checked)
            buttons = dialog.findChild(QDialogButtonBox)
            apply = next(button for button in buttons.buttons()
                         if buttons.buttonRole(button) == QDialogButtonBox.ButtonRole.AcceptRole)
            QTest.mouseClick(apply, Qt.MouseButton.LeftButton)

        QTimer.singleShot(0, confirm)
        return original_exec(dialog)

    monkeypatch.setattr(ExcelHeaderMenu, "exec", choose_payee)
    window._v2_show_grid_header_menu("payee", QPoint(100, 100))
    assert window._v2_grid_header_filters["payee"].selected_values == {"Last payee"}
    assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == ["flow-40002"]
    window._v2_grid_header_filters.clear()
    for spec in (
        HeaderFilterSpec(column_key="request_no", text_query="40002"),
        HeaderFilterSpec(column_key="flow_amount", num_min=-13, num_max=-12),
    ):
        window._v2_grid_header_filters = {spec.column_key: spec}
        window._v2_owner_on_header_changed(window)
        assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == ["flow-40002"]
    window._v2_grid_header_filters.clear()
    window._v2_grid_header_sorts = {"request_no": "desc"}
    window._v2_owner_on_header_changed(window)
    visible = window._v2_dyn_grid.grid_model().rows()
    assert len(visible) == 40_003
    assert visible[0].row_id == "flow-40002"
    assert visible[-1].row_id == "flow-0"
    assert len(rows[0].cells.cache.entries) <= rows[0].cells.cache.limit


def test_search_selection_excludes_hidden_values(qapp):
    dlg = ExcelHeaderMenu("flow_detail", "Detail", ["fram A", "fram B", "plumbing"])
    try:
        dlg.search_box.setText("fram")
        dlg.list_widget.item(1).setCheckState(Qt.CheckState.Unchecked)
        assert dlg.result_spec().selected_values == {"fram A"}
    finally:
        dlg.deleteLater()


def test_reopen_restores_existing_choice(qapp):
    current = HeaderFilterSpec(column_key="flow_status", selected_values={"Approved"})
    dlg = ExcelHeaderMenu(
        "flow_status", "Status", ["Approved", "Under Review"], current_spec=current
    )
    try:
        assert dlg.list_widget.item(0).checkState() == Qt.CheckState.Checked
        assert dlg.list_widget.item(1).checkState() == Qt.CheckState.Unchecked
        assert dlg.result_spec().selected_values == current.selected_values
    finally:
        dlg.deleteLater()


def test_reopen_preserves_text_number_color_and_cancel(qapp):
    from copy import deepcopy

    current = HeaderFilterSpec(
        column_key="value",
        sort="asc",
        selected_values={"5"},
        selected_colors={"#FFF59D"},
        text_mode="contains",
        text_query="5",
        text_mode2="not_contains",
        text_query2="6",
        text_join="or",
        num_min=0,
        num_max=10,
    )
    before = deepcopy(current)
    dlg = ExcelHeaderMenu("value", "Value", ["5", "6"], current_sort="asc", current_spec=current)
    try:
        assert dlg.result_spec() == before
        dlg._set_all(False)
        dlg.reject()
        assert current == before
    finally:
        dlg.deleteLater()


@pytest.mark.parametrize("selected", [{"Approved"}, {"Approved", "Under Review"}])
def test_reopen_narrowed_candidates_does_not_remove_explicit_filter(qapp, selected):
    current = HeaderFilterSpec(column_key="status", selected_values=selected)
    dlg = ExcelHeaderMenu("status", "Status", ["Approved"], current_spec=current)
    try:
        assert dlg.result_spec().selected_values == selected
    finally:
        dlg.deleteLater()


@pytest.mark.parametrize(
    "action,selected,expected",
    [
        ("clear", {"Under Review"}, set()),
        ("all", {"Approved", "Under Review"}, {"Approved"}),
        ("only", {"Approved", "Under Review"}, {"Approved"}),
    ],
)
def test_explicit_checklist_actions_replace_hidden_old_choices(qapp, action, selected, expected):
    current = HeaderFilterSpec(column_key="status", selected_values=selected)
    dlg = ExcelHeaderMenu("status", "Status", ["Approved"], current_spec=current)
    try:
        if action == "only":
            dlg.list_widget._hover_item = dlg.list_widget.item(0)
            dlg.list_widget._only_btn.click()
        else:
            dlg._set_all(action == "all")
        assert dlg.result_spec().selected_values == expected
    finally:
        dlg.deleteLater()


def test_table_header_reopen_and_confirm_use_visible_checks(qapp, monkeypatch):
    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    from PyQt6.QtWidgets import QTableView

    from costflow.views.table_column_filter import attach_excel_column_filter

    view = QTableView()
    model = QStandardItemModel(view)
    for value in ("Approved", "Under Review"):
        model.appendRow(QStandardItem(value))
    proxy = attach_excel_column_filter(view, model)
    proxy.set_spec(0, HeaderFilterSpec(column_key="0", selected_values={"Approved"}))
    inspected = []

    def choose_review(dialog):
        inspected.append(dialog.result_spec().selected_values)
        dialog._set_all(False)
        dialog.list_widget.item(1).setCheckState(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ExcelHeaderMenu, "exec", choose_review)
    try:
        view.horizontalHeader().sectionClicked.emit(0)
        assert inspected == [{"Approved"}]
        assert proxy.rowCount() == 1
        assert proxy.data(proxy.index(0, 0)) == "Under Review"
    finally:
        view.deleteLater()


@pytest.mark.parametrize("x", [8, 100])
def test_checkbox_and_label_toggle_once(qapp, x):
    dlg = ExcelHeaderMenu("flow_status", "Status", ["Approved", "Under Review"])
    try:
        dlg.show()
        qapp.processEvents()
        widget = dlg.list_widget
        item = widget.item(0)
        rect = widget.visualRect(widget.model().index(0, 0))
        QTest.mouseClick(
            widget.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, rect.center().y())
        )
        assert item.checkState() == Qt.CheckState.Unchecked
        assert dlg.result_spec().selected_values == {"Under Review"}
    finally:
        dlg.deleteLater()


def test_combo_single_field_keeps_unrelated_display_cells_unread(monkeypatch):
    from collections.abc import Mapping

    from costflow.app.controllers.filtering import FilteringMixin
    from costflow.services import filter_synonyms

    class Cells(Mapping):
        def __getitem__(self, key):
            assert key == "request_no"
            return "Tail-42"

        def __iter__(self):
            raise AssertionError("A named field must not format the whole row")

        def __len__(self):
            return 2

    expanded = []
    original = filter_synonyms.expand_query

    def expand(term):
        expanded.append(term)
        return original(term)

    monkeypatch.setattr(filter_synonyms, "expand_query", expand)
    rows = [SimpleNamespace(row_id=str(i), is_group=False, raw_cells={"request_no": value}, cells=Cells())
            for i, value in enumerate((None, "Other", "TAIL-42"))]
    condition = ComboCondition(keys=["request_no"], terms=["tail"])
    state = (None, set(), set(), [condition], "all")
    assert FilteringMixin()._v2_cloud_panel_matching_row_ids(rows, "flow", state) == {"0", "2"}
    assert expanded == ["tail"]


def test_confirmed_combo_click_finishes_one_local_filter_action(loaded_window, qtbot, monkeypatch):
    calls = []
    monkeypatch.setattr(loaded_window, "_v2_apply_filters_impl", lambda: calls.append("apply"))
    # The ordinary initiated action is debounced. Confirming the panel during
    # that interval must publish once, even after the timer would have fired.
    timer = getattr(loaded_window, "_v2_apply_filters_timer", None)
    if timer is not None:
        timer.stop()
        timer.timeout.disconnect()
        timer.timeout.connect(loaded_window._v2_apply_filters_impl)
    loaded_window._v2_apply_filters()
    loaded_window._v2_combo_panel.btn_apply.click()
    assert calls == ["apply"]
    qtbot.wait(250)
    assert calls == ["apply"]

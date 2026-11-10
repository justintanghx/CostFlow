"""End-to-end smoke tests for the ``MainWindow`` orchestration shell.

These run headless (offscreen Qt, dialogs mocked) and exercise the main user
flow without any browser/network: construct -> load workbook -> filter by
project -> switch view mode -> edit a cell and undo.

They are the regression safety net for the refactor. If a wave breaks wiring
between ``CostFlow.py`` and the ``costflow`` package, one of these fails.
"""

from __future__ import annotations

import re
import threading
import time
from types import MappingProxyType, SimpleNamespace

from PyQt6.QtCore import QPoint, Qt, QThread
from PyQt6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QWidget,
)

from costflow.views.grid_columns import ViewMode

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _grid_rows(window):
    return window._v2_dyn_grid.grid_model().rows()


def _record_rows(window):
    return [
        r
        for r in _grid_rows(window)
        if not getattr(r, "is_group", False) and getattr(r, "record_id", -1) >= 0
    ]


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _wait_until(qapp, predicate, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _permission_snapshot_result(
    read_models,
    *,
    user_id: str,
    project_uids: tuple[str, ...],
    allowed: bool,
    reason: str,
):
    from costflow.services.permission_contract import RULE_OVERRIDABLE_ACTIONS

    decisions = {
        (project_uid, action): read_models.EditBusinessPermissionResult(
            allowed=allowed,
            reason=reason,
            source="api_live",
            snapshot_version="permission_self:test",
        )
        for project_uid in ("", *project_uids)
        for action in RULE_OVERRIDABLE_ACTIONS
    }
    return read_models.BusinessPermissionSnapshotReadResult(
        user_id=user_id,
        project_uids=project_uids,
        decisions=MappingProxyType(decisions),
        source="api_live",
        snapshot_versions=MappingProxyType(
            {project_uid: "permission_self:test" for project_uid in ("", *project_uids)}
        ),
    )


def _first_filterable_section(window):
    return next(
        idx
        for idx, (key, _label) in enumerate(window.table_model.COLUMNS)
        if key not in {"attachment_display", "link_action", "folder_action"}
    )


def test_import_costflow_module():
    import CostFlow
    from costflow.app.main_window import MainWindow as CanonicalMainWindow

    # The thin launcher must re-export the canonical MainWindow (no divergent copy)
    # so "python CostFlow.py" and CostFlow.MainWindow keep working after the move.
    assert hasattr(CostFlow, "MainWindow")
    assert CostFlow.MainWindow is CanonicalMainWindow


def test_construct_main_window(main_window):
    assert main_window._v2_dyn_grid is not None
    assert main_window._v2_view_mode == ViewMode.COST_SUMMARY
    assert main_window._costflow_db is not None
    assert getattr(main_window, "_v2_cloud_jobs_action", None) is not None
    # 选中行助手在无选中时返回空列表(不崩)。
    # (AI 大清洗: 原 test_local_ai_wiring_end_to_end 的文档抽取器接线已退役删除,
    # 此处保留通用「无选中→空列表」的冒烟断言。)
    assert main_window._v2_selected_records() == []


def test_scoped_workbench_without_authority_fails_visibly(main_window, monkeypatch):
    from costflow.services.i18n import current_language, set_language

    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(main_window, "_v2_cloud_authority_active", lambda: False)
    monkeypatch.setattr(
        "costflow.recovery.runtime_mode.local_flow_recovery_explicitly_enabled",
        lambda _db: False,
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda _parent, title, message, *args, **kwargs: (
                warnings.append((str(title), str(message))) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(
        main_window,
        "_v2_prepare_scoped_workbench_data",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("unverified authority reached local scoped preparation")
        ),
    )

    original = current_language()
    try:
        set_language("en")
        result = main_window._v2_open_scoped_cost_summary_window("project_id", "P-1")
    finally:
        set_language(original)

    assert result is None
    assert warnings == [
        (
            "Data Unavailable",
            "Data for the current selection has not finished loading. "
            "It is hidden to avoid showing outdated information.",
        )
    ]
    assert main_window.lbl_table_hint.text() == warnings[0][1]


def test_scoped_authority_state_rerenders_without_exposing_raw_failure(loaded_window):
    from costflow.services.i18n import current_language, set_language
    from costflow.services.scoped_views import Scope
    from costflow.views.scoped_workbench_dialog import ScopedWorkbenchDialog

    dialog = ScopedWorkbenchDialog(
        loaded_window._costflow_db,
        Scope("project_id", "P-1"),
        cloud_authority=True,
        authoritative_project_ids=("P-1",),
    )
    dialog.set_authority_unavailable(
        {
            "message_key": "dlg.scoped.authority.validation_failed",
            "params": {"diagnostics_id": "diag-scope"},
        }
    )
    original = current_language()
    try:
        set_language("zh")
        dialog.retranslate()
        chinese = dialog.status_label.text()
        set_language("en")
        dialog.retranslate()
        english = dialog.status_label.text()
    finally:
        set_language(original)
        dialog.close()

    assert "所选项目数据加载失败" in chinese
    assert "Data for the selected projects could not be loaded" in english
    assert "diag-scope" in chinese and "diag-scope" in english


def test_language_toggle_retranslates_view_bar(main_window, request):
    # 大改造III E-M0b(req#4): 点中/EN 按钮 → 常用视角栏文字中英互切 + 存 SettingsDAO。
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.db import SettingsDAO

    set_language("zh")
    win = main_window
    win._v2_retranslate_ui()
    flow_btn = win._v2_home_view_buttons["flow"]
    assert flow_btn.text() == "流程视角"
    assert win._v2_lang_btn.text() == "EN"  # 中文界面显示 EN(点切英文)

    win._v2_toggle_language()  # → 英文
    assert flow_btn.text() == "Workflow"
    assert win._v2_home_view_buttons["cost_report"].text() == "Cost Report"
    assert win._v2_lang_btn.text() == "Chinese"
    assert SettingsDAO(win._costflow_db).get("ui_language") == "en"

    win._v2_toggle_language()  # → 中文(复原, 不影响其它用例)
    assert flow_btn.text() == "流程视角"
    set_language(previous_language)


def test_language_toggle_retranslates_without_heavy_widget_reload(main_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    class _StubView:
        def __init__(self):
            self.retranslate_calls = 0

        def retranslate(self):
            self.retranslate_calls += 1

        def load(self, *args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("heavy load should not run during UI language switch")

        def reload(self, *args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("heavy reload should not run during UI language switch")

        def retranslate_ui(self):
            self.retranslate_calls += 1

    win = main_window
    payment = _StubView()
    metrics = _StubView()
    budget = _StubView()
    report = _StubView()
    project_filter = _StubView()
    combo_filter = _StubView()
    search_dialog = _StubView()
    detached_grid = _StubView()
    detached_table = _StubView()
    parent_row_dialog = _StubView()
    split_parent_dialog = _StubView()
    source_data_dialog = _StubView()
    legacy_tabs = QTabWidget()
    for _ in range(3):
        legacy_tabs.addTab(QWidget(), "")
    legacy_panel = SimpleNamespace(title="", lbl_title=QLabel())
    header_calls = []
    row_retranslate_calls = []

    monkeypatch.setattr(win._v2_dyn_grid, "retranslate_headers", lambda: header_calls.append(True))
    monkeypatch.setattr(
        win,
        "_v2_retranslate_loaded_cloud_rows",
        lambda: row_retranslate_calls.append(True),
    )
    win._v2_payment_widget = payment
    win._v2_metrics_widget = metrics
    win._v2_budget_workbook = budget
    win._v2_cost_report_widget = report
    win._v2_project_filter = project_filter
    win._v2_combo_panel = combo_filter
    monkeypatch.setattr(win, "search_dialog", search_dialog)
    monkeypatch.setattr(win, "detached_table_window", detached_table)
    monkeypatch.setattr(win, "_v2_detached_dialogs", [detached_grid], raising=False)
    monkeypatch.setattr(win, "_v2_parent_row_dialogs", [parent_row_dialog], raising=False)
    monkeypatch.setattr(win, "_v2_split_parent_dialogs", [split_parent_dialog], raising=False)
    monkeypatch.setattr(win, "_v2_source_data_objects", [source_data_dialog], raising=False)
    monkeypatch.setattr(win, "function_tabs", legacy_tabs)
    monkeypatch.setattr(win, "function_panel", legacy_panel)

    set_language("en")
    win._v2_retranslate_ui()

    assert header_calls == [True]
    assert row_retranslate_calls == [True]
    assert payment.retranslate_calls == 1
    assert metrics.retranslate_calls == 1
    assert budget.retranslate_calls == 1
    assert report.retranslate_calls == 1
    assert project_filter.retranslate_calls == 1
    assert combo_filter.retranslate_calls == 1
    assert search_dialog.retranslate_calls == 1
    assert detached_grid.retranslate_calls == 1
    assert detached_table.retranslate_calls == 1
    assert parent_row_dialog.retranslate_calls == 1
    assert split_parent_dialog.retranslate_calls == 1
    assert source_data_dialog.retranslate_calls == 1
    assert [legacy_tabs.tabText(index) for index in range(3)] == [
        "Projects + Data Sources",
        "Combined Filter",
        "Download",
    ]
    assert legacy_panel.title == legacy_panel.lbl_title.text()
    assert not CJK_RE.search(legacy_panel.title)
    set_language(previous_language)


def test_language_toggle_retranslates_main_toolbar_buttons(main_window, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    win = main_window

    set_language("en")
    try:
        win._v2_retranslate_ui()
        texts = [
            win.btn_columns.text(),
            win.btn_group_cost.text(),
            win.btn_export_excel.text(),
            win.btn_export_csv.text(),
            win.btn_find.text(),
            win.btn_detach_table.text(),
            win.btn_row_height.text(),
            win.btn_undo_tb.text(),
            win.btn_redo_tb.text(),
            win._v2_flow_group_cost_btn.text(),
            win._v2_columns_btn.text(),
            win.btn_row_height.toolTip(),
            win.btn_undo_tb.toolTip(),
            win.btn_redo_tb.toolTip(),
            win._v2_flow_group_cost_btn.toolTip(),
            win._v2_columns_btn.toolTip(),
        ]
    finally:
        set_language(previous_language)

    for text in texts:
        assert not CJK_RE.search(text), f"toolbar text still contains Chinese: {text!r}"


def test_toolbar_stateful_buttons_stay_english_while_clicking(main_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    win = main_window
    monkeypatch.setattr(win, "apply_filters", lambda: None)
    monkeypatch.setattr(
        win, "apply_auto_row_height", lambda: setattr(win, "auto_row_height_enabled", True)
    )
    monkeypatch.setattr(
        win, "reset_row_height", lambda: setattr(win, "auto_row_height_enabled", False)
    )

    set_language("en")
    try:
        win._v2_retranslate_ui()
        win.toggle_cost_grouping()
        assert win.btn_group_cost.text() == "Ungroup Cost Code"
        win.toggle_cost_grouping()
        assert win.btn_group_cost.text() == "Group by Cost Code"
        win._toggle_row_height(True)
        assert win.btn_row_height.text() == "Row Height: Auto"
        win._toggle_row_height(False)
        assert win.btn_row_height.text() == "Row Height: Default"
    finally:
        set_language(previous_language)


def test_header_and_table_menus_retranslate_to_english(loaded_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.app import main_window as main_window_module

    win = loaded_window
    section = _first_filterable_section(win)
    captured: list[list[str]] = []

    def fake_exec(menu, *_args, **_kwargs):
        captured.append([action.text() for action in menu.actions() if not action.isSeparator()])
        return None

    monkeypatch.setattr(main_window_module.QMenu, "exec", fake_exec)

    set_language("en")
    try:
        win._v2_retranslate_ui()
        win.show_header_menu(section)

        class _FakeIndex:
            @staticmethod
            def isValid():
                return True

            @staticmethod
            def row():
                return 0

            @staticmethod
            def column():
                return section

        class _FakeViewport:
            @staticmethod
            def mapToGlobal(pos):
                return pos

        class _FakeTable:
            @staticmethod
            def indexAt(_pos):
                return _FakeIndex()

            @staticmethod
            def viewport():
                return _FakeViewport()

        monkeypatch.setattr(
            win.table_model,
            "data",
            lambda _index, _role=None: "Alpha",
        )
        monkeypatch.setattr(win, "record_at_model_row", lambda _row: {"link": ""})
        monkeypatch.setattr(win, "_v2_can_resolve_record_link", lambda _record: False)
        win.show_table_context_menu(QPoint(0, 0), table=_FakeTable())
    finally:
        set_language(previous_language)

    texts = [text for group in captured for text in group]
    assert any("Sort Ascending" in text for text in texts)
    assert "Copy This Cell" in texts
    assert "Translate Selected Cell" not in texts
    assert "Download Attachments for This Row" in texts
    for text in texts:
        assert not CJK_RE.search(text), f"menu text still contains Chinese: {text!r}"


def test_header_filter_dialog_english_title_and_blank_option(loaded_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.app import main_window as main_window_module

    captured: dict[str, object] = {}
    win = loaded_window
    section = _first_filterable_section(win)

    class _FakeDialog:
        def __init__(self, title, values, selected_values, field=None, parent=None):
            captured["title"] = title
            captured["values"] = values
            captured["selected_values"] = selected_values

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "ColumnFilterDialog", _FakeDialog)
    monkeypatch.setattr(
        win,
        "header_filter_source_records",
        lambda field: [{field: ""}, {field: "Alpha"}],
    )

    set_language("en")
    try:
        win._v2_retranslate_ui()
        win.show_header_filter_dialog(section)
    finally:
        set_language(previous_language)

    assert "Filter" in str(captured["title"])
    values = captured["values"]
    assert ("(Blank)", main_window_module.HEADER_FILTER_BLANK_TOKEN) in values
    for text in [str(captured["title"]), "Alpha", "(Blank)"]:
        assert not CJK_RE.search(text), (
            f"header filter dialog text still contains Chinese: {text!r}"
        )


def test_legacy_blank_header_filter_survives_language_switch(main_window, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    win = main_window
    section = _first_filterable_section(win)
    field = win.table_model.column_key(section)
    win.column_filters = {
        field: {
            "allowed": {"(\u7a7a\u767d)"},
            "include_terms": [],
            "exclude_terms": [],
            "date_mode": "none",
        }
    }

    set_language("en")
    try:
        assert win.accepts_column_filters({field: ""})
        assert not win.accepts_column_filters({field: "Alpha"})
    finally:
        set_language(previous_language)


def test_account_menu_prompts_retranslate_to_english(main_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtWidgets import QMessageBox


    infos: list[tuple[str, str]] = []
    questions: list[tuple[str, str]] = []

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                questions.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )

    win = main_window
    win._costflow_cloud = None

    set_language("en")
    try:
        win._v2_retranslate_ui()
        win._v2_user_management()
        win._v2_ai_gateway_admin()
        win._v2_online_sessions()
        win._v2_change_password()
        win._v2_logout()
    finally:
        set_language(previous_language)

    for title, text in infos + questions:
        assert not CJK_RE.search(title), f"account prompt title still contains Chinese: {title!r}"
        assert not CJK_RE.search(text), f"account prompt text still contains Chinese: {text!r}"


def test_gateway_token_provider_uses_live_logged_in_client(main_window):
    """★修(2026-06-17): AI 网关 token 取自**已登录的** _costflow_cloud(有 live session),
    不再新建一次性 client + restore_user_from_settings(那只恢复身份串、拿不到 token →
    明明登录了云视觉也恒退回本地 OCR)。"""
    win = main_window

    class _Cloud:
        def _access_token(self):
            return "tok-xyz"

    win._costflow_cloud = _Cloud()
    assert win._v2_gateway_token_provider()() == "tok-xyz"
    win._costflow_cloud = None  # 无客户端/未登录 → None(网关不可用 → 自动退本地)
    assert win._v2_gateway_token_provider()() is None


def test_load_populates_records_and_legacy_bridge(loaded_window):
    window = loaded_window
    # Five synthetic rows, all with a non-empty Request No., should load.
    assert len(window._costflow_records) == 5
    # The legacy dict bridge mirrors every record one-to-one.
    assert len(window.all_records) == 5
    by_request = {r.get("request_no"): r for r in window._costflow_records}
    ramp = by_request["RMP-001"]
    legacy_ramp = window._record_to_legacy_dict(ramp)
    assert legacy_ramp["source_type"] == "Ramp"
    assert legacy_ramp["status_text"] == "Ramp"


def test_project_filter_renders_grid_rows(loaded_window, sample_projects):
    window = loaded_window
    # With no project selected the grid is intentionally empty (select-hint).
    assert _record_rows(window) == []

    _select_projects(window, sample_projects)
    rows = _record_rows(window)
    assert rows, "selecting projects should surface record rows in the grid"


def test_view_mode_switch_round_trip(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    assert window._v2_view_mode == ViewMode.COST_SUMMARY

    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert window._v2_view_mode == ViewMode.FLOW
    assert _record_rows(window), "flow view should still render rows after switching back"


def test_cost_summary_uses_redesign_fixed_columns(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)

    model = window._v2_dyn_grid.grid_model()
    column_keys = [col.key for col in model.columns()]
    for key in (
        "summary_project_type",
        "summary_cost_owner",
        "summary_latest_progress",
        "summary_area_type",
        "summary_budget_amount",
        "summary_budget_unit_metric",
        "summary_pending_cost",
        "summary_pending_cost_note",
        "summary_budget_overrun",
        "summary_paid_amount",
        "summary_paid_dynamic_ratio",
        "summary_remaining_payment",
    ):
        assert key in column_keys

    rows = _grid_rows(window)
    assert rows, "cost summary should render project summary rows"


def test_cost_summary_redesign_service_edit_filter_and_custom_column(loaded_window):
    from costflow.db import FlowTransactionDAO, SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS
    from costflow.services.project_views import (
        VIEW_COST_SUMMARY,
        CustomColumnService,
    )

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(SETTING_BUSINESS_API_READ_MODELS, "0")
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'UI-P1', 'UI Project One', '1', '1')
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, area_type,
            main_living_area, main_garage_area, created_at, updated_at
        ) VALUES('local', 'UI-P1', 'Residential', 'Owner A', 'building_area', 80, 20, '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            project_type='Residential', cost_owner='Owner A', area_type='building_area',
            main_living_area=80, main_garage_area=20, updated_at='1'
        """
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "101",
                "source_key": "speed_lark",
                "source_row": 101,
                "sw_project_addr": "UI-P1",
                "recognized_project_id": "UI-P1",
                "recognized_project_name": "UI Project One",
                "recognized_project_state": "confirmed",
                "recognized_project_method": "exact_id",
                "amount": 500,
            }
        ],
    )
    db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('101-L1', 101, NULL, 1, 0, 'UI-P1', 500, 1)
        """
    )
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "UI-P1")
    assert row.cells["summary_cost_owner"] == "Owner A"
    assert "summary_pending_cost" not in row.editable_override

    window._v2_on_cell_edited(row.row_id, "summary_pending_cost", "", "1234")
    saved = db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='UI-P1' AND field_key='override_pending_cost'
        """
    )
    assert saved is None

    window._v2_apply_summary_display_filter(cost_owners={"Owner A"}, persist=False)
    assert any(r.raw_cells.get("project_id") == "UI-P1" for r in _grid_rows(window))

    from PyQt6.QtWidgets import QListWidget, QPushButton

    filter_dialog = window._v2_build_summary_display_filter_dialog()
    owner_list = filter_dialog.findChild(QListWidget, "summary_display_owner_list")
    type_list = filter_dialog.findChild(QListWidget, "summary_display_type_list")
    project_list = filter_dialog.findChild(QListWidget, "summary_display_project_list")
    save_btn = filter_dialog.findChild(QPushButton, "summary_display_save_btn")
    clear_btn = filter_dialog.findChild(QPushButton, "summary_display_clear_btn")
    assert owner_list is not None and owner_list.count() >= 1
    assert type_list is not None and type_list.count() >= 1
    assert project_list is not None and project_list.count() >= 1
    assert save_btn is not None and clear_btn is not None
    for idx in range(project_list.count()):
        item = project_list.item(idx)
        if item.data(Qt.ItemDataRole.UserRole) == "UI-P1":
            item.setCheckState(Qt.CheckState.Checked)
            break
    save_btn.click()
    display_state = window._v2_load_summary_display_filter()
    assert "Owner A" in display_state["cost_owners"]
    assert "UI-P1" in display_state["project_ids"]

    window._v2_add_cost_summary_custom_column("Reviewer Note", "custom_reviewer_note")
    assert "custom_reviewer_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]
    window._v2_on_cell_edited(row.row_id, "custom_reviewer_note", "", "Checked")
    saved_cell = db.fetchone(
        """
        SELECT value FROM cloud_custom_cell_values
        WHERE org_id='local' AND view_key='cost_summary'
          AND row_key='UI-P1' AND column_key='custom_reviewer_note'
        """
    )
    assert saved_cell["value"] == "Checked"

    window._v2_set_cost_summary_column_hidden("custom_reviewer_note", True)
    assert "custom_reviewer_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    hidden_by_mode = window._v2_local_display_pref_get("hidden_columns_by_mode", {})
    assert "custom_reviewer_note" in hidden_by_mode[ViewMode.COST_SUMMARY.value]

    window._v2_set_cost_summary_column_hidden("custom_reviewer_note", False)
    assert "custom_reviewer_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]

    window._v2_soft_delete_cost_summary_custom_column("custom_reviewer_note")
    assert "custom_reviewer_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    deleted = CustomColumnService(db).list_columns(VIEW_COST_SUMMARY, include_deleted=True)
    assert next(item for item in deleted if item["column_key"] == "custom_reviewer_note")[
        "is_deleted"
    ]

    window._v2_restore_cost_summary_custom_column("custom_reviewer_note")
    assert "custom_reviewer_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]


def test_cost_summary_cloud_display_filter_uses_authoritative_project_catalog(
    main_window, monkeypatch
):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QListWidget

    window = main_window
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: True)
    window._nav_cloud_project_catalog_revision = "catalog-r1"
    window._nav_cloud_project_catalog = {
        "P-002": {
            "project_name": "Second Project",
            "cost_owner": "Owner B",
            "project_type": "Commercial",
        },
        "P-001": {
            "project_name": "First Project",
            "cost_owner": "Owner A",
            "project_type": "Residential",
        },
    }

    dialog = window._v2_build_summary_display_filter_dialog()
    owner_list = dialog.findChild(QListWidget, "summary_display_owner_list")
    type_list = dialog.findChild(QListWidget, "summary_display_type_list")
    project_list = dialog.findChild(QListWidget, "summary_display_project_list")

    assert [owner_list.item(i).text() for i in range(owner_list.count())] == [
        "Owner A",
        "Owner B",
    ]
    assert [type_list.item(i).text() for i in range(type_list.count())] == [
        "Commercial",
        "Residential",
    ]
    assert [project_list.item(i).text() for i in range(project_list.count())] == [
        "First Project",
        "Second Project",
    ]
    assert [
        project_list.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(project_list.count())
    ] == ["P-001", "P-002"]


def test_cost_summary_applies_device_local_column_preferences(loaded_window):
    window = loaded_window
    window._v2_hidden_keys_by_mode[ViewMode.COST_SUMMARY.value] = {
        "summary_budget_amount"
    }
    window._v2_local_display_pref_set(
        "hidden_columns_by_mode",
        {ViewMode.COST_SUMMARY.value: ["summary_budget_amount"]},
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)

    assert "summary_budget_amount" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]


def test_cost_summary_permission_denies_edit_visibility_and_save(
    loaded_window,
    monkeypatch,
    qapp,
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window.session.apply_login(user_id="cost-summary-guest", roles=("guest",))
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_profiles(
            user_id, org_id, display_name, email, status, created_at, updated_at
        ) VALUES('local', 'local', 'Read Only Local', 'local@example.test', 'active', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_roles(
            user_id, org_id, role, created_at, updated_at, is_deleted
        ) VALUES('local', 'local', 'guest', '1', '1', 0)
        """
    )
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'RO-1', 'Read Only Project', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at
        ) VALUES('local', 'RO-1', '是', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_project_permissions(
            user_id, org_id, project_id, can_view, can_edit_profile,
            can_edit_mapping, can_import_budget, can_edit_contracts,
            can_generate_reports, created_at, updated_at, is_deleted
        ) VALUES('local', 'local', 'RO-1', 1, 0, 0, 0, 0, 0, '1', '1', 0)
        """
    )

    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="RO-1",
                section="confirmed",
                values={
                    "summary_project_id": "RO-1",
                    "summary_project_name": "Read Only Project",
                    "summary_pending_cost": 100.0,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            read_models.ReadModelViewResult(
                view=api_view, source="api_live", snapshot_version="cost_summary:permission-denied"
            )
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_business_permission_snapshot_for_desktop",
        lambda _db, _cloud, *, user_id, project_uids: _permission_snapshot_result(
            read_models,
            user_id=user_id,
            project_uids=project_uids,
            allowed=False,
            reason="api denied",
        ),
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_permission_snapshot_state") == "ready",
    )
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "RO-1")
    assert "summary_pending_cost" not in row.editable_override

    window._v2_on_cell_edited(row.row_id, "summary_pending_cost", "", "99")
    saved = db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='RO-1' AND field_key='override_pending_cost'
        """
    )
    assert saved is None


def test_cost_summary_modify_details_formatter_shows_formula_lineage(loaded_window, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.db import FlowTransactionDAO, SettingsDAO

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    db = window._costflow_db
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'LINE-1', 'Lineage Project', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at
        ) VALUES('local', 'LINE-1', '是', '1', '1')
        """
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "201",
                "source_key": "speed_lark",
                "source_row": 201,
                "sw_project_addr": "LINE-1",
                "recognized_project_id": "LINE-1",
                "recognized_project_name": "Lineage Project",
                "recognized_project_state": "confirmed",
                "recognized_project_method": "exact_id",
                "amount": 75,
                "flow_type": "Speed Lark",
                "status": "Approved",
            }
        ],
    )
    db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('201-L1', 201, NULL, 1, 0, 'LINE-1', 75, 1)
        """
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "LINE-1")
    lineage = row.raw_cells["lineage"]["summary_paid_amount"]

    text = window._v2_format_modify_details_payload(
        {"details": {"kind": "formula", "field_key": "summary_paid_amount", "lineage": lineage}}
    )

    assert "公式：" in text
    assert "参与拆分行：" in text

    mapping_payload = {
        "details": {
            "kind": "formula",
            "field_key": "summary_paid_amount",
            "lineage": {
                "formula": "paid + approved",
                "value": "75.00",
                "inputs": {"paid": "25.00", "approved": "50.00"},
                "included_split_row_ids": ["201-L1"],
            },
        }
    }
    try:
        set_language("zh")
        zh_text = window._v2_format_modify_details_payload(mapping_payload)
        set_language("en")
        en_text = window._v2_format_modify_details_payload(mapping_payload)
    finally:
        set_language(previous_language)
    assert "公式：paid + approved" in zh_text
    assert "Formula: paid + approved" in en_text
    assert "201-L1" in zh_text and "201-L1" in en_text
    assert "summary_paid_amount" not in zh_text
    assert "summary_paid_amount" not in en_text
    assert "类型：formula" not in zh_text
    assert "Type: formula" not in en_text


def test_project_info_view_edits_profile_fields(loaded_window, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.db import SettingsDAO
    from costflow.views.grid import GridChoice

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PINFO-1', 'Project Info Smoke', '1', '1')
        """
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    model = window._v2_dyn_grid.grid_model()
    column_keys = [col.key for col in model.columns()]
    for key in (
        "project_info_project_id",
        "project_info_project_name",
        "project_info_area_type",
        "project_info_house_type",
        "project_info_main_living_area",
        "project_info_building_area",
    ):
        assert key in column_keys

    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PINFO-1")
    assert "project_info_area_type" in row.editable_override
    window._v2_on_cell_edited(row.row_id, "project_info_house_type", "", "Single Family")
    try:
        set_language("en")
        row_index = model.row_for_id(row.row_id)
        column_index = next(
            index
            for index, column in enumerate(model.columns())
            if column.key == "project_info_area_type"
        )
        assert row_index is not None
        assert model.setData(
            model.index(row_index, column_index),
            GridChoice("Living Area", "living_area"),
            Qt.ItemDataRole.EditRole,
        )
    finally:
        set_language(previous_language)

    saved = window._costflow_db.fetchone(
        """
        SELECT house_type, area_type FROM cloud_project_profile
        WHERE org_id='local' AND project_id='PINFO-1'
        """
    )
    assert saved["house_type"] == "Single Family"
    assert saved["area_type"] == "living_area"


def test_project_info_area_edit_refreshes_cost_summary_metric(loaded_window):
    from costflow.db import SettingsDAO

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    db = window._costflow_db
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'AREA-1', 'Area Smoke', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at
        ) VALUES('local', 'AREA-1', '是', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_budget_rows(
            id, org_id, project_id, scope_cost_code, budget_amount, created_at, updated_at
        ) VALUES('AREA-B1', 'local', 'AREA-1', 'C1', 1000, '1', '1')
        """
    )
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "AREA-1")
    window._v2_on_cell_edited(row.row_id, "project_info_area_type", "建筑面积", "生活面积")
    window._v2_on_cell_edited(row.row_id, "project_info_main_living_area", "", "100")
    window._v2_on_cell_edited(row.row_id, "project_info_main_garage_area", "", "25")

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "AREA-1")
    assert summary.cells["summary_area_type"] == "living_area"
    assert summary.cells["summary_area"] == "100.00"
    assert summary.cells["summary_budget_unit_metric"] == "10.00"
    assert summary.cells["summary_dynamic_unit_metric"] == "10.00"


def test_project_info_custom_columns_preferences_and_formula_details(loaded_window, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.db import SettingsDAO
    from costflow.services.project_views import (
        VIEW_PROJECT_INFO,
        CustomColumnService,
    )

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    db = window._costflow_db
    db.execute(
        """
        INSERT INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PINFO-CUSTOM', 'Project Info Custom', '1', '1')
        ON CONFLICT(org_id, project_id) DO NOTHING
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, main_living_area, main_garage_area, created_at, updated_at
        ) VALUES('local', 'PINFO-CUSTOM', 80, 20, '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            main_living_area=80, main_garage_area=20, updated_at='1'
        """
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    window._v2_add_project_info_custom_column("Reviewer Note", "custom_project_info_note")
    assert "custom_project_info_note" in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]

    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PINFO-CUSTOM")
    window._v2_on_cell_edited(row.row_id, "custom_project_info_note", "", "Checked")
    saved_cell = db.fetchone(
        """
        SELECT value FROM cloud_custom_cell_values
        WHERE org_id='local' AND view_key='project_info'
          AND row_key='PINFO-CUSTOM' AND column_key='custom_project_info_note'
        """
    )
    assert saved_cell["value"] == "Checked"

    text = window._v2_format_modify_details_payload(
        {
            "details": {
                "kind": "formula",
                "field_key": "project_info_building_area",
                "lineage": row.raw_cells["lineage"]["project_info_building_area"],
            }
        }
    )
    assert "公式：" in text
    assert "main_building_area" in text

    window._v2_set_project_info_column_hidden("custom_project_info_note", True)
    assert "custom_project_info_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    hidden_by_mode = window._v2_local_display_pref_get("hidden_columns_by_mode", {})
    assert "custom_project_info_note" in hidden_by_mode[ViewMode.PROJECT_INFO.value]

    window._v2_set_project_info_column_hidden("custom_project_info_note", False)
    assert "custom_project_info_note" in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]

    window._v2_soft_delete_project_info_custom_column("custom_project_info_note")
    assert "custom_project_info_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    deleted = CustomColumnService(db).list_columns(VIEW_PROJECT_INFO, include_deleted=True)
    assert next(item for item in deleted if item["column_key"] == "custom_project_info_note")[
        "is_deleted"
    ]

    window._v2_restore_project_info_custom_column("custom_project_info_note")
    assert "custom_project_info_note" in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]


def test_project_info_applies_device_local_column_preferences(loaded_window):
    window = loaded_window
    window._v2_hidden_keys_by_mode[ViewMode.PROJECT_INFO.value] = {
        "project_info_roof_area"
    }
    window._v2_local_display_pref_set(
        "hidden_columns_by_mode",
        {ViewMode.PROJECT_INFO.value: ["project_info_roof_area"]},
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    assert "project_info_roof_area" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]


def test_project_info_permission_denies_edit_visibility_and_save(loaded_window):
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(SETTING_BUSINESS_API_READ_MODELS, "0")
    window.session.apply_login(user_id="pinfo-guest", roles=("guest",))
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_profiles(
            user_id, org_id, display_name, email, status, created_at, updated_at
        ) VALUES(
            'pinfo-guest', 'local', 'Read Only Guest',
            'pinfo-guest@example.test', 'active', '1', '1'
        )
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_roles(
            user_id, org_id, role, created_at, updated_at, is_deleted
        ) VALUES('pinfo-guest', 'local', 'guest', '1', '1', 0)
        """
    )
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PINFO-RO', 'Project Info Read Only', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_project_permissions(
            user_id, org_id, project_id, can_view, can_edit_profile,
            can_edit_mapping, can_import_budget, can_edit_contracts,
            can_generate_reports, created_at, updated_at, is_deleted
        ) VALUES(
            'pinfo-guest', 'local', 'PINFO-RO',
            1, 0, 0, 0, 0, 0, '1', '1', 0
        )
        """
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PINFO-RO")
    assert "project_info_house_type" not in row.editable_override
    col_index = [col.key for col in window._v2_dyn_grid.grid_model().columns()].index(
        "project_info_house_type"
    )
    model_index = window._v2_dyn_grid.grid_model().index(_grid_rows(window).index(row), col_index)
    assert not (window._v2_dyn_grid.grid_model().flags(model_index) & Qt.ItemFlag.ItemIsEditable)

    window._v2_on_cell_edited(row.row_id, "project_info_house_type", "", "Should Not Save")
    saved = db.fetchone(
        """
        SELECT house_type FROM cloud_project_profile
        WHERE org_id='local' AND project_id='PINFO-RO'
        """
    )
    assert saved is None


def test_project_mapping_editor_commits_service_layer(loaded_window, monkeypatch, qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtWidgets import QDialog, QListWidget, QPushButton

    from costflow.db import FlowTransactionDAO, SettingsDAO, SyncQueueDAO
    from costflow.project_map import Project, ProjectIndex, VendorIndex

    window = loaded_window
    db = window._costflow_db
    monkeypatch.setenv("COSTFLOW_BUSINESS_API_READ_MODELS", "0")
    SettingsDAO(db).set("cloud.business_api_read_models", "0")
    from costflow.services.business_api_client import ConditionalReadResult

    class _MappingClient:
        def __init__(self):
            self.commits = []

        def is_available(self):
            return True

        def read_project_mapping(self, token):
            return ConditionalReadResult(
                {"payload": {"mapping": {"source_project_token": token, "revision": 4}}},
                200,
                "mapping-v4",
                False,
            )

        def commit_mutation(self, payload):
            self.commits.append(payload)
            return {
                "authoritative": {
                    "mapping": {
                        "source_project_token": payload["entity_id"],
                        "project_id": payload["payload"].get("project_id", ""),
                        "revision": 5,
                    }
                },
                "affected_sources": [{"record_key": "PMAP-FLOW-1"}],
                "projection_refresh": {"output_revision": 5},
            }

    mapping_client = _MappingClient()
    monkeypatch.setattr(window, "_v2_project_mapping_business_api_client", lambda: mapping_client)
    window._costflow_projects = ProjectIndex([Project(project_id="AUTO-1", name="Raw Token")])
    window._costflow_vendors = VendorIndex([])
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PMAP-1', 'Project Mapping Smoke', '1', '1')
        """
    )
    window._costflow_db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at
        ) VALUES('local', 'PMAP-1', '是', '1', '1')
        """
    )
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'AUTO-1', 'Raw Token', '1', '1')
        """
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "PMAP-FLOW-1",
                "source_key": "speed_lark",
                "source_row": 201,
                "sw_project_addr": "Raw Token",
                "recognized_project_id": "PMAP-1",
                "recognized_project_name": "Project Mapping Smoke",
                "recognized_project_state": "manual_override",
                "recognized_project_method": "manual",
                "amount": 800,
            }
        ],
    )
    FlowTransactionDAO(db).update_project_recognition(
        "PMAP-FLOW-1",
        project_id="PMAP-1",
        project_name="Project Mapping Smoke",
        state="manual_override",
        method="manual",
        score=1.0,
    )

    monkeypatch.delenv("COSTFLOW_BUSINESS_API_READ_MODELS", raising=False)
    SettingsDAO(db).set("cloud.business_api_read_models", "1")

    warnings = window._v2_commit_project_mapping_service_changes(
        "PMAP-1",
        {"raw token": "Raw Token"},
        {},
        {"raw token": "PMAP-1"},
    )

    assert warnings == []
    mapping = window._costflow_db.fetchone(
        """
        SELECT project_id, mapping_state FROM cloud_project_mapping
        WHERE org_id='local' AND source_project_token='Raw Token'
        """
    )
    assert mapping is None
    assert SyncQueueDAO(db).pending(limit=10) == []
    assert mapping_client.commits[0]["operation"] == "bind"
    assert mapping_client.commits[0]["entity_type"] == "project_mapping"
    assert mapping_client.commits[0]["base_revision"] == 4
    assert mapping_client.commits[0]["payload"] == {"project_id": "PMAP-1"}
    flow_row = window._costflow_db.fetchone(
        """
        SELECT recognized_project_id, recognized_project_state, recognized_project_method
        FROM flow_transactions
        WHERE record_key='PMAP-FLOW-1'
        """
    )
    assert flow_row["recognized_project_id"] == "PMAP-1"
    assert flow_row["recognized_project_state"] == "manual_override"

    restore_warnings = window._v2_commit_project_mapping_service_changes(
        "PMAP-1",
        {"raw token": "Raw Token"},
        {"raw token": "PMAP-1"},
        {},
    )
    assert restore_warnings == []
    restored_flow_row = window._costflow_db.fetchone(
        """
        SELECT recognized_project_id, recognized_project_method
        FROM flow_transactions
        WHERE record_key='PMAP-FLOW-1'
        """
    )
    assert restored_flow_row["recognized_project_id"] == "PMAP-1"
    assert restored_flow_row["recognized_project_method"] == "manual"
    assert mapping_client.commits[1]["operation"] == "restore_automatic"
    audit_count = window._costflow_db.fetchone(
        """
        SELECT COUNT(*) AS count FROM audit_log
        WHERE entity_type='project_mapping' AND entity_key='Raw Token'
        """
    )["count"]
    assert audit_count == 0

    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView

    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="PMAP-1",
                section="confirmed",
                values={
                    "summary_project_id": "PMAP-1",
                    "summary_project_name": "Project Mapping Smoke",
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda *_a, **_k: read_models.ReadModelViewResult(view=api_view, source="api_live"),
    )
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    window._v2_apply_summary_display_filter(project_ids={"PMAP-1"}, persist=False)
    summary_row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PMAP-1")

    try:
        set_language("en")
        window._v2_retranslate_ui()

        captured_dialogs = []
        original_exec = QDialog.exec

        def capture_exec(dialog, *args, **kwargs):
            captured_dialogs.append(dialog)
            return QDialog.DialogCode.Rejected

        QDialog.exec = capture_exec
        try:
            window._v2_open_mapping_editor(summary_row.row_id)
            assert _wait_until(qapp, lambda: bool(captured_dialogs))
        finally:
            QDialog.exec = original_exec
        assert captured_dialogs
        mapping_dialog = captured_dialogs[-1]
        assert (
            mapping_dialog.windowTitle()
            == 'Edit mapping tokens for project "Project Mapping Smoke"'
        )
        assert mapping_dialog.findChildren(QListWidget)
        label_texts = {
            label.text() for label in mapping_dialog.findChildren(QLabel) if label.text()
        }
        assert "Tokens currently in this project (uncheck = remove from project):" in label_texts
        assert "Tokens in other projects (check = reroute to this project):" in label_texts
        assert any(
            text.startswith("Project [Project Mapping Smoke] currently contains 1 tokens.")
            for text in label_texts
        )
        search = mapping_dialog.findChild(QLineEdit)
        assert search is not None
        assert (
            search.placeholderText() == "Search token (supports Chinese and English fragments)..."
        )
        button_texts = {button.text() for button in mapping_dialog.findChildren(QPushButton)}
        assert {
            "Show unmatched tokens only",
            "Show low-confidence tokens only",
            "View affected flow details",
            "Restore automatic recognition",
            "Apply and refresh",
            "Cancel",
        } <= button_texts

        opened = []
        original_open_mapping_editor = window._v2_open_mapping_editor
        window._v2_open_mapping_editor = lambda row_id: opened.append(row_id)
        try:
            window._v2_adjust_project_mapping(summary_row.row_id)
        finally:
            window._v2_open_mapping_editor = original_open_mapping_editor
        assert opened == [summary_row.row_id]
    finally:
        set_language(previous_language)
        window._v2_retranslate_ui()


def test_non_cloud_project_mapping_client_keeps_legacy_reference_seam(
    loaded_window,
    monkeypatch,
):
    window = loaded_window
    window._v2_cloud_runtime = None
    monkeypatch.setattr(
        "costflow.services.business_api_client.build_business_api_client_from_cloud",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("non-cloud seam must not construct an authority client")
        ),
    )

    assert window._v2_project_mapping_business_api_client() is None


def test_project_mapping_picker_saves_hidden_uid_not_display_number(
    loaded_window,
    monkeypatch,
):
    from PyQt6.QtWidgets import QInputDialog

    from costflow.project_map import Project, ProjectIndex

    window = loaded_window
    row = SimpleNamespace(
        row_id="unconfirmed-project-row",
        raw_cells={"raw_tokens": ["Raw Project Token"]},
        cells={"summary_project_name": "Raw Project Token"},
    )
    window._costflow_projects = ProjectIndex(
        [
            Project(
                project_id="hidden-project-uid",
                project_number="DISPLAY-9",
                name="Project Name",
            )
        ]
    )
    monkeypatch.setattr(window, "_v2_grid_row_by_id", lambda _row_id: row)
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(lambda *_args, **_kwargs: ("DISPLAY-9  Project Name", True)),
    )
    saved: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window,
        "_v2_save_project_alias",
        lambda raw_token, project_uid: saved.append((raw_token, project_uid)),
    )
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda: None)

    window._v2_adjust_project_mapping(row.row_id)

    assert saved == [("Raw Project Token", "hidden-project-uid")]


def test_cloud_project_mapping_editor_uses_one_verified_batch_and_zero_sqlite_reads(
    loaded_window,
    monkeypatch,
    qapp,
):
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    target_row = SimpleNamespace(
        row_id="P1",
        raw_cells={
            "summary_project_id": "P1",
            "summary_source_project_tokens": ["Token One"],
        },
        cells={"summary_project_name": "Project One"},
    )
    other_row = SimpleNamespace(
        row_id="P2",
        raw_cells={
            "summary_project_id": "P2",
            "summary_source_project_tokens": ["Token Two"],
        },
        cells={"summary_project_name": "Project Two"},
    )

    class _Model:
        def rows(self):
            return (target_row, other_row)

    class _Grid:
        def grid_model(self):
            return _Model()

    window._v2_dyn_grid = _Grid()
    window._v2_cloud_runtime = object()
    monkeypatch.setattr(window, "_v2_cost_summary_mapping_allowed", lambda _key: True)
    monkeypatch.setattr(window, "_v2_get_cost_summary_token_overrides", lambda: {})

    calls = []
    frozen = MappingProxyType(
        {
            "token one": MappingProxyType(
                {
                    "source_project_token": "Token One",
                    "mapping_state": "manual_override",
                    "mapping_method": "manual",
                    "confidence": 1,
                    "flow_count": 2,
                    "split_amount_total": 25,
                }
            ),
            "token two": MappingProxyType(
                {
                    "source_project_token": "Token Two",
                    "mapping_state": "unmatched",
                    "mapping_method": "system",
                    "confidence": 0,
                    "flow_count": 1,
                    "split_amount_total": 10,
                }
            ),
        }
    )

    def load_snapshot(_db, _cloud, *, source_project_tokens):
        calls.append(source_project_tokens)
        return read_models.ProjectMappingSnapshotReadResult(
            metadata=frozen,
            source="api_live",
            snapshot_version="project_mappings:4:abcdef",
            canonical_hash="a" * 64,
        )

    monkeypatch.setattr(read_models, "load_project_mapping_snapshot_for_desktop", load_snapshot)
    opened = []
    monkeypatch.setattr(
        QDialog,
        "exec",
        lambda dialog: opened.append(dialog) or QDialog.DialogCode.Rejected,
    )
    window._costflow_db.enable_cloud_authority_write_guard()

    window._v2_open_mapping_editor(target_row.row_id)
    assert _wait_until(qapp, lambda: bool(opened))

    counters = window._costflow_db.cloud_authority_runtime_counters()
    assert calls == [("Token One", "Token Two")]
    assert len(opened) == 1
    assert counters["shared_business_reads"] == 0
    assert counters["shared_business_writes"] == 0
    assert counters["local_fallback_attempts"] == 0


def test_cloud_project_mapping_editor_fails_visibly_before_dialog_without_sqlite(
    loaded_window,
    monkeypatch,
    qapp,
    request,
):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    target_row = SimpleNamespace(
        row_id="summary-P1",
        raw_cells={
            "project_key": "P1",
            "project_id": "P1",
            "project_name": "Project One",
            "filter_names": ["Token One"],
        },
        cells={"summary_project_name": "Project One"},
    )

    class _Model:
        def rows(self):
            return (target_row,)

    class _Grid:
        def grid_model(self):
            return _Model()

    window._v2_dyn_grid = _Grid()
    window._v2_cloud_runtime = object()
    monkeypatch.setattr(window, "_v2_cost_summary_mapping_allowed", lambda _key: True)
    monkeypatch.setattr(window, "_v2_get_cost_summary_token_overrides", lambda: {})
    monkeypatch.setattr(
        read_models,
        "load_project_mapping_snapshot_for_desktop",
        lambda *_args, **_kwargs: read_models.ProjectMappingSnapshotReadResult(
            metadata=MappingProxyType({}),
            source=read_models.API_UNAVAILABLE_SOURCE,
            diagnostic="snapshot hash mismatch",
        ),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, message: warnings.append((title, message))),
    )
    monkeypatch.setattr(
        QDialog,
        "exec",
        lambda _dialog: (_ for _ in ()).throw(AssertionError("dialog must not open")),
    )
    window._costflow_db.enable_cloud_authority_write_guard()

    window._v2_open_mapping_editor(target_row.row_id)
    assert _wait_until(qapp, lambda: bool(warnings))

    counters = window._costflow_db.cloud_authority_runtime_counters()
    assert warnings
    assert "无法加载项目映射数据" in warnings[0][1]
    assert "诊断编号" in warnings[0][1]
    assert "snapshot hash mismatch" not in warnings[0][1]
    assert counters["shared_business_reads"] == 0
    assert counters["shared_business_writes"] == 0
    assert counters["local_fallback_attempts"] == 0


def test_project_mapping_auth_failures_invalidate_the_cloud_session(
    loaded_window,
    monkeypatch,
):
    from costflow.services.business_api_client import BusinessApiAuthError
    from costflow.services.cloud_runtime import CloudRuntimeAuthError
    from costflow.workers.business_api_read_worker import ReadGenerationGuard

    window = loaded_window
    lost = []
    warnings = []
    monkeypatch.setattr(window, "_v2_on_cloud_session_lost", lost.append)
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *_args: warnings.append(_args)),
    )

    read_guard = ReadGenerationGuard()
    read_generation = read_guard.begin()
    window._v2_project_mapping_read_guard = read_guard
    window._v2_on_project_mapping_snapshot_failed(
        read_generation,
        BusinessApiAuthError("expired mapping read"),
    )

    mutation_guard = ReadGenerationGuard()
    mutation_generation = mutation_guard.begin()
    mutation_worker = object()
    aborted = []
    window._v2_project_mapping_mutation_guard = mutation_guard
    window._v2_project_mapping_mutation_worker = mutation_worker
    window._v2_project_mapping_mutation_context = {
        "generation": mutation_generation,
        "worker": mutation_worker,
        "completed": lambda _result: None,
        "failed": lambda error: (_ for _ in ()).throw(
            AssertionError(f"auth failure reached ordinary failure callback: {error}")
        ),
        "aborted": aborted.append,
    }
    window._v2_on_project_mapping_mutation_failed(
        mutation_generation,
        CloudRuntimeAuthError("expired mapping write", code="token_expired"),
    )

    assert len(lost) == 2
    assert isinstance(lost[0], BusinessApiAuthError)
    assert isinstance(lost[1], CloudRuntimeAuthError)
    assert aborted == [{"reason_code": "session_lost", "diagnostics_id": ""}]
    assert warnings == []
    assert window._v2_project_mapping_mutation_worker is None


def test_cloud_project_mapping_never_reads_or_writes_local_overrides(
    loaded_window,
    monkeypatch,
):
    window = loaded_window

    class _TrapCache:
        def get_user_pref(self, *_args, **_kwargs):
            raise AssertionError("cloud mapping must not read a device-local business override")

        def set_user_pref(self, *_args, **_kwargs):
            raise AssertionError("cloud mapping must not write a device-local business override")

    monkeypatch.setattr(window, "_v2_business_api_mode", lambda: True)
    monkeypatch.setattr(window, "_costflow_cache", _TrapCache())

    assert window._v2_get_cost_summary_token_overrides() == {}
    window._v2_set_cost_summary_token_overrides({"token one": "P1"})


def test_cloud_project_mapping_apply_is_async_and_refreshes_authority(
    loaded_window,
    monkeypatch,
    qapp,
):
    window = loaded_window
    target_row = SimpleNamespace(
        row_id="summary-P1",
        raw_cells={
            "project_key": "P1",
            "project_id": "P1",
            "project_name": "Project One",
            "filter_names": ["Token One"],
        },
        cells={"summary_project_name": "Project One"},
    )
    other_row = SimpleNamespace(
        row_id="summary-P2",
        raw_cells={
            "project_key": "P2",
            "project_id": "P2",
            "project_name": "Project Two",
            "filter_names": ["Token Two"],
        },
        cells={"summary_project_name": "Project Two"},
    )

    class _Model:
        def rows(self):
            return (target_row, other_row)

    class _Grid:
        def grid_model(self):
            return _Model()

    window._v2_dyn_grid = _Grid()
    monkeypatch.setattr(window, "_v2_business_api_mode", lambda: True)
    monkeypatch.setattr(window, "_v2_get_cost_summary_token_overrides", lambda: {})
    local_override_writes = []
    monkeypatch.setattr(
        window,
        "_v2_set_cost_summary_token_overrides",
        lambda value: local_override_writes.append(value),
    )
    refreshed = []
    refresh_threads = []

    def request_authoritative_view():
        refreshed.append(True)
        refresh_threads.append(QThread.currentThread())

    monkeypatch.setattr(
        window,
        "_v2_request_authoritative_view",
        request_authoritative_view,
    )

    started = threading.Event()
    release = threading.Event()
    mutation_threads = []

    def commit_changes(*_args, **_kwargs):
        mutation_threads.append(QThread.currentThread())
        started.set()
        assert release.wait(3)
        return []

    monkeypatch.setattr(
        window,
        "_v2_commit_project_mapping_service_changes",
        commit_changes,
    )
    metadata = MappingProxyType(
        {
            "token one": MappingProxyType(
                {
                    "source_project_token": "Token One",
                    "project_id": "P1",
                    "mapping_state": "manual_override",
                    "mapping_method": "manual",
                }
            ),
            "token two": MappingProxyType(
                {
                    "source_project_token": "Token Two",
                    "project_id": "P2",
                    "mapping_state": "manual_override",
                    "mapping_method": "manual",
                }
            ),
        }
    )
    captured = []
    monkeypatch.setattr(
        QDialog,
        "exec",
        lambda dialog: captured.append(dialog) or QDialog.DialogCode.Rejected,
    )

    window._v2_show_mapping_editor_from_snapshot(target_row.row_id, metadata)
    dialog = captured[-1]
    own_list = dialog.findChildren(QListWidget)[0]
    own_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    apply_button = next(
        button
        for button in dialog.findChildren(QPushButton)
        if button.text() in {"应用并刷新", "Apply and refresh"}
    )

    apply_button.click()
    assert _wait_until(qapp, started.is_set)
    assert not dialog.isEnabled()
    assert mutation_threads[0] is not qapp.thread()
    assert refreshed == []
    assert local_override_writes == []

    release.set()
    assert _wait_until(
        qapp,
        lambda: dialog.result() == QDialog.DialogCode.Accepted and refreshed == [True],
    )
    assert refresh_threads == [qapp.thread()]
    assert local_override_writes == []


def test_cloud_right_click_uses_visible_rows_without_extra_permissions_or_local_services(
    loaded_window,
    monkeypatch,
    qapp,
    tmp_path,
):
    from costflow.services.right_click_actions import (
        ACTION_DOWNLOAD,
        ACTION_MODIFY_DETAILS,
        SelectionCell,
        SelectionContext,
        SelectionRow,
    )
    from costflow.views.grid_columns import GridRow
    from tests.test_cloud_download_controls import prepare

    window = loaded_window
    grid, _, _, _ = prepare(window, qapp, monkeypatch, tmp_path)
    monkeypatch.setattr(
        window,
        "_v2_permission_decision",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("extra permission request")),
    )
    monkeypatch.setattr(
        "costflow.services.permissions.PermissionService.__init__",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud right-click reached local PermissionService")
        ),
    )
    monkeypatch.setattr(
        "costflow.services.right_click_actions.RightClickActionService.__init__",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud right-click reached local action service")
        ),
    )
    cell = SelectionCell(
        row_id="cloud-row",
        record_id=-1,
        field_key="amount",
        display_text="10.00",
        record_key="record-1",
        source_key="ramp",
        project_id="project-1",
        flow_url="https://app.ramp.com/details/receipt/one",
        lineage={"formula": "server"},
    )
    row = SelectionRow(
        row_id="cloud-row",
        record_id=-1,
        record_key="record-1",
        source_key="ramp",
        project_id="project-1",
        flow_url=cell.flow_url,
    )
    context = SelectionContext("flow", (cell,), (row,), cell)
    grid.set_rows([GridRow(row_id=row.row_id, record_id=-1, level=0,
        record_key=row.record_key, source_key=row.source_key,
        cells={"flow_url": row.flow_url}, raw_cells={"row_kind": "detail"})])
    window._v2_bind_download_scope(grid, window._v2_cloud_snapshot, complete=True)

    actions = window._v2_cloud_right_click_actions(context)

    assert {action.action_id for action in actions if action.allowed} == {
        ACTION_DOWNLOAD,
        ACTION_MODIFY_DETAILS,
    }


def test_scoped_window_and_right_click_service_integration(loaded_window, sample_projects):
    from costflow.db import SettingsDAO

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary_rows = window._v2_dyn_grid.grid_model().rows()
    summary_row = summary_rows[0]

    assert window._v2_filter_status is not None
    assert window._v2_clear_filters_btn is not None
    assert window._v2_clear_header_filters_btn is not None
    assert window._v2_view_filters_btn is not None

    # 条 6: 成本汇总视角右键不再提供 翻译/下载/AI/修改详情 标准动作(那里用不上)。
    actions = window._v2_right_click_service_actions(
        summary_row.row_id,
        "summary_total_paid",
    )
    assert {action.action_id for action in actions} == set()

    values = window._v2_grid_row_values_for_context(summary_row.row_id)
    project_id = str(values.get("summary_project_id") or "").strip()
    if not project_id and str(summary_row.row_id).startswith("summary-"):
        project_id = str(summary_row.row_id)[len("summary-") :].strip()
    scoped_rows = window._v2_scoped_summary_rows("project_id", project_id)
    assert scoped_rows
    for row in scoped_rows:
        row_project_id = str(row.raw_cells.get("summary_project_id") or "").strip()
        row_key = str(row.row_id).removeprefix("summary-").strip()
        assert row_project_id == project_id or row_key == project_id

    dlg = window._v2_open_scoped_project_window(summary_row.row_id)
    assert dlg is not None
    assert dlg.windowModality() == Qt.WindowModality.NonModal
    assert dlg.findChild(QLineEdit, "scoped_workbench_filter_edit") is not None
    assert dlg.findChild(QPushButton, "scoped_workbench_hide_column_btn") is not None
    assert dlg.findChild(QPushButton, "scoped_workbench_clear_filters_btn") is not None
    assert dlg.findChild(QPushButton, "scoped_workbench_clear_sorts_btn") is not None
    assert dlg.findChild(QLabel, "scoped_workbench_filter_status") is not None
    assert dlg.findChild(QLabel, "scoped_workbench_sort_status") is not None
    assert dlg.grid.grid_model().rows()
    dlg.set_view_mode(ViewMode.FLOW)
    assert dlg.grid.grid_model().columns()
    dlg.set_view_mode(ViewMode.COST_SUMMARY)

    edited_row = dlg.grid.grid_model().rows()[0]
    edited_project_id = (
        edited_row.raw_cells.get("summary_project_id")
        or edited_row.raw_cells.get("project_id")
        or str(edited_row.row_id).removeprefix("summary-")
    )
    old_value = edited_row.cells.get("summary_pending_cost", "")
    dlg._cell_edited(edited_row.row_id, "summary_pending_cost", old_value, "777")
    saved_override = window._costflow_db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id=? AND field_key='override_pending_cost'
        """,
        (edited_project_id,),
    )
    assert saved_override is None

    selected = [
        row.raw_cells.get("summary_project_id")
        or row.cells.get("summary_project_id")
        or str(row.row_id).removeprefix("summary-")
        for row in summary_rows
        if str(row.row_id).startswith("summary-")
    ][:2]
    assert len(selected) == 2
    for idx, pid in enumerate(selected):
        window._costflow_db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', ?, ?, '1', '1')
            ON CONFLICT(org_id, project_id) DO UPDATE SET
                project_name=excluded.project_name,
                updated_at='1',
                is_deleted=0
            """,
            (pid, f"Scoped Project {idx + 1}"),
        )
        window._costflow_db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, project_type, cost_owner, created_at, updated_at
            ) VALUES('local', ?, ?, ?, '1', '1')
            ON CONFLICT(org_id, project_id) DO UPDATE SET
                project_type=excluded.project_type,
                cost_owner=excluded.cost_owner,
                updated_at='1',
                is_deleted=0
            """,
            (pid, f"Scoped Type {idx + 1}", f"Scoped Owner {idx + 1}"),
        )
    owner_dlg = window._v2_open_scoped_cost_summary_window(
        "cost_owner",
        "Scoped Owner 1",
        scope_keys=("Scoped Owner 1", "Scoped Owner 2"),
    )
    assert owner_dlg is not None
    owner_projects = {
        row.raw_cells.get("summary_project_id") for row in owner_dlg.grid.grid_model().rows()
    }
    assert set(selected).issubset(owner_projects)
    type_dlg = window._v2_open_scoped_cost_summary_window(
        "project_type",
        "Scoped Type 1",
        scope_keys=("Scoped Type 1", "Scoped Type 2"),
    )
    assert type_dlg is not None
    type_projects = {
        row.raw_cells.get("summary_project_id") for row in type_dlg.grid.grid_model().rows()
    }
    assert set(selected).issubset(type_projects)

    from costflow.services.project_views import ColumnPreferenceService
    from costflow.services.scoped_views import scoped_column_view_key

    first_col = dlg.grid.grid_model().columns()[0].key
    dlg.hide_selected_columns(first_col)
    hidden_key = scoped_column_view_key(dlg.scope, ViewMode.COST_SUMMARY)
    persisted = ColumnPreferenceService(window._costflow_db).hidden_columns("local", hidden_key)
    assert first_col in persisted
    dlg2 = window._v2_open_scoped_project_window(summary_row.row_id)
    assert (
        ColumnPreferenceService(window._costflow_db).hidden_columns("local", hidden_key)
        == persisted
    )
    dlg2.close()

    opened = []
    original_open = window._v2_open_scoped_project_window
    window._v2_open_scoped_project_window = lambda row_id: opened.append(row_id)
    try:
        window._v2_on_row_double_clicked(summary_row.row_id, "summary_project_name")
    finally:
        window._v2_open_scoped_project_window = original_open
    assert opened == [summary_row.row_id]


def test_header_menu_sort_and_filter_renders_fewer_rows(loaded_window, sample_projects, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec

    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    before = len(window._v2_dyn_grid.grid_model().rows())
    assert before > 0
    col_key = window._v2_dyn_grid.grid_model().columns()[0].key
    sample_value = str(window._v2_dyn_grid.grid_model().rows()[0].cells.get(col_key, "") or "X")
    window._v2_grid_header_filters = {
        col_key: HeaderFilterSpec(
            column_key=col_key,
            text_mode=TEXT_CONTAINS,
            text_query=sample_value[: max(1, len(sample_value) // 2)],
        )
    }
    window._v2_grid_header_sorts = {col_key: "asc"}
    window._v2_apply_header_filters()
    after = len(window._v2_dyn_grid.grid_model().rows())
    assert after <= before
    assert "排序" in window._v2_sort_status.text()


def test_unified_context_menu_actions_visible(loaded_window, sample_projects, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    row = _record_rows(window)[0]
    col_key = window._v2_dyn_grid.grid_model().columns()[0].key
    extra = window._v2_build_grid_context_extra_sections(
        row.row_id, col_key, grid=window._v2_dyn_grid
    )
    menu = window._v2_build_grid_context_menu(
        window._v2_dyn_grid,
        row.row_id,
        col_key,
        extra_sections=extra,
    )
    labels = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert not any("翻译" in label for label in labels)
    # 条 6: 「查看修改详情/公式来源」已并入「查看单元格历史」, 流程视角右键应有单元格历史、无修改详情。
    assert any("单元格历史" in label for label in labels)
    assert not any("修改详情" in label or "公式来源" in label for label in labels)
    assert not any(action.text() == "统一动作服务" for action in menu.actions())


def test_scoped_window_resolves_project_count_from_ui_overrides(loaded_window, sample_projects):
    import json

    from costflow.db import FlowTransactionDAO, SettingsDAO

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    db = window._costflow_db
    project_id = "SCOPE-UI-1"
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', ?, 'Scoped Override Project', '1', '1')
        """,
        (project_id,),
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, created_at, updated_at
        ) VALUES('local', ?, '', '', '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            project_type='', cost_owner='', updated_at='1'
        """,
        (project_id,),
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "scope-ui-1",
                "source_key": "speed_lark",
                "source_row": 9001,
                "sw_project_addr": project_id,
                "recognized_project_id": project_id,
                "recognized_project_name": "Scoped Override Project",
                "recognized_project_state": "confirmed",
                "amount": 880,
                "flow_type": "Speed Lark",
                "status": "Approved",
            }
        ],
    )
    db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('scope-ui-1-L1', 9001, NULL, 1, 0, ?, 880, 1)
        """,
        (project_id,),
    )
    SettingsDAO(db).set(
        "analysis_overrides",
        json.dumps(
            {
                f"summary-{project_id}": {
                    "summary_project_id": project_id,
                    "summary_cost_owner": "Override Owner",
                    "summary_project_type": "Override Type",
                }
            },
            ensure_ascii=False,
        ),
    )
    from costflow.services.scoped_views import Scope

    scope = Scope("cost_owner", "Override Owner", ("Override Owner",))
    window._v2_prepare_scoped_workbench_data(scope)
    dlg = window._v2_open_scoped_cost_summary_window(
        "cost_owner",
        "Override Owner",
        scope_keys=("Override Owner",),
    )
    assert dlg is not None
    assert len(dlg._project_ids) == 1
    assert project_id in dlg._project_ids
    summary_rows = dlg.grid.grid_model().rows()
    assert summary_rows
    assert not any(str(row.row_id).startswith("summary-unconfirmed:") for row in summary_rows)
    assert summary_rows[0].cells.get("summary_paid_amount", "").strip()
    dlg.set_view_mode(ViewMode.FEE_CATEGORY)
    fee_rows = dlg.grid.grid_model().rows()
    assert fee_rows
    assert any(
        str(
            row.cells.get("fee_incurred_dynamic_cost")
            or row.cells.get("split_amount")
            or ""
        ).strip()
        for row in fee_rows
    )


def test_scoped_window_header_filter_and_context_menu(loaded_window, sample_projects):
    from costflow.db import SettingsDAO
    from costflow.views.excel_header_menu import HeaderFilterSpec

    window = loaded_window
    # This test exercises the widget's local header/filter mechanics.  The
    # default cloud path correctly refuses to open without a verified runtime
    # snapshot (covered by test_scoped_workbench_without_authority_fails_visibly).
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary_row = window._v2_dyn_grid.grid_model().rows()[0]
    dlg = window._v2_open_scoped_project_window(summary_row.row_id)
    assert dlg is not None
    assert dlg._on_header_menu_request is not None
    dlg.search_edit.clear()
    dlg._header_filters().clear()
    dlg._header_sorts().clear()
    dlg.apply_local_filter()
    assert dlg._base_rows
    before = len(dlg.grid.grid_model().rows())
    assert before > 0

    col_key = None
    sample_value = None
    visible_keys = {c.key for c in dlg.grid.grid_model().columns()}
    for row in dlg._base_rows:
        for key in visible_keys:
            val = str(row.cells.get(key, "") or "").strip()
            if val:
                col_key, sample_value = key, val
                break
        if col_key:
            break
    assert col_key and sample_value

    dlg._header_filters()[col_key] = HeaderFilterSpec(
        column_key=col_key,
        selected_values=frozenset({sample_value}),
    )
    dlg.apply_local_filter()
    filtered_rows = dlg.grid.grid_model().rows()
    assert 0 < len(filtered_rows) <= before
    menu = window._v2_build_grid_context_menu(
        dlg.grid,
        filtered_rows[0].row_id,
        col_key,
        view_mode=dlg._mode,
    )
    assert menu.actions()


def test_filter_sort_channel_ui_and_clear(loaded_window, sample_projects, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec

    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    rows = window._v2_dyn_grid.grid_model().rows()
    assert rows
    col_key = window._v2_dyn_grid.grid_model().columns()[0].key
    sample_value = str(rows[0].cells.get(col_key, "") or "SMOKE_FILTER_VALUE")

    window._v2_grid_header_filters = {
        col_key: HeaderFilterSpec(
            column_key=col_key,
            text_mode=TEXT_CONTAINS,
            text_query=sample_value[: max(1, len(sample_value) // 2)],
        )
    }
    window._v2_apply_header_filters()
    assert "表头" in window._v2_filter_status.text() or "筛选：" in window._v2_filter_status.text()

    window._v2_clear_all_view_filters()
    assert not window._v2_grid_header_filters
    assert "表头" not in window._v2_filter_status.text()
    assert "项目" in window._v2_filter_status.text()


def test_english_table_summary_is_not_parsed_as_project_hint(main_window):
    window = main_window
    window._v2_project_select_hint_active = False
    window.lbl_table_hint.setText("Showing 438 rows")

    window._v2_show_project_select_hint(False)

    assert window.lbl_table_hint.text() == "Showing 438 rows"


def test_cell_edit_and_undo(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    target = _record_rows(window)[0]
    record = window._record_by_id(target.record_id)
    original = record.get("remark")

    window._v2_on_cell_edited(target.row_id, "remark", original, "AUTOTEST_REMARK")
    assert record.get("remark") == "AUTOTEST_REMARK"
    assert window._v2_undo_stack.count() == 1

    window._v2_undo_stack.undo()
    assert record.get("remark") == original

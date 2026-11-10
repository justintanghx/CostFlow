from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from PyQt6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

import costflow.i18n_strings  # noqa: F401
from costflow.app.controllers.cloud_authority import _display_value
from costflow.constants import EMPTY_VENDOR_BUCKET_ID
from costflow.services.i18n import (
    current_language,
    debug_snapshot,
    reset_debug_tracking,
    set_language,
    t,
    t_for_language,
)
from costflow.services.payment_timeline import MonthlyPaymentTimeline
from costflow.services.scoped_views import Scope
from costflow.views.ai_cost_analysis_dialog import AICostAnalysisDialog
from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog
from costflow.views.ai_quota_dialog import AiQuotaDialog
from costflow.views.app_widgets import (
    SearchDialog,
    TableViewerDialog,
    V2GridDetachedDialog,
)
from costflow.views.cost_report_widget import CostReportWidget
from costflow.views.grid import _resolve_group
from costflow.views.grid_columns import ViewMode
from costflow.views.grid_context_menu import (
    GridContextMenuRequest,
    GridContextMenuSection,
    populate_standard_grid_context_menu,
)
from costflow.views.payment_widget import PaymentViewWidget
from costflow.views.scoped_workbench_dialog import ScopedWorkbenchDialog
from costflow.views.shell.narrow_view_menu import NarrowViewMenu
from costflow.views.shell.primary_sidebar import PrimarySidebar
from costflow.views.shell.secondary_sidebar import SecondarySidebar
from costflow.views.toolbar import TopToolbar

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SURFACE_MAP = ROOT / "docs" / "architecture" / "i18n_surface_map.md"
FEATURE_MAP_JSON = ROOT / "docs" / "architecture" / "feature_map.json"
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_empty_supplier_semantic_identity_is_translated_only_at_display_boundary() -> None:
    original = current_language()
    try:
        set_language("zh")
        assert _display_value(EMPTY_VENDOR_BUCKET_ID, field_key="supplier_name") == "空收款单位"
        assert (
            _display_value(
                EMPTY_VENDOR_BUCKET_ID,
                field_key="company_standard_description",
            )
            == EMPTY_VENDOR_BUCKET_ID
        )
        assert _display_value(True, field_key="company_business_flag") == "True"
        set_language("en")
        assert _display_value(EMPTY_VENDOR_BUCKET_ID, field_key="supplier_name") == "Empty Payee"
        assert (
            _display_value(
                EMPTY_VENDOR_BUCKET_ID,
                field_key="company_standard_description",
            )
            == EMPTY_VENDOR_BUCKET_ID
        )
        assert _display_value(False, field_key="company_business_flag") == "False"
    finally:
        set_language(original)


def test_cloud_pending_zero_is_visually_blank_but_other_zero_amounts_are_explicit() -> None:
    for key in (
        "summary_pending_cost",
        "subject_unincurred_dynamic_cost",
        "fee_unincurred_dynamic_cost",
    ):
        assert _display_value(0, field_key=key, is_amount=True) == ""
    assert _display_value(0, field_key="flow_amount", is_amount=True) == "0.00"


def test_final_cloud_surface_terms_are_registered_in_both_languages() -> None:
    expected = {
        "view.cost_code": ("科目视角", "Dynamic Cost"),
        "view.off_process_cost": ("无流程成本", "Off-Process Cost"),
        "menu.source_data.row": ("查看该行源数据", "View Source Data for This Row"),
        "menu.source_data.project": (
            "查看该项目源数据",
            "View Source Data for This Project",
        ),
    }
    for key, (zh, en) in expected.items():
        assert t_for_language(key, "zh") == zh
        assert t_for_language(key, "en") == en


def test_language_controls_do_not_leave_chinese_in_english_mode() -> None:
    for key in ("common.lang_toggle_tip", "menu.language"):
        assert not CJK_RE.search(t_for_language(key, "en")), key


def _collect_widget_texts(widget: QWidget) -> list[str]:
    texts: list[str] = [widget.windowTitle()]
    for child in widget.findChildren(QWidget):
        for attr in ("text", "title", "placeholderText", "toolTip"):
            fn = getattr(child, attr, None)
            if callable(fn):
                try:
                    value = fn()
                except TypeError:
                    continue
                if isinstance(value, str) and value:
                    texts.append(value)
        if hasattr(child, "columnCount") and hasattr(child, "horizontalHeaderItem"):
            try:
                for i in range(child.columnCount()):
                    item = child.horizontalHeaderItem(i)
                    if item is not None and item.text():
                        texts.append(item.text())
            except Exception:
                pass
        if hasattr(child, "count") and hasattr(child, "tabText"):
            try:
                for i in range(child.count()):
                    value = child.tabText(i)
                    if isinstance(value, str) and value:
                        texts.append(value)
            except Exception:
                pass
        if hasattr(child, "count") and hasattr(child, "itemText"):
            try:
                for i in range(child.count()):
                    value = child.itemText(i)
                    if isinstance(value, str) and value:
                        texts.append(value)
            except Exception:
                pass
        if hasattr(child, "count") and hasattr(child, "item"):
            try:
                for i in range(child.count()):
                    item = child.item(i)
                    value = item.text() if item is not None and hasattr(item, "text") else ""
                    if isinstance(value, str) and value:
                        texts.append(value)
            except Exception:
                pass
    return texts


def _payment_timeline(pid: str, amount: float = 1.0) -> MonthlyPaymentTimeline:
    return MonthlyPaymentTimeline(
        project_id=pid,
        months=["24M4"],
        by_code={"A": {"24M4": amount}},
        code_total={"A": amount},
    )


def _select_projects(window: Any, projects: list[str]) -> None:
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _collect_grid_header_texts(grid: Any) -> list[str]:
    header = grid.horizontalHeader()
    cols = list(grid.grid_model().columns())
    texts: list[str] = []
    seen_top_groups: set[str] = set()
    for idx, col in enumerate(cols):
        top_group_id = header._top_group_id(idx)
        if top_group_id not in seen_top_groups:
            top = _resolve_group(top_group_id)
            if top is not None and top.label:
                from costflow.views.grid_columns import group_title

                texts.append(group_title(top.group_id, top.label))
            seen_top_groups.add(top_group_id)
        from costflow.views.grid_columns import column_title

        texts.append(column_title(col.key, header._leaf_label_for(col)))
    footer_model = getattr(grid, "_footer_model", None)
    if footer_model is not None and footer_model.rowCount():
        rows = list(footer_model.rows())
        fcols = list(footer_model.columns())
        if rows and fcols:
            footer_text = str(rows[0].cells.get(fcols[0].key, "") or "")
            if footer_text:
                texts.append(footer_text)
    return texts


@pytest.fixture(autouse=True)
def _english_ui():
    from costflow.services.i18n import current_language

    previous_language = current_language()
    set_language("en")
    yield
    set_language(previous_language)


class _QuotaClient:
    def admin_get_quota(self, uid):
        return {
            "daily_limit": 10,
            "monthly_limit": None,
            "daily_used": 3,
            "monthly_used": 20,
            "default_daily": 50,
            "default_monthly": 500,
        }

    def admin_set_quota(self, uid, daily, monthly):
        return {"ok": True}


class _GatewayClient:
    def admin_get_config(self):
        return {
            "config": {
                "vision_providers": "qwen,glm",
                "vision_qwen_model": "qwen-vl-max",
            },
            "env_defaults": {
                "vision_providers": ["glm", "qwen"],
                "chat_providers": ["deepseek", "glm"],
            },
        }

    def admin_key_status(self):
        return {"providers": {"glm": "****1234"}}

    def admin_list_quota(self):
        return {"defaults": {"daily": 50, "monthly": 500, "tasks": ["vision", "chat"]}}

    def admin_set_config(self, key, value):
        return {"ok": True}

    def admin_set_key(self, provider, api_key):
        return {"ok": True}


def _build_toolbar_sidebar_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    request.getfixturevalue("qapp")
    reset_debug_tracking()
    toolbar = TopToolbar()
    texts = [
        toolbar.btn_export.text(),
        toolbar.btn_view_cost_summary.text(),
        toolbar.btn_view_project_info.text(),
        toolbar.btn_view_flow.text(),
        toolbar.btn_view_costcode.text(),
        toolbar.btn_view_supplier.text(),
        toolbar.btn_view_metrics.text(),
        toolbar.btn_view_fee_category.text(),
        toolbar.btn_hide_splits.text(),
        toolbar.btn_export.toolTip(),
        toolbar.label_counter.text(),
    ]
    texts.extend(action.text() for action, _key in toolbar._i18n_actions)

    sidebar = PrimarySidebar(collapsed=False)
    sidebar.retranslate()
    texts.extend([sidebar.lbl_section.text(), sidebar.btn_toggle.toolTip()])
    for btn in sidebar._buttons.values():
        texts.extend([btn.text(), btn.toolTip()])
    return "toolbar + primary sidebar", texts, debug_snapshot()


def _build_top_bar_context_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    from PyQt6.QtWidgets import QMenu

    main_window = request.getfixturevalue("main_window")
    reset_debug_tracking()
    main_window._v2_retranslate_ui()
    reset_debug_tracking()

    top_bar = main_window.menuWidget()
    texts = [top_bar._lang_button.label()]
    texts.extend(btn.label() for btn in top_bar._menu_buttons)
    for btn in top_bar._menu_buttons:
        if btn.menu() is not None:
            texts.extend(action.text() for action in btn.menu().actions() if not action.isSeparator())

    account_menu = main_window._v2_account_btn.menu()
    texts.extend(action.text() for action in account_menu.actions() if not action.isSeparator())
    texts.append(main_window._v2_account_header.text())

    parent = QWidget()
    qmenu = QMenu(parent)
    populate_standard_grid_context_menu(
        qmenu,
        GridContextMenuRequest(
            parent=parent,
            global_pos=parent.mapToGlobal(parent.rect().topLeft()),
            service_actions=(),
            on_service_action=lambda _aid: None,
            copy_fn=lambda: None,
            extra_sections=(
                GridContextMenuSection(
                    actions=[(t("ui.chrome.view_this_contract"), lambda: None, True)]
                ),
            ),
        ),
    )
    texts.extend([action.text() for action in qmenu.actions() if not action.isSeparator()])
    return "top bar + account menu + grid context menu", texts, debug_snapshot()


def _build_budget_workbook_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    main_window = request.getfixturevalue("main_window")
    reset_debug_tracking()
    budget = main_window._v2_budget_workbook
    budget.retranslate()
    texts = [
        budget.btn_import.text(),
        budget.btn_import.toolTip(),
        budget.btn_summary.text(),
        budget.btn_summary.toolTip(),
        budget.btn_jump.text(),
        budget.btn_jump.toolTip(),
        budget.btn_restore.text(),
        budget.btn_restore.toolTip(),
        budget.tabs.tabText(0),
        budget._status.text(),
    ]
    return "budget workbook", texts, debug_snapshot()


def _build_ai_dialogs_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    request.getfixturevalue("qapp")
    reset_debug_tracking()
    quota = AiQuotaDialog(_QuotaClient(), "u1", "Zhang San")
    texts = [quota.windowTitle()]
    for widget in quota.findChildren((QLabel, QPushButton, QLineEdit, QCheckBox)):
        text = getattr(widget, "text", lambda: "")()
        if text:
            texts.append(text)

    gateway = AiGatewayAdminDialog(_GatewayClient())
    texts.append(gateway.windowTitle())
    for widget in gateway.findChildren((QLabel, QPushButton, QLineEdit, QGroupBox)):
        text = getattr(widget, "text", lambda: "")()
        if text:
            texts.append(text)
        title = getattr(widget, "title", lambda: "")()
        if title:
            texts.append(title)
        placeholder = getattr(widget, "placeholderText", lambda: "")()
        if placeholder:
            texts.append(placeholder)
    return "AI gateway + quota dialogs", texts, debug_snapshot()


def _build_ai_cost_actions_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    main_window = request.getfixturevalue("main_window")
    reset_debug_tracking()
    main_window._v2_view_mode = ViewMode.FLOW
    sections = main_window._v2_build_grid_context_extra_sections("1-L0", "amount", grid=None)
    texts = [action[0] for section in sections for action in section.actions]

    dialog = AICostAnalysisDialog(
        rows=[
            {
                "project": "924 Magnolia Dr",
                "code": "03-30-0010",
                "amount": 500.0,
                "location": "室内",
            },
            {
                "project": "924 Magnolia Dr",
                "code": "06-11-0010",
                "amount": 500.0,
                "location": "室外红线场内",
            },
        ],
        flow_amount=1000.0,
        advice="Check contract scope",
        warnings={"out_of_dict": 1, "bad_json": True},
        project_picklist=[("924 Magnolia Dr", "924 Magnolia Dr")],
        cost_code_picklist=[("03-30-0010", "Concrete Slab")],
        record_label="Flow A",
        flow_info={
            "request_no": "REQ-1",
            "desc": "desc",
            "payee": "payee",
            "recognized_payee": "vendor",
            "amount": 1000.0,
        },
    )
    texts.extend(_collect_widget_texts(dialog))
    return "AI cost analysis dialog + extra context actions", texts, debug_snapshot()


def _build_payment_widget_surface(_request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    _request.getfixturevalue("qapp")
    reset_debug_tracking()
    widget = PaymentViewWidget()
    data = {f"P{i:02d}": _payment_timeline(f"P{i:02d}") for i in range(30)}
    names = {f"P{i:02d}": f"Project {i:02d}" for i in range(30)}
    widget.load(data, project_names=names, desc_by_code={"A": "Steel"})
    return "payment widget", _collect_widget_texts(widget), debug_snapshot()


def _build_report_widget_surface(_request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    _request.getfixturevalue("qapp")
    reset_debug_tracking()
    report = CostReportWidget()
    report.load_snapshots(
        [
            {
                "id": "snap-2",
                "label": "Snapshot B",
                "created_at": "1718116200",
                "author": "Alice",
                "total_dynamic": 2500.0,
                "project_name": "Project Beta",
            },
            {
                "id": "snap-1",
                "label": "Snapshot A",
                "created_at": "1718033400",
                "author": "Bob",
                "total_dynamic": 1200.0,
                "project_name": "Project Alpha",
            },
        ]
    )
    report.retranslate()
    return "cost report widget registry seam", _collect_widget_texts(report), debug_snapshot()


def _build_scoped_workbench_surface(
    request: Any,
) -> tuple[str, list[str], dict[str, list[str]]]:
    main_window = request.getfixturevalue("main_window")
    set_language("zh")
    reset_debug_tracking()
    dlg = ScopedWorkbenchDialog(
        main_window._costflow_db,
        Scope("cost_owner", "Owner A", ("Owner A",)),
    )
    dlg.deleteLater()
    dlg.search_edit.setText("alpha")
    set_language("en")
    return "scoped workbench dialog", _collect_widget_texts(dlg), debug_snapshot()


def _build_cost_summary_scope_entry_surface(
    request: Any,
) -> tuple[str, list[str], dict[str, list[str]]]:
    from costflow.app.controllers import analysis as analysis_module

    window = request.getfixturevalue("loaded_window")
    monkeypatch = request.getfixturevalue("monkeypatch")
    window._costflow_db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, created_at, updated_at
        ) VALUES('local', 'SCOPED-I18N-1', 'Scoped Type', 'Scoped Owner', '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            project_type=excluded.project_type,
            cost_owner=excluded.cost_owner,
            updated_at='1',
            is_deleted=0
        """
    )
    window._v2_summary_display_filter = {"project_id": {"SCOPED-I18N-1"}}
    set_language("en")
    window._v2_retranslate_ui()
    reset_debug_tracking()
    window._v2_rebuild_summary_project_menu()

    texts = [window._v2_summary_filter_btn.text(), window._v2_summary_project_btn.text()]
    texts.extend(
        action.text()
        for action in window._v2_summary_project_btn.menu().actions()
        if not action.isSeparator()
    )

    captured: dict[str, list[str]] = {}

    def fake_exec(dialog):
        captured["texts"] = _collect_widget_texts(dialog)
        return 0

    monkeypatch.setattr(analysis_module.QDialog, "exec", fake_exec)
    window._v2_open_scoped_cost_owner_picker()
    texts.extend(captured.get("texts", []))
    return "cost summary scope entry menu", texts, debug_snapshot()


def _build_main_grid_views_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    window = request.getfixturevalue("loaded_window")
    projects = request.getfixturevalue("sample_projects")
    _select_projects(window, projects)
    reset_debug_tracking()
    texts: list[str] = []
    for mode in (
        ViewMode.FLOW,
        ViewMode.COST_SUMMARY,
        ViewMode.PROJECT_INFO,
        ViewMode.COST_CODE,
        ViewMode.SUPPLIER,
        ViewMode.CONTRACT_LEDGER,
        ViewMode.OFF_PROCESS_COST,
    ):
        window._v2_on_view_mode_changed(mode)
        texts.append(window._v2_current_view_label())
        texts.extend(
            [
                window._v2_filter_status.text(),
                window._v2_sort_status.text(),
                window._v2_grid_summary_bar.text(),
                window._v2_filter_status.toolTip(),
                window._v2_sort_status.toolTip(),
            ]
        )
        texts.extend(_collect_grid_header_texts(window._v2_dyn_grid))
        rows = list(window._v2_dyn_grid.grid_model().rows())
        cols = list(window._v2_dyn_grid.grid_model().columns())
        target_row = next((row for row in rows if getattr(row, "row_id", None) is not None), None)
        if target_row is not None and cols:
            col_key = cols[0].key
            extra = window._v2_build_grid_context_extra_sections(
                target_row.row_id, col_key, grid=window._v2_dyn_grid
            )
            menu = window._v2_build_grid_context_menu(
                window._v2_dyn_grid,
                target_row.row_id,
                col_key,
                view_mode=mode,
                extra_sections=extra,
            )
            texts.extend(action.text() for action in menu.actions() if not action.isSeparator())
    return "main grid multi-view surface", texts, debug_snapshot()


def _build_master_toolbar_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    window = request.getfixturevalue("loaded_window")
    reset_debug_tracking()
    toolbar = window._v2_top_toolbar
    texts: list[str] = []
    for mode in (
        ViewMode.PROJECT_INFO,
        ViewMode.SUPPLIER,
        ViewMode.COST_CODE_DICT,
        ViewMode.CONTRACT_LEDGER,
        ViewMode.OFF_PROCESS_COST,
    ):
        window._v2_on_view_mode_changed(mode)
        texts.append(window._v2_current_view_label())
        for attr in (
            "btn_master_add_row",
            "btn_master_del_row",
            "btn_master_import",
            "btn_master_changelog",
        ):
            btn = getattr(toolbar, attr, None)
            if btn is None or btn.isHidden():
                continue
            texts.extend([btn.text(), btn.toolTip()])
    return "master-data toolbar contexts", texts, debug_snapshot()


def _build_source_import_surface(request: Any) -> tuple[str, list[str], dict[str, list[str]]]:
    request.getfixturevalue("qapp")
    from costflow.views.startup_dialog import StartupDialog

    reset_debug_tracking()
    dlg = StartupDialog(on_import=lambda key: key == "speed_lark")
    texts = _collect_widget_texts(dlg)
    import_buttons = [b for b in dlg.findChildren(QPushButton) if b.text() == "Import Excel/CSV…"]
    if import_buttons:
        import_buttons[0].click()
        texts = _collect_widget_texts(dlg)
    return "startup source import dialog", texts, debug_snapshot()


def _build_recognition_mapping_surface(
    request: Any,
) -> tuple[str, list[str], dict[str, list[str]]]:
    from PyQt6.QtWidgets import QDialog

    from costflow.db import FlowTransactionDAO, SettingsDAO
    from costflow.project_map import Project, ProjectIndex, VendorIndex

    window = request.getfixturevalue("loaded_window")
    db = window._costflow_db
    SettingsDAO(db).set("cloud.business_api_read_models", "0")
    window._costflow_projects = ProjectIndex([Project(project_id="AUTO-1", name="Raw Token")])
    window._costflow_vendors = VendorIndex([])
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PMAP-1', 'Project Mapping Smoke', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_profile(
            org_id, project_id, show_in_cost_summary, created_at, updated_at
        ) VALUES('local', 'PMAP-1', '是', '1', '1')
        """
    )
    db.execute(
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
    window._v2_commit_project_mapping_service_changes(
        "PMAP-1",
        {"raw token": "Raw Token"},
        {},
        {"raw token": "PMAP-1"},
    )
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    window._v2_apply_summary_display_filter(project_ids={"PMAP-1"}, persist=False)
    window._v2_retranslate_ui()
    reset_debug_tracking()

    summary_row = next(
        r
        for r in window._v2_dyn_grid.grid_model().rows()
        if r.raw_cells.get("project_id") == "PMAP-1"
    )
    captured_dialogs = []
    original_exec = QDialog.exec

    def capture_exec(dialog, *args, **kwargs):
        captured_dialogs.append(dialog)
        return QDialog.DialogCode.Rejected

    QDialog.exec = capture_exec
    try:
        window._v2_open_mapping_editor(summary_row.row_id)
        reset_debug_tracking()
        request.getfixturevalue("qtbot").waitUntil(
            lambda: bool(captured_dialogs),
            timeout=5000,
        )
    finally:
        QDialog.exec = original_exec
    assert captured_dialogs
    dialog = captured_dialogs[-1]
    return "recognition project mapping editor", _collect_widget_texts(dialog), debug_snapshot()


SEAM_REGISTRY = (
    ("toolbar_sidebar", _build_toolbar_sidebar_surface),
    ("top_bar_context", _build_top_bar_context_surface),
    ("budget_workbook", _build_budget_workbook_surface),
    ("ai_dialogs", _build_ai_dialogs_surface),
    ("ai_cost_actions", _build_ai_cost_actions_surface),
    ("main_grid_views", _build_main_grid_views_surface),
    ("master_toolbar_contexts", _build_master_toolbar_surface),
    ("source_import_startup", _build_source_import_surface),
    ("recognition_mapping_editor", _build_recognition_mapping_surface),
    ("payment_widget", _build_payment_widget_surface),
    ("report_widget", _build_report_widget_surface),
    ("scoped_workbench", _build_scoped_workbench_surface),
    ("cost_summary_scope_entry", _build_cost_summary_scope_entry_surface),
)


def test_surface_map_covers_all_feature_map_features():
    text = SURFACE_MAP.read_text(encoding="utf-8")
    feature_rows = {
        parts[0].strip("` ")
        for line in text.splitlines()
        if line.startswith("| `")
        for parts in [[p.strip() for p in line.strip("|").split("|")]]
    }
    feature_ids = {
        item["feature_id"] for item in json.loads(FEATURE_MAP_JSON.read_text(encoding="utf-8"))
    }
    assert feature_rows == feature_ids
    assert "system_text" in text
    assert "business_data" in text
    assert "user_input" in text
    assert "source_data" in text
    assert "Primary user entry" in text


def test_toolbar_and_sidebar_system_text_are_english(qapp):
    toolbar = TopToolbar()
    texts = [
        toolbar.btn_export.text(),
        toolbar.btn_view_cost_summary.text(),
        toolbar.btn_view_project_info.text(),
        toolbar.btn_view_flow.text(),
        toolbar.btn_view_costcode.text(),
        toolbar.btn_view_supplier.text(),
        toolbar.btn_view_metrics.text(),
        toolbar.btn_view_fee_category.text(),
        toolbar.btn_hide_splits.text(),
        toolbar.btn_export.toolTip(),
        toolbar.label_counter.text(),
    ]
    texts.extend(action.text() for action, _key in toolbar._i18n_actions)
    _assert_no_cjk(texts, where="toolbar")

    sidebar = PrimarySidebar(collapsed=False)
    sidebar.retranslate()
    sidebar_texts = [sidebar.lbl_section.text(), sidebar.btn_toggle.toolTip()]
    for btn in sidebar._buttons.values():
        sidebar_texts.extend([btn.text(), btn.toolTip()])
    _assert_no_cjk(sidebar_texts, where="primary sidebar")


def test_cascade_sidebars_retranslate_system_text_and_preserve_business_values(qapp):
    original = current_language()
    project_name = "公司标准项目名"
    scope_label = "公司标准范围"
    secondary = SecondarySidebar()
    narrow = NarrowViewMenu()
    try:
        set_language("zh")
        secondary.show_scope("project_type", scope_label, [("p-1", project_name)])
        narrow.set_scope_label(project_name)
        secondary.retranslate()
        narrow.retranslate()
        assert secondary.lbl_kind.text() == "项目类型"
        assert secondary._buttons["p-1"].toolTip() == project_name
        assert narrow.lbl_scope.text() == project_name

        set_language("en")
        secondary.retranslate()
        narrow.retranslate()
        _assert_no_cjk(
            [
                secondary.lbl_kind.text(),
                secondary.btn_collapse.toolTip(),
                secondary.search.placeholderText(),
                *(btn.text() for btn, _key, _icon in narrow._rows),
            ],
            where="cascade sidebar system chrome",
        )
        assert secondary.lbl_scope.text() == scope_label
        assert secondary._buttons["__summary__"].toolTip() == f"{scope_label} Summary"
        assert secondary._buttons["p-1"].toolTip() == project_name
        assert narrow.lbl_scope.text() == project_name
    finally:
        set_language(original)
        secondary.close()
        narrow.close()


def test_persistent_nonmodal_windows_retranslate_without_changing_business_values(
    main_window,
    monkeypatch,
):
    original = current_language()
    sentinel = "公司标准业务值"
    search = None
    detached = None
    detached_search = None
    table = None
    try:
        set_language("zh")
        search = SearchDialog(main_window)
        search.txt_query.setText(sentinel)
        search.lst_results.addItem(sentinel)
        detached = V2GridDetachedDialog(main_window)
        detached_search = SearchDialog(detached, target_grid=detached.grid)
        detached_search.txt_query.setText(sentinel)
        detached._search_dialog = detached_search
        table = TableViewerDialog(main_window)
        monkeypatch.setattr(main_window, "search_dialog", search)
        monkeypatch.setattr(main_window, "_v2_detached_dialogs", [detached], raising=False)
        monkeypatch.setattr(main_window, "detached_table_window", table)

        set_language("en")
        main_window._v2_retranslate_ui()

        _assert_no_cjk(
            [
                search.windowTitle(),
                search.txt_query.placeholderText(),
                search.btn_search.text(),
                search.btn_prev.text(),
                search.btn_next.text(),
                search.txt_replace.placeholderText(),
                search.btn_replace.text(),
                search.btn_replace_all.text(),
                detached.windowTitle(),
                detached.lbl_hint.text(),
                table.windowTitle(),
                table.btn_auto_height.text(),
                table.btn_reset_height.text(),
                table.lbl_hint.text(),
            ],
            where="persistent non-modal windows",
        )
        assert search.txt_query.text() == sentinel
        assert search.lst_results.item(0).text() == sentinel
        assert detached_search.txt_query.text() == sentinel

        set_language("zh")
        main_window._v2_retranslate_ui()
        assert search.btn_search.text() == t_for_language("ui.chrome.search_all", "zh")
        assert detached.windowTitle() == t_for_language(
            "ui.chrome.dynamic_cost_data_standalone_window",
            "zh",
        )
        assert table.btn_auto_height.text() == t_for_language(
            "ui.chrome.auto_row_height",
            "zh",
        )
        assert search.txt_query.text() == sentinel
    finally:
        set_language(original)
        for widget in (detached_search, search, detached, table):
            if widget is not None:
                widget.close()


def test_top_bar_context_menu_and_report_surface_are_english(main_window, qapp):
    main_window._v2_retranslate_ui()
    top_bar = main_window.menuWidget()
    button_texts = [top_bar._lang_button.label()]
    button_texts.extend(btn.label() for btn in top_bar._menu_buttons)
    for btn in top_bar._menu_buttons:
        if btn.menu() is not None:
            button_texts.extend(
                action.text() for action in btn.menu().actions() if not action.isSeparator()
            )
    _assert_no_cjk(button_texts, where="top bar")

    account_menu = main_window._v2_account_btn.menu()
    account_texts = [action.text() for action in account_menu.actions() if not action.isSeparator()]
    account_texts.append(main_window._v2_account_header.text())
    _assert_no_cjk(account_texts, where="account menu")

    from PyQt6.QtWidgets import QMenu

    parent = QWidget()
    qmenu = QMenu(parent)
    populate_standard_grid_context_menu(
        qmenu,
        GridContextMenuRequest(
            parent=parent,
            global_pos=parent.mapToGlobal(parent.rect().topLeft()),
            service_actions=(),
            on_service_action=lambda _aid: None,
            copy_fn=lambda: None,
            extra_sections=(
                GridContextMenuSection(
                    actions=[(t("ui.chrome.view_this_contract"), lambda: None, True)]
                ),
            ),
        ),
    )
    _assert_no_cjk(
        [action.text() for action in qmenu.actions() if not action.isSeparator()],
        where="grid context menu",
    )

    report = CostReportWidget()
    report.retranslate()
    report_texts = [report._tabs.tabText(i) for i in range(report._tabs.count())] + [
        report._btn_capture.text(),
        report._btn_report.text(),
        report._btn_pdf.text(),
        report._btn_word.text(),
        report._search.placeholderText(),
    ]
    _assert_no_cjk(report_texts, where="cost report widget")

    budget = main_window._v2_budget_workbook
    budget.retranslate()
    budget_texts = [
        budget.btn_import.text(),
        budget.btn_import.toolTip(),
        budget.btn_summary.text(),
        budget.btn_summary.toolTip(),
        budget.btn_jump.text(),
        budget.btn_jump.toolTip(),
        budget.btn_restore.text(),
        budget.btn_restore.toolTip(),
        budget.tabs.tabText(0),
        budget._status.text(),
    ]
    _assert_no_cjk(budget_texts, where="budget workbook")


def test_ai_dialog_chrome_is_english(qapp):
    quota = AiQuotaDialog(_QuotaClient(), "u1", "Zhang San")
    quota_texts = [quota.windowTitle()]
    for widget in quota.findChildren((QLabel, QPushButton, QLineEdit, QCheckBox)):
        text = getattr(widget, "text", lambda: "")()
        if text:
            quota_texts.append(text)
    _assert_no_cjk(quota_texts, where="AI quota dialog")

    gateway = AiGatewayAdminDialog(_GatewayClient())
    gateway_texts = [gateway.windowTitle()]
    for widget in gateway.findChildren((QLabel, QPushButton, QLineEdit, QGroupBox)):
        text = getattr(widget, "text", lambda: "")()
        if text:
            gateway_texts.append(text)
        title = getattr(widget, "title", lambda: "")()
        if title:
            gateway_texts.append(title)
        placeholder = getattr(widget, "placeholderText", lambda: "")()
        if placeholder:
            gateway_texts.append(placeholder)
    _assert_no_cjk(gateway_texts, where="AI gateway dialog")


def test_ai_cost_analysis_dialog_and_extra_context_actions_are_english(main_window, qapp):
    reset_debug_tracking()

    main_window._v2_view_mode = ViewMode.FLOW
    sections = main_window._v2_build_grid_context_extra_sections("1-L0", "amount", grid=None)
    action_texts = [action[0] for section in sections for action in section.actions]
    _assert_no_cjk(action_texts, where="AI cost extra context actions")

    dialog = AICostAnalysisDialog(
        rows=[
            {
                "project": "924 Magnolia Dr",
                "code": "03-30-0010",
                "amount": 500.0,
                "location": "室内",
            },
            {
                "project": "924 Magnolia Dr",
                "code": "06-11-0010",
                "amount": 500.0,
                "location": "室外红线场内",
            },
        ],
        flow_amount=1000.0,
        advice="Check contract scope",
        warnings={"out_of_dict": 1, "bad_json": True},
        project_picklist=[("924 Magnolia Dr", "924 Magnolia Dr")],
        cost_code_picklist=[("03-30-0010", "Concrete Slab")],
        record_label="Flow A",
        flow_info={
            "request_no": "REQ-1",
            "desc": "desc",
            "payee": "payee",
            "recognized_payee": "vendor",
            "amount": 1000.0,
        },
    )
    _assert_no_cjk(_collect_widget_texts(dialog), where="AI cost analysis dialog")

    snapshot = debug_snapshot()
    assert not snapshot["missing_keys"], f"missing i18n keys: {snapshot['missing_keys']}"


@pytest.mark.parametrize(
    ("seam_id", "builder"), SEAM_REGISTRY, ids=[item[0] for item in SEAM_REGISTRY]
)
def test_registered_surface_seams_are_english(request, seam_id, builder):
    where, texts, snapshot = builder(request)
    _assert_no_cjk(texts, where=where)
    assert not snapshot["missing_keys"], f"{seam_id} missing i18n keys: {snapshot['missing_keys']}"

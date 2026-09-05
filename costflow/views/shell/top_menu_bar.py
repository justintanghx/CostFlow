"""Top menu bar for global CostFlow actions."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QHBoxLayout, QMenu, QMenuBar, QWidget

from costflow.views.shell import theme


def _t(key: str, default: str) -> str:
    try:
        from costflow.services.i18n import t

        return t(key, default)
    except Exception:
        return default


def _menu_qss() -> str:
    return f"""
        QMenuBar {{ background: {theme.SURFACE}; border-bottom: 1px solid {theme.LINE};
                    padding: 3px 6px; }}
        QMenuBar::item {{ padding: 6px 12px; border-radius: 6px; color: {theme.INK_BODY};
                          font-size: 13px; }}
        QMenuBar::item:selected {{ background: {theme.HOVER}; }}
        QMenuBar::item:pressed {{ background: {theme.ACCENT_SOFT}; color: {theme.ACCENT}; }}
    """


def build_menus(window, parent) -> list:
    """Build shell menus.

    Local save/sync/recalculate entries are intentionally absent in the Phase 9
    cloud-authoritative client.
    """

    def emit(aid: str):
        return lambda _checked=False, x=aid: window._v2_on_toolbar_action(x, {})

    def add(menu: QMenu, label: str, aid: str) -> QAction:
        action = QAction(label, menu)
        action.setProperty("costflow_action_id", aid)
        action.triggered.connect(emit(aid))
        menu.addAction(action)
        return action

    def add_call(
        menu: QMenu,
        label: str,
        method_name: str,
        *,
        action_id: str,
    ) -> QAction:
        action = QAction(label, menu)
        action.setProperty("costflow_action_id", action_id)
        fn = getattr(window, method_name, None)
        if fn is not None:
            action.triggered.connect(lambda _checked=False, f=fn: f())
        menu.addAction(action)
        return action

    m_data = QMenu(_t("menu.data", "Data"), parent)
    sub_auto = m_data.addMenu(_t("menu.auto_update", "Refresh source data"))
    add(sub_auto, "Speed Lark", "auto_update.speed_lark")
    add(sub_auto, "Ramp", "auto_update.ramp")
    add(sub_auto, "Payment Lark", "auto_update.payment_lark")
    m_data.addSeparator()
    add_call(
        m_data,
        _t("menu.refresh_source", "Import Lark/Ramp file"),
        "ask_manual_data_refresh",
        action_id="manual_import.source_file",
    )
    help_action = add(
        m_data,
        _t("menu.import_help", "Import format help…"),
        "manual_import.format_help",
    )
    help_action.setProperty("costflow_action_id", "manual_import.format_help")

    m_exp = QMenu(_t("menu.export", "Export"), parent)
    add(m_exp, _t("menu.export.cur_xlsx", "Export current page (Excel)"), "export.current.xlsx")
    add(m_exp, _t("menu.export.cur_csv", "Export current page (CSV)"), "export.current.csv")
    m_exp.addSeparator()
    add(m_exp, _t("menu.export.sel_xlsx", "Export selected projects (Excel)"), "export.selected.xlsx")
    add(m_exp, _t("menu.export.sel_csv", "Export selected projects (CSV)"), "export.selected.csv")
    m_exp.addSeparator()
    add(m_exp, _t("menu.export.all_xlsx", "Export all projects (Excel)"), "export.all.xlsx")
    add(m_exp, _t("menu.export.all_csv", "Export all projects (CSV)"), "export.all.csv")

    m_tools = QMenu(_t("menu.tools", "Tools"), parent)
    add(m_tools, _t("tb.columns", "Columns"), "columns.toggle")
    sub_split = m_tools.addMenu(_t("menu.splits", "Split rows"))
    add(sub_split, _t("tb.splits.hide", "Hide split rows"), "splits.hide")
    add(sub_split, _t("tb.splits.open_parents", "Open current project split rows"), "splits.open_parents")
    m_tools.addSeparator()
    add_call(
        m_tools,
        _t("menu.legacy_panels", "Combined filter / batch download panels"),
        "_v2_toggle_legacy_panels",
        action_id="panels.combined.toggle",
    )
    m_tools.addSeparator()
    add(m_tools, _t("tb.update.check", "Check for updates"), "update.check")

    m_ai = QMenu(_t("menu.ai", "AI"), parent)
    add(m_ai, _t("tb.ai.batch_cost_analysis", "Batch AI cost analysis"), "ai.batch_cost_analysis")
    add(m_ai, _t("tb.ai.cost_analysis_summary", "AI cost analysis summary"), "ai.cost_analysis_summary")
    m_download = QMenu(_t("download.menu", "Download"), parent)
    enter = getattr(window, "_v2_enter_download_mode", None)
    if enter is not None:
        m_download.aboutToShow.connect(enter)
    add_call(m_download, _t("download.start", "Start download"),
             "_v2_start_checked_download", action_id="download.checked.start")
    add_call(m_download, _t("download.selection.all", "Check visible rows"),
             "_v2_select_all_download_rows", action_id="download.checked.all")
    add_call(m_download, _t("download.selection.clear", "Uncheck all"),
             "_v2_clear_download_selection", action_id="download.checked.clear")
    add_call(m_download, _t("download.selection.invert", "Invert visible selection"),
             "_v2_invert_download_selection", action_id="download.checked.invert")
    add_call(m_download, _t("download.copy.retry", "Retry local copies"),
             "_v2_retry_download_copies", action_id="download.copy.retry")
    add_call(m_download, _t("download.cancel", "Cancel download"),
             "cancel_download", action_id="download.cancel")
    m_download.addSeparator()
    add_call(m_download, _t("download.selection.exit", "Exit selection"),
             "_v2_exit_download_mode", action_id="download.checked.exit")
    return [
        (_t("menu.data", "Data"), "data", m_data),
        (_t("menu.export", "Export"), "export", m_exp),
        (_t("menu.tools", "Tools"), "tools", m_tools),
        (_t("menu.ai", "AI"), "ai", m_ai),
        (_t("download.menu", "Download"), "download", m_download),
    ]


def build_top_menu_bar(window) -> QMenuBar:
    mb = QMenuBar(window)
    mb.setObjectName("ShellMenuBar")
    mb.setStyleSheet(_menu_qss())
    for label, _icon, menu in build_menus(window, mb):
        menu.setTitle(label)
        mb.addMenu(menu)

    action_language = QAction(_t("menu.language", "CN / EN"), mb)
    action_language.setProperty("costflow_action_id", "language.toggle")
    fn_lang = getattr(window, "_v2_toggle_language", None)
    if fn_lang is not None:
        action_language.triggered.connect(lambda _checked=False, f=fn_lang: f())
    mb.addAction(action_language)

    corner = QWidget(mb)
    layout = QHBoxLayout(corner)
    layout.setContentsMargins(0, 0, 6, 0)
    layout.setSpacing(4)
    account = getattr(window, "_v2_account_btn", None)
    info = getattr(window, "btn_info", None)
    if account is not None:
        layout.addWidget(account)
    if info is not None:
        layout.addWidget(info)
    mb.setCornerWidget(corner, Qt.Corner.TopRightCorner)
    return mb

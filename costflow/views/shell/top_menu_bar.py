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

    def panel_action(
        label: str,
        method_name: str,
        *,
        action_id: str,
    ) -> QAction:
        action = QAction(label, parent)
        action.setProperty("costflow_action_id", action_id)
        fn = getattr(window, method_name, None)
        if fn is not None:
            action.triggered.connect(lambda _checked=False, f=fn: f())
        return action

    def add_call(menu: QMenu, label: str, method_name: str, *, action_id: str) -> QAction:
        action = panel_action(label, method_name, action_id=action_id)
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

    m_tools = panel_action(_t("menu.tools", "Tools"), "_v2_open_tools_panel",
                           action_id="panels.tools.open")

    m_ai = QMenu(_t("menu.ai", "AI"), parent)
    add(m_ai, _t("tb.ai.batch_cost_analysis", "Batch AI cost analysis"), "ai.batch_cost_analysis")
    add(m_ai, _t("tb.ai.cost_analysis_summary", "AI cost analysis summary"), "ai.cost_analysis_summary")
    m_download = panel_action(_t("download.menu", "Download"), "_v2_open_download_panel",
                              action_id="panels.download.open")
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
        if isinstance(menu, QMenu):
            menu.setTitle(label)
            mb.addMenu(menu)
        else:
            mb.addAction(menu)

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

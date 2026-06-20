"""顶部菜单栏（大改造 Part1 Phase3）—— 收纳全局操作。

把原来散在 TopToolbar / Ribbon / 状态条里的「全局动作」（刷新/导入/导出/保存同步/
重算/列/拆分/AI/翻译/语言）收进顶部下拉菜单。**零新逻辑**：每个动作发射与现在
**完全相同**的 ``action_id`` 进 ``window._v2_on_toolbar_action``，或直接调已有方法。

右上角 corner = 账户 ▾ + 软件信息（复用主窗口已建的按钮）。
"""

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
    """构建 5 个下拉菜单（数据/导出/保存同步/工具/AI），返回 ``[(label, icon_kind, QMenu)]``。

    动作复用现有 ``action_id`` / 方法（零新逻辑）。供顶部菜单栏 **与** 自定义深色顶栏共用,
    保证两者动作完全一致。
    """

    def emit(aid: str):
        return lambda _checked=False, x=aid: window._v2_on_toolbar_action(x, {})

    def add(menu: QMenu, label: str, aid: str) -> QAction:
        a = QAction(label, menu)
        a.triggered.connect(emit(aid))
        menu.addAction(a)
        return a

    def add_call(menu: QMenu, label: str, method_name: str) -> QAction:
        a = QAction(label, menu)
        fn = getattr(window, method_name, None)
        if fn is not None:
            a.triggered.connect(lambda _checked=False, f=fn: f())
        menu.addAction(a)
        return a

    # ---- 数据 --------------------------------------------------------------
    m_data = QMenu(_t("menu.data", "数据"), parent)
    sub_auto = m_data.addMenu(_t("menu.auto_update", "自动更新数据源"))
    add(sub_auto, "Speed Lark", "auto_update.speed_lark")
    add(sub_auto, "Ramp", "auto_update.ramp")
    add(sub_auto, "Payment Lark", "auto_update.payment_lark")
    add(sub_auto, "Project", "auto_update.project")
    m_data.addSeparator()
    add_call(
        m_data, _t("menu.refresh_source", "从 Lark/Ramp 更新数据源"), "ask_manual_data_refresh"
    )
    add_call(m_data, _t("menu.auto_excel", "自动读取 Lark&Ramp 动态数据"), "load_default_excel")
    add_call(m_data, _t("menu.select_excel", "选择 Excel 文件…"), "select_excel_file")
    add(m_data, _t("menu.import_help", "导入格式说明…"), "manual_import.format_help")

    # ---- 导出 --------------------------------------------------------------
    m_exp = QMenu(_t("menu.export", "导出"), parent)
    add(m_exp, _t("menu.export.cur_xlsx", "导出当前显示页 (Excel)"), "export.current.xlsx")
    add(m_exp, _t("menu.export.cur_csv", "导出当前显示页 (CSV)"), "export.current.csv")
    m_exp.addSeparator()
    add(m_exp, _t("menu.export.sel_xlsx", "导出选择项目 (Excel)"), "export.selected.xlsx")
    add(m_exp, _t("menu.export.sel_csv", "导出选择项目 (CSV)"), "export.selected.csv")
    m_exp.addSeparator()
    add(m_exp, _t("menu.export.all_xlsx", "导出所有项目 (Excel)"), "export.all.xlsx")
    add(m_exp, _t("menu.export.all_csv", "导出所有项目 (CSV)"), "export.all.csv")

    # ---- 保存 / 同步 -------------------------------------------------------
    m_save = QMenu(_t("menu.save", "保存/同步"), parent)
    add(m_save, _t("tb.save.local", "保存至本地"), "save.local")
    add(m_save, _t("tb.save.upload", "上传修改至云端"), "sync.upload")
    add(m_save, _t("tb.save.pull", "从其他用户同步修改"), "sync.pull")

    # ---- 工具 --------------------------------------------------------------
    m_tools = QMenu(_t("menu.tools", "工具"), parent)
    add(m_tools, _t("tb.recalc", "重算…"), "edit.recalc")
    add(m_tools, _t("tb.columns", "列显示/隐藏…"), "columns.toggle")
    sub_split = m_tools.addMenu(_t("menu.splits", "被拆分行"))
    add(sub_split, _t("tb.splits.show", "展示被拆分行"), "splits.show")
    add(sub_split, _t("tb.splits.hide", "隐藏被拆分行"), "splits.hide")
    add(sub_split, _t("tb.splits.open_parents", "打开当前项目所有被拆分行"), "splits.open_parents")
    m_tools.addSeparator()
    add(m_tools, _t("common.translate_cell", "翻译当前单元格"), "translate.cell")
    m_tools.addSeparator()
    add_call(
        m_tools,
        _t("menu.legacy_panels", "组合筛选 / 批量下载面板（开关）"),
        "_v2_toggle_legacy_panels",
    )
    m_tools.addSeparator()
    # ---- 界面(owner 2026-06-20): 无边框窗口(默认关, 勾选启用) + 视角缩放复位 ----
    a_frameless = QAction(_t("menu.frameless", "无边框窗口"), m_tools)
    a_frameless.setCheckable(True)
    a_frameless.setChecked(bool(getattr(window, "_frameless_on", False)))
    if hasattr(window, "_v2_toggle_frameless"):
        a_frameless.toggled.connect(lambda on, w=window: w._v2_toggle_frameless(on))
    m_tools.addAction(a_frameless)
    add_call(m_tools, _t("menu.zoom_reset", "视角缩放复位 (100%)"), "_v2_reset_zoom")
    m_tools.addSeparator()
    add(m_tools, _t("tb.update.check", "检查更新…"), "update.check")

    # ---- AI ----------------------------------------------------------------
    m_ai = QMenu(_t("menu.ai", "AI"), parent)
    add(m_ai, _t("tb.ai.local_settings", "本地 AI 设置（Ollama）…"), "ai.local_settings")
    add(m_ai, _t("tb.ai.doc_import", "AI 识别文档…"), "ai.doc_import")
    add(m_ai, _t("tb.ai.local_review", "本地 AI 复核识别（所选/低置信行）"), "ai.local_review")
    add(m_ai, _t("tb.ai.health_check", "本地体检 / 附件搜索…"), "ai.health_check")
    add(m_ai, _t("tb.ai.file_translate", "文件翻译…"), "ai.file_translate")
    add(
        m_ai,
        _t("tb.ai.install_translation_model", "安装本地翻译模型（已附带·免下载）"),
        "ai.install_translation_model",
    )

    return [
        (_t("menu.data", "数据"), "data", m_data),
        (_t("menu.export", "导出"), "export", m_exp),
        (_t("menu.save", "保存/同步"), "save", m_save),
        (_t("menu.tools", "工具"), "tools", m_tools),
        (_t("menu.ai", "AI"), "ai", m_ai),
    ]


def build_top_menu_bar(window) -> QMenuBar:
    """构建并返回主窗口顶部 ``QMenuBar``（保留为后备；主壳用 :func:`top_bar.build_top_bar`）。"""
    mb = QMenuBar(window)
    mb.setObjectName("ShellMenuBar")
    mb.setStyleSheet(_menu_qss())
    for label, _icon, menu in build_menus(window, mb):
        menu.setTitle(label)
        mb.addMenu(menu)

    a_lang = QAction(_t("menu.language", "中 / EN"), mb)
    fn_lang = getattr(window, "_v2_toggle_language", None)
    if fn_lang is not None:
        a_lang.triggered.connect(lambda _checked=False, f=fn_lang: f())
    mb.addAction(a_lang)

    corner = QWidget(mb)
    ch = QHBoxLayout(corner)
    ch.setContentsMargins(0, 0, 6, 0)
    ch.setSpacing(4)
    acct = getattr(window, "_v2_account_btn", None)
    info = getattr(window, "btn_info", None)
    if acct is not None:
        ch.addWidget(acct)
    if info is not None:
        ch.addWidget(info)
    mb.setCornerWidget(corner, Qt.Corner.TopRightCorner)

    return mb

"""Top toolbar with the 4 dropdown buttons + UX shortcuts (item 6).

Buttons (left to right):

    自动更新数据库 ▾   →  Speed Lark / Ramp / Payment Lark / Project
    手动导入数据库 ▾   →  Speed Lark / Ramp / Payment Lark / Project /
                          Budget 文件 / 科目释义文件 / 导入文件的格式说明
    导出数据库   ▾    →  当前显示页面 / 选择项目 / 所有项目  × Excel / CSV
    保存及同步   ▾    →  保存至本地 / 上传至云端 / 从云端同步
    | spacer |
    动态成本科目视角 / 动态成本合约视角  (toggle)
    | 撤销 | 重做 |
    | 列显示/隐藏 |
    | 展示/隐藏被拆分行 |
    | AI 分析 | 翻译 |

Each entry emits a ``triggered(action_id: str, payload: dict)`` signal so the
main window can dispatch without touching this module.

Phase 10 — Each button gets a leading emoji glyph so the toolbar stays
scannable even with the compact text-size stylesheet. We deliberately
prefer emoji over QIcon because the host machine may not ship the icon
fonts; emoji ship with the OS.
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QWidget,
    QLabel,
    QFrame,
)


class TopToolbar(QWidget):
    triggered = pyqtSignal(str, dict)

    def __init__(self, parent=None, *, show_view_buttons: bool = True):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # Phase 21 — keep the bar compact so it doesn't eat 60+ px of vertical
        # real estate. Buttons get tight padding via the stylesheet below.
        self.setStyleSheet(
            "TopToolbar QToolButton, TopToolbar QPushButton {"
            "  padding: 2px 8px; font-size: 12px; }"
            "TopToolbar QLabel { font-size: 12px; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(3)

        self._i18n_actions: list = []  # (QAction, i18n_key) 供 retranslate(req#4)
        self._last_counts = (0, 0, 0)  # 计数器最后值, 语言切换时按当前语言重排

        # ---- 自动更新数据库 ----
        self.btn_auto_update = self._mk_menu_button(
            "⟳ 自动更新 ▾",
            [
                ("auto_update.speed_lark", "Speed Lark"),
                ("auto_update.ramp", "Ramp"),
                ("auto_update.payment_lark", "Payment Lark"),
                ("auto_update.project", "Project"),
            ],
        )
        layout.addWidget(self.btn_auto_update)
        self.btn_auto_update.setVisible(False)

        # ---- 导入格式说明(M9/R11 导入菜单去重): 各表导入已移至对应视角(项目信息/供应商/合同台账/
        #      工人名单/项目预算/科目释义/面积/承包范围); Lark&Ramp 用启动弹窗与顶部「更新数据源」按钮;
        #      线上动态成本文件/飞书链接 已取消。原「手动导入」整组菜单移除, 仅留一个格式说明参考。 ----
        self.btn_import_help = QToolButton(self)
        self.btn_import_help.setText("⤓ 导入格式")
        self.btn_import_help.setToolTip(
            "各表导入已在对应视角内的导入按钮；这里仅查看导入文件的格式说明"
        )
        self.btn_import_help.clicked.connect(
            lambda: self.triggered.emit("manual_import.format_help", {})
        )
        # 条 7: 「导入格式」已移到主界面数据工具条。保留对象(供 i18n)但在「开始」菜单栏隐藏。
        self.btn_import_help.setVisible(False)
        layout.addWidget(self.btn_import_help)

        # ---- 导出数据库 ----
        self.btn_export = self._mk_menu_button(
            "⤒ 导出 ▾",
            [
                ("export.current.xlsx", "导出当前显示页面 (Excel)", "tb.export.current.xlsx"),
                ("export.current.csv", "导出当前显示页面 (CSV)", "tb.export.current.csv"),
                None,
                ("export.selected.xlsx", "导出选择项目 (Excel)", "tb.export.selected.xlsx"),
                ("export.selected.csv", "导出选择项目 (CSV)", "tb.export.selected.csv"),
                None,
                ("export.all.xlsx", "导出所有项目 (Excel)", "tb.export.all.xlsx"),
                ("export.all.csv", "导出所有项目 (CSV)", "tb.export.all.csv"),
            ],
        )
        layout.addWidget(self.btn_export)

        # ---- 保存及同步 ----
        self.btn_save = self._mk_menu_button(
            "◷ 保存/同步 ▾",
            [
                ("save.local", "保存至本地", "tb.save.local"),
                ("sync.upload", "上传修改至云端", "tb.save.upload"),
                ("sync.pull", "从其他用户同步修改", "tb.save.pull"),
            ],
        )
        layout.addWidget(self.btn_save)

        # ---- 重算(owner): 怀疑数据不对时, 一键清缓存按当前数据重算所有视角 ----
        self.btn_recalc = QToolButton(self)
        self.btn_recalc.setText("↻ 重算")
        self.btn_recalc.setToolTip(
            "怀疑数据不对时点这里：可选「快速重算（秒级）」或「完整重新识别（重拆，约1-3分钟，"
            "不用重开软件）」"
        )
        self.btn_recalc.clicked.connect(lambda: self.triggered.emit("edit.recalc", {}))
        layout.addWidget(self.btn_recalc)

        layout.addWidget(self._vline())

        # ---- View mode toggle (Phase 2.1 — adds 流程视角 as a third option) ----
        self.btn_view_cost_summary = QToolButton(self)
        self.btn_view_cost_summary.setCheckable(True)
        self.btn_view_cost_summary.setText("成本汇总")
        self.btn_view_cost_summary.setToolTip("跨项目大盘：按 Project 表汇总所有项目成本")
        self.btn_view_cost_summary.setAutoExclusive(True)
        self.btn_view_cost_summary.clicked.connect(
            lambda: self.triggered.emit("view.cost_summary", {})
        )
        layout.addWidget(self.btn_view_cost_summary)

        self.btn_view_project_info = QToolButton(self)
        self.btn_view_project_info.setCheckable(True)
        self.btn_view_project_info.setText("项目信息")
        self.btn_view_project_info.setToolTip("Project master + profile 面积信息表")
        self.btn_view_project_info.setAutoExclusive(True)
        self.btn_view_project_info.clicked.connect(
            lambda: self.triggered.emit("view.project_info", {})
        )
        layout.addWidget(self.btn_view_project_info)

        self.btn_view_flow = QToolButton(self)
        self.btn_view_flow.setCheckable(True)
        self.btn_view_flow.setText("流程视角")
        self.btn_view_flow.setToolTip("单组扁平视图：仅显示流程相关列")
        self.btn_view_flow.setAutoExclusive(True)
        self.btn_view_flow.clicked.connect(lambda: self.triggered.emit("view.flow", {}))
        layout.addWidget(self.btn_view_flow)

        self.btn_view_contract = QToolButton(self)
        self.btn_view_contract.setCheckable(True)
        self.btn_view_contract.setChecked(True)
        self.btn_view_contract.setText("合约视角")
        self.btn_view_contract.setAutoExclusive(True)
        self.btn_view_contract.clicked.connect(lambda: self.triggered.emit("view.contract", {}))
        layout.addWidget(self.btn_view_contract)

        self.btn_view_costcode = QToolButton(self)
        self.btn_view_costcode.setCheckable(True)
        self.btn_view_costcode.setText("科目视角")
        self.btn_view_costcode.setAutoExclusive(True)
        self.btn_view_costcode.clicked.connect(lambda: self.triggered.emit("view.cost_code", {}))
        layout.addWidget(self.btn_view_costcode)

        self.btn_view_supplier = QToolButton(self)
        self.btn_view_supplier.setCheckable(True)
        self.btn_view_supplier.setText("供应商视角")
        self.btn_view_supplier.setAutoExclusive(True)
        self.btn_view_supplier.clicked.connect(lambda: self.triggered.emit("view.supplier", {}))
        layout.addWidget(self.btn_view_supplier)

        self.btn_view_metrics = QToolButton(self)
        self.btn_view_metrics.setCheckable(True)
        self.btn_view_metrics.setText("指标分析")
        self.btn_view_metrics.setAutoExclusive(True)
        self.btn_view_metrics.clicked.connect(lambda: self.triggered.emit("view.metrics", {}))
        layout.addWidget(self.btn_view_metrics)

        self.btn_view_fee_category = QToolButton(self)
        self.btn_view_fee_category.setCheckable(True)
        self.btn_view_fee_category.setText("费用类别视角")
        self.btn_view_fee_category.setAutoExclusive(True)
        self.btn_view_fee_category.clicked.connect(
            lambda: self.triggered.emit("view.fee_category", {})
        )
        layout.addWidget(self.btn_view_fee_category)

        # owner 2026-06-07: 项目信息/供应商视角 = 可编辑主数据表, 这 3 个按钮只在这两视角显示。
        self.btn_master_add_row = QToolButton(self)
        self.btn_master_add_row.setText("新增行")
        self.btn_master_add_row.setToolTip("在当前主数据表(项目信息/供应商视角)新增一行")
        self.btn_master_add_row.clicked.connect(lambda: self.triggered.emit("master.add_row", {}))
        self.btn_master_add_row.setVisible(False)
        layout.addWidget(self.btn_master_add_row)
        self.btn_master_del_row = QToolButton(self)
        self.btn_master_del_row.setText("删除选中行")
        self.btn_master_del_row.setToolTip("删除当前选中的标准项目/标准供应商行(软删除)")
        self.btn_master_del_row.clicked.connect(lambda: self.triggered.emit("master.del_row", {}))
        self.btn_master_del_row.setVisible(False)
        layout.addWidget(self.btn_master_del_row)
        self.btn_master_import = QToolButton(self)
        self.btn_master_import.setText("从 Excel 导入…")
        self.btn_master_import.setToolTip(
            "从含 Project / Vendor 工作表的 Excel 批量导入标准项目与供应商"
        )
        self.btn_master_import.clicked.connect(lambda: self.triggered.emit("master.import", {}))
        self.btn_master_import.setVisible(False)
        layout.addWidget(self.btn_master_import)
        # 条23: 查看本表的修改记录(增/删/改), 并恢复被删的行。
        self.btn_master_changelog = QToolButton(self)
        self.btn_master_changelog.setText("查看修改记录…")
        self.btn_master_changelog.setToolTip("查看增/删/改记录，并可恢复被删除的行(条23)")
        self.btn_master_changelog.clicked.connect(lambda: self.triggered.emit("master.changelog", {}))
        self.btn_master_changelog.setVisible(False)
        layout.addWidget(self.btn_master_changelog)

        layout.addWidget(self._vline())
        for btn in (
            self.btn_view_cost_summary,
            self.btn_view_project_info,
            self.btn_view_flow,
            self.btn_view_contract,
            self.btn_view_costcode,
            self.btn_view_supplier,
            self.btn_view_metrics,
            self.btn_view_fee_category,
        ):
            btn.setVisible(show_view_buttons)

        # ---- Undo / Redo —— 条 7: 已移到主界面数据工具条(行高按钮右侧)。这里保留对象
        #      (供撤销栈可用状态联动 + i18n)但在「开始」菜单栏隐藏。 ----
        self.btn_undo = QToolButton(self)
        self.btn_undo.setText("↶ 撤销")
        self.btn_undo.setToolTip("撤销 (Ctrl+Z)")
        self.btn_undo.clicked.connect(lambda: self.triggered.emit("edit.undo", {}))
        self.btn_undo.setVisible(False)
        layout.addWidget(self.btn_undo)
        self.btn_redo = QToolButton(self)
        self.btn_redo.setText("↷ 重做")
        self.btn_redo.setToolTip("重做 (Ctrl+Y)")
        self.btn_redo.clicked.connect(lambda: self.triggered.emit("edit.redo", {}))
        self.btn_redo.setVisible(False)
        layout.addWidget(self.btn_redo)

        # ---- Hide/show columns —— 条 11: 「列显示」已移到主界面冻结/筛选栏(原「隐藏非关键列」
        #      位置)。保留对象(供 i18n)但在「开始」菜单栏隐藏。 ----
        self.btn_columns = QToolButton(self)
        self.btn_columns.setText("☷ 列显示 ▾")
        self.btn_columns.setToolTip("显示/隐藏列")
        self.btn_columns.clicked.connect(lambda: self.triggered.emit("columns.toggle", {}))
        self.btn_columns.setVisible(False)
        layout.addWidget(self.btn_columns)

        # ---- Split page actions ----
        self.btn_hide_splits = QToolButton(self)
        self.btn_hide_splits.setText("⌐ 拆分页面 ▾")
        self.btn_hide_splits.setToolTip("展示/隐藏被拆分行，或打开当前项目所有被拆分行")
        self.btn_hide_splits.setCheckable(True)
        self.btn_hide_splits.setChecked(False)
        split_menu = QMenu(self.btn_hide_splits)
        self._i18n_actions.append(
            (
                split_menu.addAction(
                    "展示被拆分行", lambda: self.triggered.emit("splits.show", {})
                ),
                "tb.splits.show",
            )
        )
        self._i18n_actions.append(
            (
                split_menu.addAction(
                    "隐藏被拆分行", lambda: self.triggered.emit("splits.hide", {})
                ),
                "tb.splits.hide",
            )
        )
        split_menu.addSeparator()
        self._i18n_actions.append(
            (
                split_menu.addAction(
                    "打开当前项目所有被拆分行",
                    lambda: self.triggered.emit("splits.open_parents", {}),
                ),
                "tb.splits.open_parents",
            )
        )
        self.btn_hide_splits.setMenu(split_menu)
        self.btn_hide_splits.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        layout.addWidget(self.btn_hide_splits)

        layout.addWidget(self._vline())

        # ---- AI + translate ----
        self.btn_ai = QToolButton(self)
        self.btn_ai.setText("✦ AI ▾")
        self.btn_ai.setToolTip("AI 分析功能")
        ai_menu = QMenu(self.btn_ai)
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "分析当前筛选项目", lambda: self.triggered.emit("ai.analyze_filtered", {})
                ),
                "tb.ai.analyze_filtered",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "配置 AI 模型 / API Key…", lambda: self.triggered.emit("ai.settings", {})
                ),
                "tb.ai.settings",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "本地 AI 设置（Ollama）…", lambda: self.triggered.emit("ai.local_settings", {})
                ),
                "tb.ai.local_settings",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "AI 对话框（问数据）", lambda: self.triggered.emit("ai.chat", {})
                ),
                "tb.ai.chat",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction("AI 识别文档…", lambda: self.triggered.emit("ai.doc_import", {})),
                "tb.ai.doc_import",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "本地 AI 复核识别（所选/低置信行）",
                    lambda: self.triggered.emit("ai.local_review", {}),
                ),
                "tb.ai.local_review",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "本地体检 / 附件搜索…", lambda: self.triggered.emit("ai.health_check", {})
                ),
                "tb.ai.health_check",
            )
        )
        self._i18n_actions.append(
            (
                ai_menu.addAction(
                    "文件翻译…", lambda: self.triggered.emit("ai.file_translate", {})
                ),
                "tb.ai.file_translate",
            )
        )
        self.btn_ai.setMenu(ai_menu)
        self.btn_ai.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        layout.addWidget(self.btn_ai)

        self.btn_translate = QToolButton(self)
        self.btn_translate.setText("⇄ 翻译")
        self.btn_translate.setToolTip("翻译当前选中的单元格")
        self.btn_translate.clicked.connect(lambda: self.triggered.emit("translate.cell", {}))
        layout.addWidget(self.btn_translate)

        # 项目 7 — 「在线表格 ▾」按钮已迁移到「科目释义与预算」栏，
        # 这里不再保留，避免顶栏元素过密。
        layout.addStretch(1)

        # Counter on the far right (item 23)
        self.label_counter = QLabel("已加载 0 / 通过筛选 0 / 显示 0")
        self.label_counter.setStyleSheet("color:#555;padding-right:6px;")
        layout.addWidget(self.label_counter)

        self.retranslate()  # 按当前语言渲染所有文字(req#4)

    # ---- helpers ----------------------------------------------------------
    def _mk_menu_button(self, text: str, entries) -> QToolButton:
        """entries: ``None``(分隔) 或 ``(action_id, label)`` 或 ``(action_id, label, i18n_key)``。
        带 i18n_key 的菜单项会登记进 ``self._i18n_actions`` 供 ``retranslate`` 重译。"""
        btn = QToolButton(self)
        btn.setText(text)
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(btn)
        for entry in entries:
            if entry is None:
                menu.addSeparator()
                continue
            action_id, label = entry[0], entry[1]
            key = entry[2] if len(entry) > 2 else None
            action = QAction(label, btn)
            action.triggered.connect(lambda _, aid=action_id: self.triggered.emit(aid, {}))
            menu.addAction(action)
            if key:
                self._i18n_actions.append((action, key))
        btn.setMenu(menu)
        return btn

    def _vline(self) -> QFrame:
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        return line

    # ---- public state ----------------------------------------------------
    def set_view_mode(self, mode: str) -> None:
        self.btn_view_cost_summary.setChecked(mode == "cost_summary")
        self.btn_view_project_info.setChecked(mode == "project_info")
        self.btn_view_costcode.setChecked(mode == "cost_code")
        self.btn_view_contract.setChecked(mode == "contract")
        self.btn_view_flow.setChecked(mode == "flow")
        self.btn_view_supplier.setChecked(mode == "supplier")
        self.btn_view_metrics.setChecked(mode == "metrics")
        self.btn_view_fee_category.setChecked(mode == "fee_category")

    def set_counter(self, all_cnt: int, filtered_cnt: int, visible_cnt: int) -> None:
        from costflow.services.i18n import t

        self._last_counts = (all_cnt, filtered_cnt, visible_cnt)
        self.label_counter.setText(
            t("tb.counter").format(
                all=f"{all_cnt:,}", filtered=f"{filtered_cnt:,}", visible=f"{visible_cnt:,}"
            )
        )

    def set_split_rows_hidden(self, hidden: bool) -> None:
        """Mirror the split-row visibility toggle without re-emitting."""
        from costflow.services.i18n import t

        self.btn_hide_splits.blockSignals(True)
        self.btn_hide_splits.setChecked(hidden)
        self.btn_hide_splits.setText(t("tb.splits"))
        self.btn_hide_splits.setToolTip(
            t("tb.splits.tip_hidden") if hidden else t("tb.splits.tip_shown")
        )
        self.btn_hide_splits.blockSignals(False)

    def retranslate(self) -> None:
        """按当前语言重译顶部工具栏所有文字(req#4 E-M1)。主数据增删改导入按钮文案由控制器
        按视角上下文化设置, 不在此重译(避免覆盖)。"""
        import costflow.i18n_strings  # noqa: F401 — 确保词条已注册(导入触发 install)
        from costflow.services.i18n import t

        pairs = [
            (self.btn_auto_update, "tb.auto_update", None),
            (self.btn_import_help, "tb.import_help", "tb.import_help.tip"),
            (self.btn_export, "tb.export", None),
            (self.btn_save, "tb.save", None),
            (self.btn_recalc, "tb.recalc", "tb.recalc.tip"),
            (self.btn_view_cost_summary, "view.cost_summary", "tb.view.cost_summary.tip"),
            (self.btn_view_project_info, "view.project_info", None),
            (self.btn_view_flow, "view.flow", None),
            (self.btn_view_contract, "view.contract", None),
            (self.btn_view_costcode, "view.cost_code", None),
            (self.btn_view_supplier, "view.supplier", None),
            (self.btn_view_metrics, "view.metrics", None),
            (self.btn_view_fee_category, "view.fee_category", None),
            (self.btn_undo, "tb.undo", "tb.undo.tip"),
            (self.btn_redo, "tb.redo", "tb.redo.tip"),
            (self.btn_columns, "tb.columns", "tb.columns.tip"),
            (self.btn_hide_splits, "tb.splits", "tb.splits.tip"),
            (self.btn_ai, "tb.ai", "tb.ai.tip"),
            (self.btn_translate, "tb.translate", "common.translate_cell"),
        ]
        for widget, text_key, tip_key in pairs:
            widget.setText(t(text_key))
            if tip_key:
                widget.setToolTip(t(tip_key))
        for action, key in self._i18n_actions:
            try:
                action.setText(t(key))
            except RuntimeError:  # 已删除的 QAction(理论上不会), 跳过
                pass
        self.set_counter(*self._last_counts)

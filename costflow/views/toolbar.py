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
    QHBoxLayout, QMenu, QPushButton, QSizePolicy, QToolButton, QWidget, QLabel, QFrame,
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

        # ---- 自动更新数据库 ----
        self.btn_auto_update = self._mk_menu_button("⟳ 自动更新 ▾", [
            ("auto_update.speed_lark",   "Speed Lark"),
            ("auto_update.ramp",         "Ramp"),
            ("auto_update.payment_lark", "Payment Lark"),
            ("auto_update.project",      "Project"),
        ])
        layout.addWidget(self.btn_auto_update)
        self.btn_auto_update.setVisible(False)

        # ---- 手动导入数据库 ----
        self.btn_manual_import = self._mk_menu_button("⤓ 手动导入 ▾", [
            ("manual_import.speed_lark",   "Speed Lark"),
            ("manual_import.ramp",         "Ramp"),
            ("manual_import.payment_lark", "Payment Lark"),
            ("manual_import.project",      "Project"),
            ("manual_import.budget",       "Budget 文件"),
            ("manual_import.dynamic_cost", "线上动态成本文件"),
            ("manual_import.feishu_dynamic_cost", "飞书线上动态成本链接"),
            ("manual_import.scope",        "科目释义文件"),
            None,
            ("manual_import.format_help",  "导入文件的格式说明…"),
        ])
        layout.addWidget(self.btn_manual_import)

        # ---- 导出数据库 ----
        self.btn_export = self._mk_menu_button("⤒ 导出 ▾", [
            ("export.current.xlsx", "导出当前显示页面 (Excel)"),
            ("export.current.csv",  "导出当前显示页面 (CSV)"),
            None,
            ("export.selected.xlsx", "导出选择项目 (Excel)"),
            ("export.selected.csv",  "导出选择项目 (CSV)"),
            None,
            ("export.all.xlsx",      "导出所有项目 (Excel)"),
            ("export.all.csv",       "导出所有项目 (CSV)"),
        ])
        layout.addWidget(self.btn_export)

        # ---- 保存及同步 ----
        self.btn_save = self._mk_menu_button("◷ 保存/同步 ▾", [
            ("save.local",  "保存至本地"),
            ("sync.upload", "上传修改至云端"),
            ("sync.pull",   "从其他用户同步修改"),
        ])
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
        self.btn_view_cost_summary.clicked.connect(lambda: self.triggered.emit("view.cost_summary", {}))
        layout.addWidget(self.btn_view_cost_summary)

        self.btn_view_project_info = QToolButton(self)
        self.btn_view_project_info.setCheckable(True)
        self.btn_view_project_info.setText("项目信息")
        self.btn_view_project_info.setToolTip("Project master + profile 面积信息表")
        self.btn_view_project_info.setAutoExclusive(True)
        self.btn_view_project_info.clicked.connect(lambda: self.triggered.emit("view.project_info", {}))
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
        self.btn_view_fee_category.clicked.connect(lambda: self.triggered.emit("view.fee_category", {}))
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
        self.btn_master_import.setToolTip("从含 Project / Vendor 工作表的 Excel 批量导入标准项目与供应商")
        self.btn_master_import.clicked.connect(lambda: self.triggered.emit("master.import", {}))
        self.btn_master_import.setVisible(False)
        layout.addWidget(self.btn_master_import)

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

        # ---- Undo / Redo (item 9) ----
        self.btn_undo = QToolButton(self)
        self.btn_undo.setText("↶ 撤销")
        self.btn_undo.setToolTip("撤销 (Ctrl+Z)")
        self.btn_undo.clicked.connect(lambda: self.triggered.emit("edit.undo", {}))
        layout.addWidget(self.btn_undo)
        self.btn_redo = QToolButton(self)
        self.btn_redo.setText("↷ 重做")
        self.btn_redo.setToolTip("重做 (Ctrl+Y)")
        self.btn_redo.clicked.connect(lambda: self.triggered.emit("edit.redo", {}))
        layout.addWidget(self.btn_redo)

        layout.addWidget(self._vline())

        # ---- Hide/show columns ----
        self.btn_columns = QToolButton(self)
        self.btn_columns.setText("☷ 列显示 ▾")
        self.btn_columns.setToolTip("显示/隐藏列")
        self.btn_columns.clicked.connect(lambda: self.triggered.emit("columns.toggle", {}))
        layout.addWidget(self.btn_columns)

        # ---- Split page actions ----
        self.btn_hide_splits = QToolButton(self)
        self.btn_hide_splits.setText("⌐ 拆分页面 ▾")
        self.btn_hide_splits.setToolTip("展示/隐藏被拆分行，或打开当前项目所有被拆分行")
        self.btn_hide_splits.setCheckable(True)
        self.btn_hide_splits.setChecked(False)
        split_menu = QMenu(self.btn_hide_splits)
        split_menu.addAction("展示被拆分行", lambda: self.triggered.emit("splits.show", {}))
        split_menu.addAction("隐藏被拆分行", lambda: self.triggered.emit("splits.hide", {}))
        split_menu.addSeparator()
        split_menu.addAction("打开当前项目所有被拆分行", lambda: self.triggered.emit("splits.open_parents", {}))
        self.btn_hide_splits.setMenu(split_menu)
        self.btn_hide_splits.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        layout.addWidget(self.btn_hide_splits)

        layout.addWidget(self._vline())

        # ---- AI + translate ----
        self.btn_ai = QToolButton(self)
        self.btn_ai.setText("✦ AI ▾")
        self.btn_ai.setToolTip("AI 分析功能")
        ai_menu = QMenu(self.btn_ai)
        ai_menu.addAction("分析当前筛选项目", lambda: self.triggered.emit("ai.analyze_filtered", {}))
        ai_menu.addAction("配置 AI 模型 / API Key…", lambda: self.triggered.emit("ai.settings", {}))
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

    # ---- helpers ----------------------------------------------------------
    def _mk_menu_button(self, text: str, entries) -> QToolButton:
        btn = QToolButton(self)
        btn.setText(text)
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(btn)
        for entry in entries:
            if entry is None:
                menu.addSeparator()
                continue
            action_id, label = entry
            action = QAction(label, btn)
            action.triggered.connect(lambda _, aid=action_id: self.triggered.emit(aid, {}))
            menu.addAction(action)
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
        self.label_counter.setText(
            f"已加载 {all_cnt:,} / 通过筛选 {filtered_cnt:,} / 显示 {visible_cnt:,}"
        )

    def set_split_rows_hidden(self, hidden: bool) -> None:
        """Mirror the split-row visibility toggle without re-emitting."""
        self.btn_hide_splits.blockSignals(True)
        self.btn_hide_splits.setChecked(hidden)
        self.btn_hide_splits.setText("⌐ 拆分页面 ▾")
        self.btn_hide_splits.setToolTip(
            ("当前：隐藏被拆分行。可在菜单中展示，或打开当前项目所有被拆分行。"
             if hidden else
             "当前：展示被拆分行。可在菜单中隐藏，或打开当前项目所有被拆分行。")
        )
        self.btn_hide_splits.blockSignals(False)

"""Top toolbar for the CostFlow desktop shell.

The toolbar emits action ids only. Business actions are handled by the main
window/controller layer so the view stays free of local persistence logic.
"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from costflow.services.i18n import t as _ui_t


class TopToolbar(QWidget):
    triggered = pyqtSignal(str, dict)

    def __init__(self, parent=None, *, show_view_buttons: bool = True):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "TopToolbar QToolButton, TopToolbar QPushButton {"
            "  padding: 2px 8px; font-size: 12px; }"
            "TopToolbar QLabel { font-size: 12px; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(3)

        self._i18n_actions: list[tuple[QAction, str]] = []
        self._last_counts = (0, 0, 0)

        self.btn_export = self._mk_menu_button(
            "Export",
            [
                ("export.current.xlsx", "Export current page (Excel)", "tb.export.current.xlsx"),
                ("export.current.csv", "Export current page (CSV)", "tb.export.current.csv"),
                None,
                ("export.selected.xlsx", "Export selected projects (Excel)", "tb.export.selected.xlsx"),
                ("export.selected.csv", "Export selected projects (CSV)", "tb.export.selected.csv"),
                None,
                ("export.all.xlsx", "Export all projects (Excel)", "tb.export.all.xlsx"),
                ("export.all.csv", "Export all projects (CSV)", "tb.export.all.csv"),
            ],
        )
        layout.addWidget(self.btn_export)

        self.btn_view_cost_summary = self._view_button("view.cost_summary", "cost_summary")
        self.btn_view_project_info = self._view_button("view.project_info", "project_info")
        self.btn_view_flow = self._view_button("view.flow", "flow")
        self.btn_view_costcode = self._view_button("view.cost_code", "cost_code")
        self.btn_view_supplier = self._view_button("view.supplier", "supplier")
        self.btn_view_metrics = self._view_button("view.metrics", "metrics")
        self.btn_view_fee_category = self._view_button("view.fee_category", "fee_category")

        for btn in (
            self.btn_view_cost_summary,
            self.btn_view_project_info,
            self.btn_view_flow,
            self.btn_view_costcode,
            self.btn_view_supplier,
            self.btn_view_metrics,
            self.btn_view_fee_category,
        ):
            btn.setVisible(show_view_buttons)
            layout.addWidget(btn)

        self.btn_master_add_row = QToolButton(self)
        self.btn_master_add_row.setProperty("costflow_action_id", "master.add_row")
        self.btn_master_add_row.clicked.connect(lambda: self.triggered.emit("master.add_row", {}))
        self.btn_master_add_row.setVisible(False)
        layout.addWidget(self.btn_master_add_row)

        self.btn_master_del_row = QToolButton(self)
        self.btn_master_del_row.setProperty("costflow_action_id", "master.del_row")
        self.btn_master_del_row.clicked.connect(lambda: self.triggered.emit("master.del_row", {}))
        self.btn_master_del_row.setVisible(False)
        layout.addWidget(self.btn_master_del_row)

        self.btn_master_import = QToolButton(self)
        self.btn_master_import.setProperty("costflow_action_id", "master.import")
        self.btn_master_import.clicked.connect(lambda: self.triggered.emit("master.import", {}))
        self.btn_master_import.setVisible(False)
        layout.addWidget(self.btn_master_import)

        self.btn_supplier_recode = QToolButton(self)
        self.btn_supplier_recode.setProperty("costflow_action_id", "supplier.recode")
        self.btn_supplier_recode.clicked.connect(lambda: self.triggered.emit("supplier.recode", {}))
        self.btn_supplier_recode.setVisible(False)
        layout.addWidget(self.btn_supplier_recode)
        self.btn_ledger_import = QToolButton(self)
        self.btn_ledger_import.setProperty("costflow_action_id", "ledger.import")
        self.btn_ledger_import.clicked.connect(lambda: self.triggered.emit("ledger.import", {}))
        self.btn_ledger_import.setVisible(False)
        layout.addWidget(self.btn_ledger_import)
        self.btn_ledger_reopen = QToolButton(self)
        self.btn_ledger_reopen.setProperty("costflow_action_id", "ledger.reopen")
        self.btn_ledger_reopen.clicked.connect(lambda: self.triggered.emit("ledger.reopen", {}))
        self.btn_ledger_reopen.setVisible(False)
        layout.addWidget(self.btn_ledger_reopen)

        self.btn_master_changelog = QToolButton(self)
        self.btn_master_changelog.setProperty("costflow_action_id", "master.changelog")
        self.btn_master_changelog.clicked.connect(
            lambda: self.triggered.emit("master.changelog", {})
        )
        self.btn_master_changelog.setVisible(False)
        layout.addWidget(self.btn_master_changelog)

        layout.addWidget(self._vline())

        self.btn_undo = QToolButton(self)
        self.btn_undo.setProperty("costflow_action_id", "edit.undo")
        self.btn_undo.clicked.connect(lambda: self.triggered.emit("edit.undo", {}))
        self.btn_undo.setVisible(False)
        layout.addWidget(self.btn_undo)

        self.btn_redo = QToolButton(self)
        self.btn_redo.setProperty("costflow_action_id", "edit.redo")
        self.btn_redo.clicked.connect(lambda: self.triggered.emit("edit.redo", {}))
        self.btn_redo.setVisible(False)
        layout.addWidget(self.btn_redo)

        self.btn_columns = QToolButton(self)
        self.btn_columns.setProperty("costflow_action_id", "columns.toggle")
        self.btn_columns.clicked.connect(lambda: self.triggered.emit("columns.toggle", {}))
        layout.addWidget(self.btn_columns)

        self.btn_hide_splits = QToolButton(self)
        self.btn_hide_splits.setProperty("costflow_action_id", "splits.menu")
        self.btn_hide_splits.setCheckable(True)
        self.btn_hide_splits.setChecked(True)
        split_menu = QMenu(self.btn_hide_splits)
        self._i18n_actions.append(
            (
                split_menu.addAction(
                    _ui_t('tb.splits.hide'), lambda: self.triggered.emit("splits.hide", {})
                ),
                "tb.splits.hide",
            )
        )
        split_menu.addSeparator()
        self._i18n_actions.append(
            (
                split_menu.addAction(
                    _ui_t('tb.splits.open_parents'),
                    lambda: self.triggered.emit("splits.open_parents", {}),
                ),
                "tb.splits.open_parents",
            )
        )
        self.btn_hide_splits.setMenu(split_menu)
        for action, key in self._i18n_actions:
            if key in {"tb.splits.hide", "tb.splits.open_parents"}:
                action.setProperty("costflow_action_id", key[3:])
        self.btn_hide_splits.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        layout.addWidget(self.btn_hide_splits)

        self.btn_open_independent = QToolButton(self)
        self.btn_open_independent.setProperty("costflow_action_id", "view.open_independent")
        self.btn_open_independent.clicked.connect(lambda: self.triggered.emit("view.open_independent", {}))
        layout.addWidget(self.btn_open_independent)

        self.btn_check_update = QToolButton(self)
        self.btn_check_update.setProperty("costflow_action_id", "update.check")
        self.btn_check_update.clicked.connect(lambda: self.triggered.emit("update.check", {}))
        layout.addWidget(self.btn_check_update)

        layout.addStretch(1)
        self.label_counter = QLabel("")
        self.label_counter.setStyleSheet("color:#555;padding-right:6px;")
        layout.addWidget(self.label_counter)

        self.retranslate()

    def _view_button(self, text_key: str, mode: str) -> QToolButton:
        btn = QToolButton(self)
        btn.setProperty("costflow_action_id", f"view.{mode}")
        btn.setCheckable(True)
        btn.setAutoExclusive(True)
        btn.clicked.connect(lambda: self.triggered.emit(f"view.{mode}", {}))
        btn._costflow_i18n_key = text_key
        return btn

    def _mk_menu_button(self, text: str, entries) -> QToolButton:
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
            action.setProperty("costflow_action_id", action_id)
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

    def set_view_mode(self, mode: str) -> None:
        self.btn_view_cost_summary.setChecked(mode == "cost_summary")
        self.btn_view_project_info.setChecked(mode == "project_info")
        self.btn_view_costcode.setChecked(mode == "cost_code")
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
        from costflow.services.i18n import t

        del hidden
        self.btn_hide_splits.blockSignals(True)
        self.btn_hide_splits.setChecked(True)
        self.btn_hide_splits.setText(t("tb.splits"))
        self.btn_hide_splits.setToolTip(t("tb.splits.tip_hidden"))
        self.btn_hide_splits.blockSignals(False)

    def retranslate(self) -> None:
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import t

        self.btn_export.setText(t("tb.export"))
        for btn in (
            self.btn_view_cost_summary,
            self.btn_view_project_info,
            self.btn_view_flow,
            self.btn_view_costcode,
            self.btn_view_supplier,
            self.btn_view_metrics,
            self.btn_view_fee_category,
        ):
            btn.setText(t(getattr(btn, "_costflow_i18n_key", "")))
        self.btn_master_add_row.setText(t("tb.master.add_row"))
        self.btn_master_add_row.setToolTip(t("tb.master.add_row.tip"))
        self.btn_master_del_row.setText(t("tb.master.del_row"))
        self.btn_master_del_row.setToolTip(t("tb.master.del_row.tip"))
        self.btn_master_import.setText(t("tb.master.import_excel"))
        self.btn_master_import.setToolTip(t("tb.master.import_excel.tip"))
        self.btn_ledger_import.setText(t("ledger.import"))
        self.btn_supplier_recode.setText(t("supplier_recode.title"))
        self.btn_open_independent.setText(t("view.open_independent"))
        self.btn_ledger_reopen.setText(t("ledger.reopen"))
        self.btn_master_changelog.setText(t("tb.master.changelog"))
        self.btn_master_changelog.setToolTip(t("tb.master.changelog.tip"))
        self.btn_undo.setText(t("tb.undo"))
        self.btn_undo.setToolTip(t("tb.undo.tip"))
        self.btn_redo.setText(t("tb.redo"))
        self.btn_redo.setToolTip(t("tb.redo.tip"))
        self.btn_columns.setText(t("tb.columns"))
        self.btn_check_update.setText(t("tb.update.check"))
        self.btn_columns.setToolTip(t("tb.columns.tip"))
        self.btn_hide_splits.setText(t("tb.splits"))
        self.btn_hide_splits.setToolTip(t("tb.splits.tip"))
        for action, key in self._i18n_actions:
            try:
                action.setText(t(key))
            except RuntimeError:
                pass
        self.set_counter(*self._last_counts)

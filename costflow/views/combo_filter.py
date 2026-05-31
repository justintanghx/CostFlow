"""Combo filter widget — fixes item 21 bugs.

Two BUGs from the spec:

  1. **Checked columns weren't honored.** The legacy ``CheckableComboBox``
     returned the column *labels*, but downstream filter code keyed on
     *internal column keys*. We now store ``(key, label)`` per item and
     return keys exclusively.

  2. **Cramped UI when many conditions added.** Conditions are now wrapped
     in a ``QScrollArea`` so adding rows scrolls instead of squashing. Each
     row uses ``QGridLayout`` that wraps after every 4 widgets.

Public widget: ``ComboFilterPanel``. Emits ``filterChanged`` when the user
clicks the apply / clear controls, so typing in the condition box does not
rebuild the heavy v2 grid on every keystroke.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Dict, List, Optional, Set, Tuple

from PyQt6.QtCore import QDate, Qt, pyqtSignal
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListView, QPushButton, QScrollArea, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

from ..filter_terms import join_filter_terms, parse_filter_terms


@dataclass
class ComboCondition:
    keys: List[str] = field(default_factory=list)   # column keys to search in
    exclude: bool = False                            # 包含 / 不包含
    all_fields: bool = False                         # 任一列 / 全部列
    terms: List[str] = field(default_factory=list)  # parsed keywords
    date_from: Optional[date] = None
    date_to: Optional[date] = None

    def is_empty(self) -> bool:
        return not self.terms and not (self.date_from or self.date_to)


LOGIC_ALL = "all"
LOGIC_ANY = "any"


# ---------------------------------------------------------------------------
# Multi-checkable combo (key-aware version)
# ---------------------------------------------------------------------------

class KeyedCheckCombo(QComboBox):
    """Like the legacy CheckableComboBox but stores (key, label) tuples
    and returns keys via ``checked_keys()``."""
    checkedChanged = pyqtSignal()

    def __init__(self, items: List[Tuple[str, str]], placeholder: str = "选择列…", parent=None):
        super().__init__(parent)
        self._keep_popup_open = False
        self.setEditable(True)
        self.lineEdit().setReadOnly(True)
        self._placeholder = placeholder
        self._model = QStandardItemModel(self)
        self.setModel(self._model)
        self.setView(QListView(self))
        self.view().setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self.view().pressed.connect(self._on_pressed)
        self.set_items(items)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._refresh_display()

    def set_items(self, items: List[Tuple[str, str]]) -> None:
        self._model.clear()
        for key, label in items:
            it = QStandardItem(label)
            it.setData(key, Qt.ItemDataRole.UserRole + 1)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            it.setCheckState(Qt.CheckState.Unchecked)
            self._model.appendRow(it)

    def _on_pressed(self, index) -> None:
        item = self._model.itemFromIndex(index)
        if item:
            item.setCheckState(
                Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )
            self._refresh_display()
            self._keep_popup_open = True
            self.checkedChanged.emit()

    def hidePopup(self) -> None:
        if self._keep_popup_open:
            self._keep_popup_open = False
            return
        super().hidePopup()

    def _refresh_display(self) -> None:
        labels = [self._model.item(i).text()
                  for i in range(self._model.rowCount())
                  if self._model.item(i).checkState() == Qt.CheckState.Checked]
        if not labels:
            self.setCurrentText(self._placeholder)
        else:
            self.setCurrentText(", ".join(labels))

    def checked_keys(self) -> List[str]:
        keys: List[str] = []
        selected_rows = {ix.row() for ix in self.view().selectionModel().selectedRows()} if self.view().selectionModel() else set()
        for i in range(self._model.rowCount()):
            item = self._model.item(i)
            if item.checkState() == Qt.CheckState.Checked or i in selected_rows:
                key = item.data(Qt.ItemDataRole.UserRole + 1)
                if key not in keys:
                    keys.append(key)
        return keys

    def set_checked_keys(self, keys: Set[str]) -> None:
        for i in range(self._model.rowCount()):
            it = self._model.item(i)
            k = it.data(Qt.ItemDataRole.UserRole + 1)
            it.setCheckState(Qt.CheckState.Checked if k in keys else Qt.CheckState.Unchecked)
        self._refresh_display()


# ---------------------------------------------------------------------------
# One row inside the panel
# ---------------------------------------------------------------------------

class _ConditionRow(QFrame):
    changed = pyqtSignal()
    removeRequested = pyqtSignal(object)

    def __init__(
        self,
        available_fields: List[Tuple[str, str]],
        date_field_key: str,
        default_keys: Optional[Set[str]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._date_key = date_field_key
        self._fields = available_fields

        # Three-row grid: row 0 = column selector + mode + remove; row 1 = terms; row 2 = date
        grid = QGridLayout(self)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)

        self.col_combo = KeyedCheckCombo(available_fields, placeholder="选择列…", parent=self)
        self.col_combo.setMinimumWidth(220)
        if default_keys:
            self.col_combo.set_checked_keys(default_keys)
        grid.addWidget(QLabel("列:"), 0, 0)
        grid.addWidget(self.col_combo, 0, 1)

        self.mode_combo = QComboBox(self)
        self.mode_combo.addItems(["包含", "不包含"])
        grid.addWidget(QLabel("模式:"), 0, 2)
        grid.addWidget(self.mode_combo, 0, 3)

        self.scope_combo = QComboBox(self)
        self.scope_combo.addItems(["任一列匹配", "全部列匹配"])
        grid.addWidget(QLabel("范围:"), 0, 4)
        grid.addWidget(self.scope_combo, 0, 5)

        self.btn_remove = QToolButton(self)
        self.btn_remove.setText("✕")
        self.btn_remove.clicked.connect(lambda: self.removeRequested.emit(self))
        grid.addWidget(self.btn_remove, 0, 6)

        # Row 1 — keywords
        grid.addWidget(QLabel("关键字:"), 1, 0)
        self.terms_edit = QLineEdit(self)
        self.terms_edit.setPlaceholderText("多个值用换行或 ||；逗号按文本处理，例如 2 Lowery Dr, Atherton")
        grid.addWidget(self.terms_edit, 1, 1, 1, 6)

        # Row 2 — date range stays hidden until the user enables it.
        self.chk_date_enabled = QCheckBox("启用日期范围", self)
        grid.addWidget(self.chk_date_enabled, 2, 0)
        self.date_from = QDateEdit(self)
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_from.setDate(QDate())
        self.date_from.setSpecialValueText(" ")
        self.date_to = QDateEdit(self)
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        self.date_to.setDate(QDate())
        self.date_to.setSpecialValueText(" ")

        date_row = QHBoxLayout()
        date_row.setContentsMargins(0, 0, 0, 0)
        date_row.addWidget(self.date_from)
        date_row.addWidget(QLabel(" — "))
        date_row.addWidget(self.date_to)
        date_row.addStretch(1)
        wrap = QWidget(self)
        wrap.setLayout(date_row)
        self._date_wrap = wrap
        wrap.setVisible(False)
        grid.addWidget(wrap, 2, 1, 1, 6)

        for w in (self.col_combo, self.mode_combo, self.scope_combo,
                  self.terms_edit, self.date_from, self.date_to):
            if hasattr(w, "checkedChanged"):
                w.checkedChanged.connect(self._emit_changed)
            if hasattr(w, "currentTextChanged"):
                w.currentTextChanged.connect(self._emit_changed)
            if hasattr(w, "textChanged"):
                w.textChanged.connect(self._emit_changed)
            if hasattr(w, "dateChanged"):
                w.dateChanged.connect(self._emit_changed)
        self.chk_date_enabled.toggled.connect(self._on_date_enabled_changed)

    def _emit_changed(self, *_):
        self.changed.emit()

    def _on_date_enabled_changed(self, checked: bool) -> None:
        self._date_wrap.setVisible(checked)
        self.changed.emit()

    def to_condition(self) -> ComboCondition:
        keys = self.col_combo.checked_keys()
        terms_raw = self.terms_edit.text().strip()
        terms = parse_filter_terms(terms_raw)
        # QDateEdit may coerce an invalid QDate() placeholder to its minimum
        # date (2000-01-01 on this platform). Treat date widgets as active only
        # when the user explicitly includes the date-capable column.
        use_date = self.chk_date_enabled.isChecked()
        d_from = self.date_from.date().toPyDate() if use_date and self.date_from.date().isValid() and self.date_from.date() != QDate() else None
        d_to = self.date_to.date().toPyDate() if use_date and self.date_to.date().isValid() and self.date_to.date() != QDate() else None
        return ComboCondition(
            keys=keys,
            exclude=self.mode_combo.currentIndex() == 1,
            all_fields=self.scope_combo.currentIndex() == 1,
            terms=terms,
            date_from=d_from,
            date_to=d_to,
        )

    def restore(self, cond: ComboCondition) -> None:
        self.col_combo.set_checked_keys(set(cond.keys))
        self.mode_combo.setCurrentIndex(1 if cond.exclude else 0)
        self.scope_combo.setCurrentIndex(1 if cond.all_fields else 0)
        self.terms_edit.setText(join_filter_terms(cond.terms))
        date_enabled = bool(cond.date_from or cond.date_to)
        self.chk_date_enabled.setChecked(date_enabled)
        self._date_wrap.setVisible(date_enabled)


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

class ComboFilterPanel(QWidget):
    filterChanged = pyqtSignal()

    def __init__(self, available_fields: List[Tuple[str, str]],
                 date_field_key: str = "request_no", parent=None):
        super().__init__(parent)
        self._fields = available_fields
        self._date_key = date_field_key
        self._default_keys: Set[str] = {"flow_detail", "payee", "project_name", "sw_cost_code"}
        self._logic = LOGIC_ALL

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(4)

        # Header buttons
        bar = QHBoxLayout()
        bar.setSpacing(4)
        bar.addWidget(QLabel("组合筛选"))
        bar.addStretch(1)
        self.btn_logic = QPushButton("逻辑：满足全部", self)
        self.btn_logic.setCheckable(True)
        self.btn_logic.setToolTip("切换多条组合条件之间的关系：满足全部 / 满足任一。点击确认筛选后生效。")
        self.btn_logic.toggled.connect(self._on_logic_toggled)
        bar.addWidget(self.btn_logic)
        btn_add = QPushButton("＋ 添加条件")
        btn_add.clicked.connect(self.add_row)
        bar.addWidget(btn_add)
        btn_clear = QPushButton("清空条件")
        btn_clear.clicked.connect(self.clear)
        bar.addWidget(btn_clear)
        from . import CONFIRM_FILTER_BTN_STYLE, CONFIRM_FILTER_BTN_LABEL
        btn_apply = QPushButton(CONFIRM_FILTER_BTN_LABEL)
        btn_apply.setStyleSheet(CONFIRM_FILTER_BTN_STYLE)
        btn_apply.setToolTip("勾选/输入条件后点击此按钮才会重新筛选数据展示栏。")
        btn_apply.clicked.connect(self.filterChanged.emit)
        bar.addWidget(btn_apply)
        outer.addLayout(bar)

        # Scroll area containing rows (item 21 fix #2)
        self._rows: List[_ConditionRow] = []
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setMinimumHeight(120)
        self._scroll.setMaximumHeight(280)
        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(2, 2, 2, 2)
        self._content_layout.setSpacing(4)
        self._content_layout.addStretch(1)
        self._scroll.setWidget(self._content)
        outer.addWidget(self._scroll)

        # Start with one row.
        self.add_row()

    # ---- row management --------------------------------------------------
    def add_row(self) -> _ConditionRow:
        row = _ConditionRow(self._fields, self._date_key, self._default_keys, self)
        row.removeRequested.connect(self.remove_row)
        # Insert before the stretch
        self._content_layout.insertWidget(self._content_layout.count() - 1, row)
        self._rows.append(row)
        return row

    def remove_row(self, row: _ConditionRow) -> None:
        if row in self._rows:
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()

    def clear(self) -> None:
        for r in list(self._rows):
            self.remove_row(r)
        # Keep at least one row.
        self.add_row()
        self.filterChanged.emit()

    def conditions(self) -> List[ComboCondition]:
        conditions: List[ComboCondition] = []
        for row in self._rows:
            cond = row.to_condition()
            if not cond.is_empty():
                conditions.append(cond)
        return conditions

    def logic(self) -> str:
        return self._logic

    def _on_logic_toggled(self, checked: bool) -> None:
        self._logic = LOGIC_ANY if checked else LOGIC_ALL
        self.btn_logic.setText("逻辑：满足任一" if checked else "逻辑：满足全部")

    # ------------------------------------------------------------------
    # Phase 7.2 — populate default filters after a workbook load.
    # ------------------------------------------------------------------
    def apply_default_conditions(self, defaults: List[ComboCondition]) -> None:
        """Replace the current rows with the supplied default conditions.

        Each ``ComboCondition`` becomes one row; ``terms`` are joined with
        newlines, ``keys`` map back to the column-selector checkbox state.
        Emits ``filterChanged`` once at the end so the grid refreshes.
        """
        if not defaults:
            return
        # Clear all rows first.
        for r in list(self._rows):
            self._rows.remove(r)
            r.setParent(None)
            r.deleteLater()
        # Build a new row per default condition.
        for cond in defaults:
            row = _ConditionRow(self._fields, self._date_key, set(), self)
            row.removeRequested.connect(self.remove_row)
            row.restore(cond)
            self._content_layout.insertWidget(self._content_layout.count() - 1, row)
            self._rows.append(row)
        # Ensure at least one row remains visible.
        if not self._rows:
            self.add_row()
        self.filterChanged.emit()

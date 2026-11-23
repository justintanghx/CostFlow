"""Excel-like header menu (Phase 8.2).

Triggered when the user clicks a leaf-column label in the grouped header.
Provides:

* 升序 / 降序 / 取消排序
* 文本搜索 + 多选 checklist (全选 / 反选 / 清空)
* 文本条件 (包含 / 不包含 / 等于 / 不等于)
* 数值范围 (>= / <=)

Returns a :class:`HeaderFilterSpec` so the caller can apply the filter
externally (the dialog doesn't touch the data model directly).
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from costflow import ui_colors
from costflow.services.header_filter_spec import (
    _TEXT_MODE_KEYS,
    SORT_ASC,
    SORT_DESC,
    SORT_NONE,
    TEXT_CONTAINS,
    TEXT_ENDS,
    TEXT_EQUALS,
    TEXT_JOIN_AND,
    TEXT_JOIN_OR,
    TEXT_MODES,
    TEXT_NOT_CONTAINS,
    TEXT_NOT_EQUALS,
    TEXT_STARTS,
    HeaderFilterSpec,
    _norm_color,
)
from costflow.services.i18n import t as _ui_t
from costflow.views.app_widgets import CheckListWidget

__all__ = [
    "SORT_ASC",
    "SORT_DESC",
    "SORT_NONE",
    "TEXT_CONTAINS",
    "TEXT_ENDS",
    "TEXT_EQUALS",
    "TEXT_JOIN_AND",
    "TEXT_JOIN_OR",
    "TEXT_MODES",
    "TEXT_NOT_CONTAINS",
    "TEXT_NOT_EQUALS",
    "TEXT_STARTS",
    "ExcelHeaderMenu",
    "HeaderFilterSpec",
]

# 单元格背景颜色 → 人类可读标签 (颜色筛选用)。色值统一取自 costflow.ui_colors(精简调色板)。
_COLOR_LABEL_KEYS = {
    "": "column_filter.color.none",
    ui_colors.RECOGNITION_UNMATCHED: "column_filter.color.recognition_error",
    ui_colors.RECOGNITION_EMPTY: "column_filter.color.recognition_empty",
    ui_colors.USER_MODIFIED: "column_filter.color.modified",
    ui_colors.WARN: "column_filter.color.review",
    ui_colors.UNCONFIRMED_BG: "column_filter.color.unconfirmed",
    ui_colors.SUGGESTION: "column_filter.color.suggestion",
    ui_colors.LEVEL_L1: "column_filter.color.flow",
    ui_colors.LEVEL_SUB: "column_filter.color.split",
}


def _color_label(color: str) -> str:
    c = _norm_color(color)
    key = _COLOR_LABEL_KEYS.get(c) or _COLOR_LABEL_KEYS.get(c.title())
    return _ui_t(key) if key else (c or _ui_t("column_filter.color.none"))


class ExcelHeaderMenu(QDialog):
    """Modal popup positioned near the clicked header cell."""

    def __init__(
        self,
        column_key: str,
        column_label: str,
        candidate_values: Sequence[str],
        *,
        current_sort: str = SORT_NONE,
        current_spec: HeaderFilterSpec | None = None,
        candidate_colors: Sequence[str] = (),
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Popup)
        self.setWindowTitle(_ui_t("column_filter.title").format(column=column_label))
        self.setMinimumWidth(360)
        self._column_key = column_key
        self._column_label = column_label
        self._initial_spec = current_spec
        self._explicit_checklist_action = False
        self.color_list = None  # set when ≥2 distinct colours exist
        self._build_ui(candidate_values, current_sort, candidate_colors)
        if current_spec is not None and not current_spec.cleared:
            self._restore_spec(current_spec)

    def _restore_spec(self, spec: HeaderFilterSpec) -> None:
        for box, mode in ((self.text_mode, spec.text_mode), (self.text_mode2, spec.text_mode2)):
            index = box.findData(mode)
            if index >= 0:
                box.setCurrentIndex(index)
        self.text_input.setText(spec.text_query)
        self.text_input2.setText(spec.text_query2)
        (self.rb_join_or if spec.text_join == TEXT_JOIN_OR else self.rb_join_and).setChecked(True)
        if spec.num_min is not None:
            self.num_min.setValue(spec.num_min)
        if spec.num_max is not None:
            self.num_max.setValue(spec.num_max)
        if self.color_list is not None:
            colors = {_norm_color(color) for color in spec.selected_colors or ()}
            for i in range(self.color_list.count()):
                item = self.color_list.item(i)
                selected = _norm_color(item.data(Qt.ItemDataRole.UserRole)) in colors
                item.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)

    def position_at(self, anchor) -> None:
        screen = QApplication.screenAt(anchor) or self.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry().adjusted(8, 8, -8, -8)
        self.setMinimumSize(min(360, available.width()), 0)
        self.setMaximumSize(available.size())
        self.resize(min(440, available.width()), min(560, available.height()))
        x, y = anchor.x(), anchor.y()
        if x + self.width() > available.right() + 1:
            x = anchor.x() - self.width()
        if y + self.height() > available.bottom() + 1:
            y = anchor.y() - self.height()
        self.move(max(available.left(), min(x, available.right() - self.width() + 1)),
                  max(available.top(), min(y, available.bottom() - self.height() + 1)))

    def _build_ui(
        self, candidate_values: Sequence[str], current_sort: str, candidate_colors: Sequence[str] = ()
    ) -> None:
        frame = QVBoxLayout(self)
        frame.setContentsMargins(8, 8, 8, 8)
        body = QWidget(self)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        frame.addWidget(scroll, 1)
        outer = QVBoxLayout(body)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        outer.addWidget(QLabel(f"<b>{self._column_label}</b>"))

        # ---- sort buttons (single row) ----
        sort_box = QGroupBox(_ui_t("column_filter.sort.label"), self)
        sort_row = QHBoxLayout(sort_box)
        self.rb_sort_none = QRadioButton(_ui_t("column_filter.sort.none"), sort_box)
        self.rb_sort_asc = QRadioButton(_ui_t("column_filter.sort.ascending"), sort_box)
        self.rb_sort_desc = QRadioButton(_ui_t("column_filter.sort.descending"), sort_box)
        sort_row.addWidget(self.rb_sort_none)
        sort_row.addWidget(self.rb_sort_asc)
        sort_row.addWidget(self.rb_sort_desc)
        sort_row.addStretch()
        {SORT_NONE: self.rb_sort_none,
         SORT_ASC: self.rb_sort_asc,
         SORT_DESC: self.rb_sort_desc}.get(current_sort, self.rb_sort_none).setChecked(True)
        outer.addWidget(sort_box)

        # ---- tabbed filters ----
        tabs = QTabWidget(self)
        outer.addWidget(tabs, 1)

        # Tab 1: checklist
        check_tab = QWidget(tabs)
        cv = QVBoxLayout(check_tab)
        cv.setContentsMargins(4, 4, 4, 4)
        self.search_box = QLineEdit(check_tab)
        self.search_box.setPlaceholderText(_ui_t("ui.chrome.search_value"))
        self.search_box.textChanged.connect(self._on_search)
        cv.addWidget(self.search_box)
        actions = QHBoxLayout()
        btn_all = QPushButton(_ui_t("dlg.restore.select_all"), check_tab)
        btn_none = QPushButton(_ui_t("ui.chrome.invert"), check_tab)
        btn_clear = QPushButton(_ui_t("common.clear"), check_tab)
        btn_all.clicked.connect(lambda: self._set_all(True))
        btn_none.clicked.connect(self._invert)
        btn_clear.clicked.connect(lambda: self._set_all(False))
        actions.addWidget(btn_all)
        actions.addWidget(btn_none)
        actions.addWidget(btn_clear)
        actions.addStretch()
        cv.addLayout(actions)
        # ④ 列筛选：点行或点 checkbox 都切换勾选(单次)，勾选是唯一口径（Excel/WPS 式）。
        # show_only_btn=True: 鼠标悬停时右侧出现「仅选此项」悬浮按钮（WPS 式，不需右键）。
        self.list_widget = CheckListWidget(check_tab, show_only_btn=True, only_callback=self._select_only_value)
        cv.addWidget(self.list_widget, 1)
        initial = self._initial_spec
        selected_values = initial.selected_values if initial is not None and not initial.cleared else None
        for v in sorted(set(candidate_values)):
            # Set every role before attaching the item. Otherwise each option
            # emits repeated data changes into the model before the popup opens.
            it = QListWidgetItem(_ui_t("filter.empty_value") if v == "" else v)
            it.setData(Qt.ItemDataRole.UserRole, v)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = selected_values is None or v in selected_values
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.list_widget.addItem(it)
        tabs.addTab(check_tab, _ui_t("column_filter.tab.checklist"))

        # Tab 2: text condition —— 条件1 +（与/或）+ 条件2(自定义筛选)。
        # 只填条件1 = 普通文本筛选；两条都填 = WPS「自定义筛选」(按 与/或 组合)。
        text_tab = QWidget(tabs)
        tf = QFormLayout(text_tab)
        self.text_mode = QComboBox(text_tab)
        for mode in TEXT_MODES:
            self.text_mode.addItem(_ui_t(_TEXT_MODE_KEYS[mode]), mode)
        self.text_input = QLineEdit(text_tab)
        tf.addRow(_ui_t("column_filter.text.condition_1"), self.text_mode)
        tf.addRow(_ui_t("column_filter.text.value_1"), self.text_input)
        # 与/或 组合方式(默认「与」)
        join_box = QWidget(text_tab)
        join_row = QHBoxLayout(join_box)
        join_row.setContentsMargins(0, 0, 0, 0)
        self.rb_join_and = QRadioButton(_ui_t("column_filter.text.join_and"), join_box)
        self.rb_join_or = QRadioButton(_ui_t("column_filter.text.join_or"), join_box)
        self.rb_join_and.setChecked(True)
        join_row.addWidget(self.rb_join_and)
        join_row.addWidget(self.rb_join_or)
        join_row.addStretch()
        tf.addRow(_ui_t("column_filter.text.join_label"), join_box)
        self.text_mode2 = QComboBox(text_tab)
        for mode in TEXT_MODES:
            self.text_mode2.addItem(_ui_t(_TEXT_MODE_KEYS[mode]), mode)
        self.text_input2 = QLineEdit(text_tab)
        tf.addRow(_ui_t("column_filter.text.condition_2"), self.text_mode2)
        tf.addRow(_ui_t("column_filter.text.value_2"), self.text_input2)
        tabs.addTab(text_tab, _ui_t("column_filter.tab.text"))

        # Tab 3: number range
        num_tab = QWidget(tabs)
        nf = QFormLayout(num_tab)
        self.num_min = QDoubleSpinBox(num_tab)
        self.num_min.setRange(-1e12, 1e12)
        self.num_min.setDecimals(2)
        self.num_min.setSpecialValueText(_ui_t("column_filter.number.no_min"))
        self.num_min.setValue(self.num_min.minimum())
        self.num_max = QDoubleSpinBox(num_tab)
        self.num_max.setRange(-1e12, 1e12)
        self.num_max.setDecimals(2)
        self.num_max.setSpecialValueText(_ui_t("column_filter.number.no_max"))
        self.num_max.setValue(self.num_max.maximum())
        nf.addRow("≥", self.num_min)
        nf.addRow("≤", self.num_max)
        tabs.addTab(num_tab, _ui_t("column_filter.tab.number"))

        # Tab 4: 按颜色筛选 (Excel 式) — 仅当该列出现 ≥2 种背景色时才有意义。
        norm_colors = []
        seen_c = set()
        selected_colors = getattr(self._initial_spec, "selected_colors", None)
        for c in (*candidate_colors, *(selected_colors or ())):
            nc = _norm_color(c)
            if nc not in seen_c:
                seen_c.add(nc)
                norm_colors.append(nc)
        if len(norm_colors) >= 2 or selected_colors is not None:
            color_tab = QWidget(tabs)
            cf = QVBoxLayout(color_tab)
            # 颜色筛选 UX（③ 修复）: 默认全不勾选，勾选哪种颜色就只显示该颜色的行。
            # 旧设计默认全勾，用户点某颜色反而是「取消」该颜色，方向相反导致看起来没效果。
            cf.addWidget(QLabel(_ui_t("column_filter.colors.hint")))
            self.color_list = CheckListWidget(color_tab, show_only_btn=True)
            for nc in norm_colors:
                it = QListWidgetItem(_color_label(nc), self.color_list)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Unchecked)  # 默认不选: 勾了才筛
                it.setData(Qt.ItemDataRole.UserRole, nc)
                if nc:
                    from PyQt6.QtGui import QColor

                    it.setBackground(QColor(nc))
            cf.addWidget(self.color_list, 1)
            tabs.addTab(color_tab, _ui_t("column_filter.tab.color"))

        # ---- bottom buttons ----
        from . import CONFIRM_FILTER_BTN_STYLE
        btn_box = QDialogButtonBox(parent=self)
        ok = btn_box.addButton(_ui_t("filter.apply"), QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setStyleSheet(CONFIRM_FILTER_BTN_STYLE)
        clear = btn_box.addButton(_ui_t('filter.clear'), QDialogButtonBox.ButtonRole.ResetRole)
        cancel = btn_box.addButton(_ui_t('common.cancel'), QDialogButtonBox.ButtonRole.RejectRole)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        clear.clicked.connect(self._on_clear)
        frame.addWidget(btn_box)
        self._cleared = False

    def _on_search(self, q: str) -> None:
        q_low = (q or "").lower()
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            it.setHidden(bool(q_low) and q_low not in it.text().lower())

    def _set_all(self, checked: bool) -> None:
        self._explicit_checklist_action = True
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if not it.isHidden():
                it.setCheckState(state)

    def _invert(self) -> None:
        self._explicit_checklist_action = True
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it.isHidden():
                continue
            it.setCheckState(
                Qt.CheckState.Unchecked
                if it.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )

    def _select_only_value(self, selected_item) -> None:
        self._explicit_checklist_action = True
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            item.setCheckState(Qt.CheckState.Checked if item is selected_item else Qt.CheckState.Unchecked)

    def _on_clear(self) -> None:
        self._cleared = True
        self.accept()

    def result_spec(self) -> HeaderFilterSpec:
        if self._cleared:
            return HeaderFilterSpec(column_key=self._column_key, cleared=True)
        spec = HeaderFilterSpec(column_key=self._column_key)
        if self.rb_sort_asc.isChecked():
            spec.sort = SORT_ASC
        elif self.rb_sort_desc.isChecked():
            spec.sort = SORT_DESC
        # Confirming an unchanged cascaded checklist must keep its original
        # explicit scope, including choices temporarily hidden by other columns.
        total = self.list_widget.count()
        checked: list[str] = []
        candidates: set[str] = set()
        for i in range(total):
            it = self.list_widget.item(i)
            candidates.add(str(it.data(Qt.ItemDataRole.UserRole)))
            if not it.isHidden() and it.checkState() == Qt.CheckState.Checked:
                checked.append(str(it.data(Qt.ItemDataRole.UserRole)))
        initial = getattr(self._initial_spec, "selected_values", None)
        if (initial is not None and not self._explicit_checklist_action and not self.search_box.text().strip()
                and set(checked) == initial.intersection(candidates)):
            spec.selected_values = set(initial)
        elif self._explicit_checklist_action or initial is not None or len(checked) < total or total == 0:
            spec.selected_values = set(checked)
        # Text condition (条件1)
        if self.text_input.text():
            spec.text_mode = str(self.text_mode.currentData() or TEXT_CONTAINS)
            spec.text_query = self.text_input.text().strip()
        elif self.search_box.text().strip() and len(checked) == total:
            # Users naturally type in the first search box and press Apply.
            # Treat that as an Excel-style "contains" filter when no checklist
            # boxes were changed, instead of silently doing nothing.
            spec.text_mode = TEXT_CONTAINS
            spec.text_query = self.search_box.text().strip()
        # 条件2 + 与/或(自定义筛选): 条件2 有值才生效，与/或 决定两条件组合
        if self.text_input2.text():
            spec.text_mode2 = str(self.text_mode2.currentData() or TEXT_CONTAINS)
            spec.text_query2 = self.text_input2.text().strip()
        spec.text_join = TEXT_JOIN_OR if self.rb_join_or.isChecked() else TEXT_JOIN_AND
        # Number range
        nmin = self.num_min.value()
        nmax = self.num_max.value()
        if nmin > self.num_min.minimum():
            spec.num_min = nmin
        if nmax < self.num_max.maximum():
            spec.num_max = nmax
        # 颜色筛选（③ 修复后的语义）: 默认全不勾 = 不筛颜色; 勾了哪些颜色就只显示
        # 那些颜色的行。`if cchecked` 替换旧的 `0 < len < total` 逻辑——新默认是
        # 全不勾，所以「all checked」场景实际上不再出现，保持「有勾=筛」更直观。
        if self.color_list is not None:
            cchecked = []
            for i in range(self.color_list.count()):
                it = self.color_list.item(i)
                if it.checkState() == Qt.CheckState.Checked:
                    cchecked.append(str(it.data(Qt.ItemDataRole.UserRole) or ""))
            if cchecked:
                spec.selected_colors = set(cchecked)
        return spec

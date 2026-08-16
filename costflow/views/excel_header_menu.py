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

from dataclasses import dataclass
from typing import List, Optional, Sequence, Set

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from costflow import ui_colors
from costflow.services.i18n import t as _ui_t
from costflow.views.app_widgets import CheckListWidget

SORT_NONE = ""
SORT_ASC = "asc"
SORT_DESC = "desc"

TEXT_CONTAINS = "contains"
TEXT_NOT_CONTAINS = "not_contains"
TEXT_EQUALS = "equals"
TEXT_NOT_EQUALS = "not_equals"
TEXT_STARTS = "starts_with"
TEXT_ENDS = "ends_with"

# 文本筛选下拉里展示的全部操作符顺序（列筛选 + 自定义筛选共用）。
TEXT_MODES = (
    TEXT_CONTAINS,
    TEXT_NOT_CONTAINS,
    TEXT_EQUALS,
    TEXT_NOT_EQUALS,
    TEXT_STARTS,
    TEXT_ENDS,
)

# 自定义筛选: 条件1 与 条件2 的组合方式。
TEXT_JOIN_AND = "and"
TEXT_JOIN_OR = "or"

_TEXT_MODE_KEYS = {
    TEXT_CONTAINS: "column_filter.text.contains",
    TEXT_NOT_CONTAINS: "column_filter.text.not_contains",
    TEXT_EQUALS: "column_filter.text.equals",
    TEXT_NOT_EQUALS: "column_filter.text.not_equals",
    TEXT_STARTS: "column_filter.text.starts_with",
    TEXT_ENDS: "column_filter.text.ends_with",
}
_LEGACY_TEXT_MODES = {
    "包含": TEXT_CONTAINS,
    "不包含": TEXT_NOT_CONTAINS,
    "等于": TEXT_EQUALS,
    "不等于": TEXT_NOT_EQUALS,
    "开头是": TEXT_STARTS,
    "结尾是": TEXT_ENDS,
}
_LEGACY_TEXT_JOINS = {"与": TEXT_JOIN_AND, "或": TEXT_JOIN_OR}


def _canonical_text_mode(value: object) -> str:
    text = str(value or "")
    return text if text in _TEXT_MODE_KEYS else _LEGACY_TEXT_MODES.get(text, TEXT_CONTAINS)


def _canonical_text_join(value: object) -> str:
    text = str(value or "")
    return text if text in {TEXT_JOIN_AND, TEXT_JOIN_OR} else _LEGACY_TEXT_JOINS.get(
        text, TEXT_JOIN_AND
    )


def _text_cond_ok(mode: str, query: str, value: str) -> bool:
    """单个文本条件是否命中（大小写不敏感）。供 matches() 的条件1/条件2 复用。

    空 query 视为「不筛」→ 直接 True，调用方据此判断条件是否活跃。
    """
    if not query:
        return True
    q = query.lower()
    v = (value or "").lower()
    mode = _canonical_text_mode(mode)
    if mode == TEXT_CONTAINS:
        return q in v
    if mode == TEXT_NOT_CONTAINS:
        return q not in v
    if mode == TEXT_EQUALS:
        return v == q
    if mode == TEXT_NOT_EQUALS:
        return v != q
    if mode == TEXT_STARTS:
        return v.startswith(q)
    if mode == TEXT_ENDS:
        return v.endswith(q)
    return True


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


def _norm_color(color: str) -> str:
    """规范化背景色：去空白、大写；白/空视为"无填充"("")，便于按颜色分组筛选。"""
    c = str(color or "").strip().upper()
    if c in ("", "#FFFFFF", "#FFF", "WHITE"):
        return ""
    return c


def _color_label(color: str) -> str:
    c = _norm_color(color)
    key = _COLOR_LABEL_KEYS.get(c) or _COLOR_LABEL_KEYS.get(c.title())
    return _ui_t(key) if key else (c or _ui_t("column_filter.color.none"))


@dataclass
class HeaderFilterSpec:
    """Output of the Excel-like header menu."""
    column_key: str = ""
    sort: str = SORT_NONE
    selected_values: Optional[Set[str]] = None  # None = no checklist filter
    selected_colors: Optional[Set[str]] = None  # None = no 颜色筛选; else allowed bg hex(含 "")
    text_mode: str = TEXT_CONTAINS
    text_query: str = ""
    text_mode2: str = TEXT_CONTAINS  # 自定义筛选的第二条件
    text_query2: str = ""
    text_join: str = TEXT_JOIN_AND  # 两条件组合: 与/或
    num_min: Optional[float] = None
    num_max: Optional[float] = None
    cleared: bool = False  # True if user clicked 清除筛选

    def is_empty(self) -> bool:
        return (
            self.sort == SORT_NONE
            and self.selected_values is None
            and self.selected_colors is None
            and not self.text_query
            and not self.text_query2
            and self.num_min is None
            and self.num_max is None
        )

    def matches(self, value: str, color: str = "") -> bool:
        """Apply the spec to a single cell value (and optional background color)."""
        if self.selected_colors is not None:
            if _norm_color(color) not in self.selected_colors:
                return False
        if self.selected_values is not None:
            if value not in self.selected_values:
                return False
        if self.text_query or self.text_query2:
            r1 = _text_cond_ok(self.text_mode, self.text_query, value)
            r2 = _text_cond_ok(self.text_mode2, self.text_query2, value)
            if self.text_query and self.text_query2:
                # 自定义筛选: 两条件都活跃 → 按 与/或 组合
                ok = (
                    (r1 or r2)
                    if _canonical_text_join(self.text_join) == TEXT_JOIN_OR
                    else (r1 and r2)
                )
            elif self.text_query:
                ok = r1
            else:
                ok = r2
            if not ok:
                return False
        if self.num_min is not None or self.num_max is not None:
            try:
                num = float(str(value).replace(",", "").replace("$", "").strip())
            except (ValueError, TypeError):
                return False
            if self.num_min is not None and num < self.num_min:
                return False
            if self.num_max is not None and num > self.num_max:
                return False
        return True

    def to_dict(self) -> dict:
        payload = {
            "column_key": self.column_key,
            "sort": self.sort,
            "text_mode": _canonical_text_mode(self.text_mode),
            "text_query": self.text_query,
            "text_mode2": _canonical_text_mode(self.text_mode2),
            "text_query2": self.text_query2,
            "text_join": _canonical_text_join(self.text_join),
            "cleared": self.cleared,
        }
        if self.selected_values is not None:
            payload["selected_values"] = sorted(self.selected_values)
        if self.selected_colors is not None:
            payload["selected_colors"] = sorted(self.selected_colors)
        if self.num_min is not None:
            payload["num_min"] = self.num_min
        if self.num_max is not None:
            payload["num_max"] = self.num_max
        return payload

    @classmethod
    def from_dict(cls, data: dict) -> HeaderFilterSpec:
        selected = data.get("selected_values")
        colors = data.get("selected_colors")
        return cls(
            column_key=str(data.get("column_key") or ""),
            sort=str(data.get("sort") or SORT_NONE),
            selected_values=set(selected) if selected is not None else None,
            selected_colors=set(colors) if colors is not None else None,
            text_mode=_canonical_text_mode(data.get("text_mode")),
            text_query=str(data.get("text_query") or ""),
            text_mode2=_canonical_text_mode(data.get("text_mode2")),
            text_query2=str(data.get("text_query2") or ""),
            text_join=_canonical_text_join(data.get("text_join")),
            num_min=data.get("num_min"),
            num_max=data.get("num_max"),
            cleared=bool(data.get("cleared")),
        )


class ExcelHeaderMenu(QDialog):
    """Modal popup positioned near the clicked header cell."""

    def __init__(
        self,
        column_key: str,
        column_label: str,
        candidate_values: Sequence[str],
        *,
        current_sort: str = SORT_NONE,
        candidate_colors: Sequence[str] = (),
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Popup)
        self.setWindowTitle(_ui_t("column_filter.title").format(column=column_label))
        self.setMinimumWidth(360)
        self._column_key = column_key
        self._column_label = column_label
        self.color_list = None  # set when ≥2 distinct colours exist
        self._build_ui(candidate_values, current_sort, candidate_colors)

    def _build_ui(
        self, candidate_values: Sequence[str], current_sort: str, candidate_colors: Sequence[str] = ()
    ) -> None:
        outer = QVBoxLayout(self)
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
        self.list_widget = CheckListWidget(check_tab, show_only_btn=True)
        cv.addWidget(self.list_widget, 1)
        for v in sorted(set(candidate_values)):
            it = QListWidgetItem(
                _ui_t("filter.empty_value") if v == "" else v,
                self.list_widget,
            )
            it.setData(Qt.ItemDataRole.UserRole, v)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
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
        for c in candidate_colors:
            nc = _norm_color(c)
            if nc not in seen_c:
                seen_c.add(nc)
                norm_colors.append(nc)
        if len(norm_colors) >= 2:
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
        outer.addWidget(btn_box)
        self._cleared = False

    def _on_search(self, q: str) -> None:
        q_low = (q or "").lower()
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            it.setHidden(bool(q_low) and q_low not in it.text().lower())

    def _set_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if not it.isHidden():
                it.setCheckState(state)

    def _invert(self) -> None:
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it.isHidden():
                continue
            it.setCheckState(
                Qt.CheckState.Unchecked
                if it.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )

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
        # Selected checklist values (only when not all are checked).
        total = self.list_widget.count()
        checked: List[str] = []
        for i in range(total):
            it = self.list_widget.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                checked.append(str(it.data(Qt.ItemDataRole.UserRole)))
        if 0 < len(checked) < total:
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

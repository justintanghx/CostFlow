"""QTableView 通用「每列筛选」—— 大改造III 反馈3 / 第二验收批 item5。

付款 / 指标 等 widget 视图用 ``QTableView + QStandardItemModel``, 原本没有列筛选。本模块两套:

1. ``ColumnFilterProxy`` + ``attach_column_filter`` —— 早期轻量版(搜索 + 多选清单)。保留兼容。
2. ``ExcelColumnFilterProxy`` + ``attach_excel_column_filter`` —— **与科目视角完全一致**: 点列头弹
   ``ExcelHeaderMenu``(排序 升/降 + 勾选筛选 + 文本条件 + 数值范围 + 颜色筛选), 返回
   ``HeaderFilterSpec`` 应用到行(支持数值排序)。owner item5: 指标三标签列筛选要与科目视角一模一样。

纯 Qt、与具体视图无关, 可离屏冒烟测试。
"""

from __future__ import annotations

from collections.abc import Iterable

from PyQt6.QtCore import QModelIndex, QPoint, QSortFilterProxyModel, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableView,
    QVBoxLayout,
)

from costflow.services.i18n import t as _ui_t

_FUNNEL = " ▾"
PINNED_TOTAL_ROW_ROLE = int(Qt.ItemDataRole.UserRole) + 97


def _is_pinned_total_row(source_model, row: int) -> bool:
    if source_model is None or row < 0 or row >= source_model.rowCount():
        return False
    first = source_model.index(row, 0)
    return bool(source_model.data(first, PINNED_TOTAL_ROW_ROLE))


class ColumnFilterProxy(QSortFilterProxyModel):
    """按列保存「允许值集合」过滤: ``{col: set(允许的显示串)}``; 某列无条目 = 该列不限。

    空白单元统一以 ``""`` 参与匹配(清单里显示为「(空)」)。多列条件 AND。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._allowed: dict[int, set[str]] = {}

    def set_column_filter(self, col: int, allowed: Iterable[str] | None) -> None:
        """设某列允许值集合; ``None`` = 清除该列筛选(放开)。"""
        if allowed is None:
            self._allowed.pop(col, None)
        else:
            self._allowed[col] = {str(a) for a in allowed}
        self.invalidateFilter()

    def clear_filters(self) -> None:
        self._allowed.clear()
        self.invalidateFilter()

    def filtered_columns(self) -> set[int]:
        return set(self._allowed)

    def is_filtered(self, col: int) -> bool:
        return col in self._allowed

    def filterAcceptsRow(self, row, parent):  # Qt override (camelCase required)
        m = self.sourceModel()
        if m is None:
            return True
        for col, allowed in self._allowed.items():
            val = str(m.data(m.index(row, col, parent)) or "")
            if val not in allowed:
                return False
        return True


class _ColumnFilterPopup(QFrame):
    """单列筛选浮层: 搜索框 + 多选清单(全选/清空) + 确定/取消。确定回调收到 选中值集合 或 None(放开)。"""

    def __init__(self, values: list[str], checked: set[str] | None, on_apply, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.Box)
        self.setStyleSheet(
            "_ColumnFilterPopup{background:#FFFFFF;border:1px solid #BDBDBD;border-radius:2px;}"
        )
        self._on_apply = on_apply
        self._all_values = list(values)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)
        self._search = QLineEdit(self)
        self._search.setPlaceholderText(_ui_t("column_filter.search.placeholder"))
        self._search.textChanged.connect(self._refilter)
        lay.addWidget(self._search)
        self._list = QListWidget(self)
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._list.setMinimumWidth(220)
        self._list.setMaximumHeight(300)
        # checked=None → 该列尚未筛选 = 全选(全部允许)。
        want = set(checked) if checked is not None else set(values)
        for v in values:
            it = QListWidgetItem(_ui_t("filter.empty_value") if v == "" else v)
            it.setData(Qt.ItemDataRole.UserRole, v)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(
                Qt.CheckState.Checked if v in want else Qt.CheckState.Unchecked
            )
            self._list.addItem(it)
        self._list.itemPressed.connect(self._toggle)
        lay.addWidget(self._list)
        btns = QHBoxLayout()
        for text_key, slot in (
            ("dlg.restore.select_all", lambda: self._set_all(True)),
            ("common.clear", lambda: self._set_all(False)),
        ):
            b = QPushButton(_ui_t(text_key), self)
            b.clicked.connect(slot)
            btns.addWidget(b)
        btns.addStretch(1)
        ok = QPushButton(_ui_t("common.ok"), self)
        ok.clicked.connect(self._apply)
        cancel = QPushButton(_ui_t("common.cancel"), self)
        cancel.clicked.connect(self.close)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        lay.addLayout(btns)
        self._search.setFocus()

    def _toggle(self, item: QListWidgetItem) -> None:
        item.setCheckState(
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )

    def _refilter(self, text: str) -> None:
        t = str(text or "").strip().casefold()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(t) and t not in it.text().casefold())

    def _set_all(self, checked: bool) -> None:
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._list.count()):
            it = self._list.item(i)
            if not it.isHidden():
                it.setCheckState(st)

    def selected_values(self) -> set[str]:
        out: set[str] = set()
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.add(str(it.data(Qt.ItemDataRole.UserRole)))
        return out

    def _apply(self) -> None:
        chosen = self.selected_values()
        # 全部勾选 = 放开该列(传 None, 表头不显示 ▾)。
        allowed = None if len(chosen) == len(self._all_values) else chosen
        self._on_apply(allowed)
        self.close()


def _distinct_values(source_model, col: int) -> list[str]:
    """某列去重后的显示值(保持出现顺序, 空白归为 "")。"""
    seen: set[str] = set()
    out: list[str] = []
    for r in range(source_model.rowCount()):
        v = str(source_model.data(source_model.index(r, col)) or "")
        if v not in seen:
            seen.add(v)
            out.append(v)
    out.sort(key=lambda s: (s == "", s))  # 空值排最后
    return out


def attach_column_filter(view: QTableView, source_model) -> ColumnFilterProxy:
    """给 ``view`` 套 ``ColumnFilterProxy`` 并把列头做成可点击筛选(每列独立, 像 Excel)。

    返回 proxy(调用方可持有)。点列头弹「搜索 + 多选」浮层; 被筛选的列表头追加 ▾。
    """
    proxy = ColumnFilterProxy(view)
    proxy.setSourceModel(source_model)
    view.setModel(proxy)
    header = view.horizontalHeader()
    def _current_base_label(col: int) -> str:
        label = str(source_model.headerData(col, Qt.Orientation.Horizontal) or "")
        return label[: -len(_FUNNEL)] if label.endswith(_FUNNEL) else label

    def _refresh_header(col: int) -> None:
        base = _current_base_label(col)
        rendered = base + _FUNNEL if proxy.is_filtered(col) else base
        if source_model.headerData(col, Qt.Orientation.Horizontal) != rendered:
            source_model.setHeaderData(col, Qt.Orientation.Horizontal, rendered)

    def _on_header_changed(orientation, first: int, last: int) -> None:
        if orientation != Qt.Orientation.Horizontal:
            return
        for col in range(first, last + 1):
            if proxy.is_filtered(col):
                _refresh_header(col)

    source_model.headerDataChanged.connect(_on_header_changed)

    def _open(col: int) -> None:
        values = _distinct_values(source_model, col)
        current = proxy._allowed.get(col)  # 已选集合 或 None(未筛=全选)

        def _apply(allowed):
            proxy.set_column_filter(col, allowed)
            _refresh_header(col)

        popup = _ColumnFilterPopup(values, current, _apply, view)
        # 定位到该列头下方。
        x = header.sectionViewportPosition(col)
        pos = header.mapToGlobal(header.rect().topLeft())
        popup.move(pos.x() + x, pos.y() + header.height())
        popup.show()

    header.setSectionsClickable(True)
    header.sectionClicked.connect(_open)
    return proxy


# ---------------------------------------------------------------------------
# item5(第二验收批): 与科目视角**完全一致**的列筛选 —— 复用 ExcelHeaderMenu。
# ---------------------------------------------------------------------------


def _to_number(s):
    """把显示串解析成数字(去千分位/$); 不是数字返回 None。供数值排序与范围筛选。"""
    try:
        return float(str(s).replace(",", "").replace("$", "").strip())
    except (ValueError, TypeError):
        return None


def _bg_hex(source_model, row: int, col: int) -> str:
    """取某单元格背景色 hex(没设过返回 ""); 供 ExcelHeaderMenu 颜色筛选(与科目视角同口径)。"""
    idx = source_model.index(row, col)
    brush = source_model.data(idx, Qt.ItemDataRole.BackgroundRole)
    try:
        return brush.color().name() if brush is not None else ""
    except Exception:  # noqa: BLE001 — 非颜色 brush/None 一律当无填充
        return ""


class ExcelColumnFilterProxy(QSortFilterProxyModel):
    """按列保存 ``HeaderFilterSpec`` 过滤 + 数值感知排序(与科目视角 ExcelHeaderMenu 同一套规则)。

    ``{col: HeaderFilterSpec}``; 多列条件 AND; 颜色取单元格背景。排序用 ``lessThan`` 先按数字、
    退回大小写不敏感字符串。"""

    visibleBusinessRowsChanged = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._specs: dict[int, object] = {}

    def set_spec(self, col: int, spec) -> None:
        """设/清某列筛选+排序规则。``None`` / cleared / 空 spec = 清除该列。"""
        if spec is None or getattr(spec, "cleared", False) or spec.is_empty():
            self._specs.pop(col, None)
        else:
            self._specs[col] = spec
        self.invalidateFilter()
        self.visibleBusinessRowsChanged.emit(tuple(self.visible_source_rows()))

    def spec_for(self, col: int):
        return self._specs.get(col)

    def is_filtered(self, col: int) -> bool:
        return col in self._specs

    def filtered_columns(self) -> set:
        return set(self._specs)

    def has_row_filter(self) -> bool:
        """Whether any current spec changes row membership (sorting excluded)."""

        return any(
            getattr(spec, "selected_values", None) is not None
            or getattr(spec, "selected_colors", None) is not None
            or bool(getattr(spec, "text_query", ""))
            or bool(getattr(spec, "text_query2", ""))
            or getattr(spec, "num_min", None) is not None
            or getattr(spec, "num_max", None) is not None
            for spec in self._specs.values()
        )

    def visible_source_rows(self) -> list[int]:
        """Return accepted non-total source rows in source order."""

        model = self.sourceModel()
        if model is None:
            return []
        parent = QModelIndex()
        return [
            row
            for row in range(model.rowCount())
            if not _is_pinned_total_row(model, row)
            and self.filterAcceptsRow(row, parent)
        ]

    def filterAcceptsRow(self, row, parent):  # Qt override (camelCase required)
        m = self.sourceModel()
        if m is None:
            return True
        if _is_pinned_total_row(m, row):
            return True
        for col, spec in self._specs.items():
            idx = m.index(row, col, parent)
            val = str(m.data(idx) or "")
            if not spec.matches(val, _bg_hex(m, row, col)):
                return False
        return True

    def lessThan(self, left, right):  # Qt override — 数值感知排序
        m = self.sourceModel()
        left_total = _is_pinned_total_row(m, left.row())
        right_total = _is_pinned_total_row(m, right.row())
        if left_total != right_total:
            if self.sortOrder() == Qt.SortOrder.DescendingOrder:
                return left_total and not right_total
            return not left_total and right_total
        a = str(m.data(left) or "")
        b = str(m.data(right) or "")
        na, nb = _to_number(a), _to_number(b)
        if na is not None and nb is not None:
            return na < nb
        return a.casefold() < b.casefold()


def attach_excel_column_filter(view: QTableView, source_model) -> ExcelColumnFilterProxy:
    """给 ``view`` 套 ``ExcelColumnFilterProxy``, 点列头弹**与科目视角完全一致**的 ``ExcelHeaderMenu``
    (排序+勾选+文本条件+数值范围+颜色), 应用其 ``HeaderFilterSpec``。被筛选列表头追加 ▾。

    候选值/颜色按「已通过其它列筛选」的行级联收集(Excel/WPS 递进式), 避免勾到当前视图里不存在的值。"""
    from costflow.views.excel_header_menu import SORT_ASC, SORT_DESC, ExcelHeaderMenu

    proxy = ExcelColumnFilterProxy(view)
    proxy.setSourceModel(source_model)
    view.setModel(proxy)
    header = view.horizontalHeader()
    def _current_base_label(col: int) -> str:
        label = str(source_model.headerData(col, Qt.Orientation.Horizontal) or "")
        return label[: -len(_FUNNEL)] if label.endswith(_FUNNEL) else label

    def _refresh_header(col: int) -> None:
        base = _current_base_label(col)
        rendered = base + _FUNNEL if proxy.is_filtered(col) else base
        if source_model.headerData(col, Qt.Orientation.Horizontal) != rendered:
            source_model.setHeaderData(col, Qt.Orientation.Horizontal, rendered)

    def _on_header_changed(orientation, first: int, last: int) -> None:
        if orientation != Qt.Orientation.Horizontal:
            return
        for col in range(first, last + 1):
            if proxy.is_filtered(col):
                _refresh_header(col)

    source_model.headerDataChanged.connect(_on_header_changed)

    def _rows_passing_others(exclude_col: int) -> list[int]:
        out: list[int] = []
        for r in range(source_model.rowCount()):
            if _is_pinned_total_row(source_model, r):
                continue
            ok = True
            for col, spec in proxy._specs.items():
                if col == exclude_col:
                    continue
                v = str(source_model.data(source_model.index(r, col)) or "")
                if not spec.matches(v, _bg_hex(source_model, r, col)):
                    ok = False
                    break
            if ok:
                out.append(r)
        return out

    def _open(col: int) -> None:
        rows = _rows_passing_others(col)
        values: list[str] = []
        seen: set[str] = set()
        colors: list[str] = []
        seen_c: set[str] = set()
        for r in rows:
            v = str(source_model.data(source_model.index(r, col)) or "")
            if v not in seen:
                seen.add(v)
                values.append(v)
            c = _bg_hex(source_model, r, col)
            if c not in seen_c:
                seen_c.add(c)
                colors.append(c)
        prev = proxy.spec_for(col)
        current_sort = getattr(prev, "sort", "") if prev is not None else ""
        dlg = ExcelHeaderMenu(
            str(col),
            _current_base_label(col),
            values,
            current_sort=current_sort,
            current_spec=prev,
            candidate_colors=colors,
            parent=view,
        )
        x = header.sectionViewportPosition(col)
        gpos = header.mapToGlobal(header.rect().topLeft())
        dlg.position_at(gpos + QPoint(x, header.height()))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        spec = dlg.result_spec()
        proxy.set_spec(col, spec)
        if not getattr(spec, "cleared", False) and spec.sort == SORT_ASC:
            proxy.sort(col, Qt.SortOrder.AscendingOrder)
        elif not getattr(spec, "cleared", False) and spec.sort == SORT_DESC:
            proxy.sort(col, Qt.SortOrder.DescendingOrder)
        else:
            proxy.sort(-1)  # 取消排序 → 回源顺序
        _refresh_header(col)

    header.setSectionsClickable(True)
    header.sectionClicked.connect(_open)
    return proxy

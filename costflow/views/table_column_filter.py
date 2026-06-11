"""QTableView 通用「每列筛选」—— 大改造III 反馈3。

付款 / 指标 等 widget 视图用 ``QTableView + QStandardItemModel``, 原本没有列筛选。这里提供
可复用的 ``ColumnFilterProxy`` + ``attach_column_filter``: 点列头弹「搜索 + 多选清单(全选/清空)」
浮层(像 Excel 单元格筛选), 确定后经 proxy 过滤行。被筛选的列在表头追加 ▾ 标记。

纯 Qt、与具体视图无关, 可离屏冒烟测试。
"""

from __future__ import annotations

from collections.abc import Iterable

from PyQt6.QtCore import QSortFilterProxyModel, Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableView,
    QVBoxLayout,
)

_FUNNEL = " ▾"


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
        self._search.setPlaceholderText("搜索…")
        self._search.textChanged.connect(self._refilter)
        lay.addWidget(self._search)
        self._list = QListWidget(self)
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._list.setMinimumWidth(220)
        self._list.setMaximumHeight(300)
        # checked=None → 该列尚未筛选 = 全选(全部允许)。
        want = set(checked) if checked is not None else set(values)
        for v in values:
            it = QListWidgetItem("(空)" if v == "" else v)
            it.setData(Qt.ItemDataRole.UserRole, v)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(
                Qt.CheckState.Checked if v in want else Qt.CheckState.Unchecked
            )
            self._list.addItem(it)
        self._list.itemPressed.connect(self._toggle)
        lay.addWidget(self._list)
        btns = QHBoxLayout()
        for text, slot in (
            ("全选", lambda: self._set_all(True)),
            ("清空", lambda: self._set_all(False)),
        ):
            b = QPushButton(text, self)
            b.clicked.connect(slot)
            btns.addWidget(b)
        btns.addStretch(1)
        ok = QPushButton("确定", self)
        ok.clicked.connect(self._apply)
        cancel = QPushButton("取消", self)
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
    # 记录各列原始表头文字(加/去 ▾ 标记时复原)。
    base_labels = {
        c: str(source_model.headerData(c, Qt.Orientation.Horizontal) or "")
        for c in range(source_model.columnCount())
    }

    def _refresh_header(col: int) -> None:
        base = base_labels.get(col, "")
        source_model.setHeaderData(
            col,
            Qt.Orientation.Horizontal,
            base + _FUNNEL if proxy.is_filtered(col) else base,
        )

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

"""科目视角重做 Step 3(owner 2026-06-13): 右键「查看该码预算明细」只读弹窗。

Step 2 把科目视角收成严格「一行一码一预算」——小计行只显该码聚合后的一条预算; 逐条清单
明细(科目行 + 其缩进拆解行)不再进表身, 改由本弹窗查看。范式仿 ``contract_view_dialog`` /
预算单表: 顶部检索框(过滤行) + 可排序表格 + 底部「拖选求和」状态栏(选中金额格→显合计)。

明细数据 = ``GridRow.raw_cells["__budget_detail"]`` (该码全部预算行, 由 presenter
``_build_cost_code_view`` 存)。本模块的 :func:`budget_detail_rows` 是纯函数(无 Qt), 单测用。
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t

# 列: (字段, 表头, 是否数值列[右对齐+按数值排序])
_COLUMNS = [
    ("item", "dlg.budget_detail.col.item", False),
    ("description", "dlg.budget_detail.col.description", False),
    ("quantity", "dlg.budget_detail.col.quantity", True),
    ("unit", "dlg.budget_detail.col.unit", False),
    ("unit_price", "dlg.budget_detail.col.unit_price", True),
    ("budget", "dlg.budget_detail.col.budget", True),
    ("remark", "dlg.budget_detail.col.remark", False),
]


def _to_float(v):
    """与 presenter 同口径: 去 $ / , / 会计负括号; 解析失败返回 None。"""
    s = str(v if v is not None else "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace("$", "").replace(",", "").replace("¥", "").strip()
    if not s:
        return None
    try:
        f = float(s)
    except (TypeError, ValueError):
        return None
    return -f if neg else f


def _fmt_amount(v) -> str:
    f = _to_float(v)
    return "" if not f else f"{f:,.2f}"  # None / 0 → 空(与 presenter._fmt_amount 同口径)


def budget_detail_rows(wb_rows: Sequence) -> list[dict]:
    """规范化该码预算明细行供弹窗显示(纯函数, 可单测)。

    保留原始顺序; 给缩进拆解行(``is_breakdown``)的清单项前缀 ``↳ ``, 让 owner 看清
    「科目行 + 其拆解」的从属结构。金额/工程量/单价的显示文本就地格式化。"""
    out: list[dict] = []
    for r in wb_rows or []:
        item = str(r.get("item") or "")
        if r.get("is_breakdown") and item:
            item = "↳ " + item
        out.append(
            {
                "item": item,
                "description": str(r.get("description") or ""),
                "quantity": str(r.get("quantity") or "").strip(),
                "unit": str(r.get("unit") or ""),
                "unit_price": _fmt_amount(r.get("unit_price")),
                "budget": _fmt_amount(r.get("budget")),
                "remark": str(r.get("remark") or ""),
            }
        )
    return out


class BudgetDetailDialog(QDialog):
    """只读展示某 Cost Code 的全部预算清单明细(检索 + 排序 + 拖选求和)。"""

    def __init__(self, code: str, desc: str, wb_rows: Sequence, *, parent: QWidget | None = None):
        super().__init__(parent)
        title = t("dlg.budget_detail.title").format(code=code)
        if desc:
            title += f"  {desc}"
        self.setWindowTitle(title)
        self.resize(820, 460)
        layout = QVBoxLayout(self)

        self._rows = budget_detail_rows(wb_rows)

        self._search = QLineEdit()
        self._search.setPlaceholderText(t("dlg.budget_detail.search"))
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_filter)
        layout.addWidget(self._search)

        self._table = QTableWidget(len(self._rows), len(_COLUMNS))
        self._table.setHorizontalHeaderLabels([t(c[1]) for c in _COLUMNS])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setSortingEnabled(True)
        self._table.verticalHeader().setVisible(False)
        self._fill_table()
        self._table.itemSelectionChanged.connect(self._update_sum)
        layout.addWidget(self._table)

        self._status = QLabel("")
        self._status.setStyleSheet("padding:4px; color:#334;")
        layout.addWidget(self._status)
        self._update_sum()

    def _fill_table(self) -> None:
        self._table.setSortingEnabled(False)
        for r, row in enumerate(self._rows):
            for c, (field, _label, numeric) in enumerate(_COLUMNS):
                text = row.get(field, "")
                item = QTableWidgetItem(text)
                if numeric:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                    fv = _to_float(text)
                    if fv is not None:  # 按数值排序(否则字符串序 "1000" < "9")
                        item.setData(Qt.ItemDataRole.EditRole, fv)
                self._table.setItem(r, c, item)
        self._table.setSortingEnabled(True)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

    def _apply_filter(self, text: str) -> None:
        needle = str(text or "").strip().lower()
        for r in range(self._table.rowCount()):
            hit = not needle or any(
                needle in (self._table.item(r, c).text().lower() if self._table.item(r, c) else "")
                for c in range(self._table.columnCount())
            )
            self._table.setRowHidden(r, not hit)
        self._update_sum()

    def _budget_col(self) -> int:
        return next(i for i, c in enumerate(_COLUMNS) if c[0] == "budget")

    def _update_sum(self) -> None:
        """拖选求和: 选中的「预算金额」格合计; 没选则显可见行的预算合计。"""
        bcol = self._budget_col()
        selected = self._table.selectedItems()
        sel_budget = [it for it in selected if it.column() == bcol]
        if sel_budget:
            total = sum((_to_float(it.text()) or 0.0) for it in sel_budget)
            self._status.setText(
                t("dlg.budget_detail.selected_total").format(
                    n=len(sel_budget),
                    total=f"{total:,.2f}",
                )
            )
            return
        total = 0.0
        n = 0
        for r in range(self._table.rowCount()):
            if self._table.isRowHidden(r):
                continue
            it = self._table.item(r, bcol)
            fv = _to_float(it.text()) if it else None
            if fv is not None:
                total += fv
                n += 1
        self._status.setText(
            t("dlg.budget_detail.total").format(
                n=n,
                total=f"{total:,.2f}",
            )
        )

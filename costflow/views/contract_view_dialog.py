"""第二验收批·本批5: 科目视角右键「查看该笔合同」只读弹窗。

显示一份(或多份同名)合同台账的头信息 + 拆分明细(项目 / Cost Code / 拆分金额),
让 owner 在科目视角直接核对「合同范围 / 合同金额」对应的真实台账内容, 不必切到合同台账视角。
"""

from __future__ import annotations

from typing import List, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import label as _lbl  # 条28: 渲染期翻译硬编码中文


def _fmt_amount(value) -> str:
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value or "")


class ContractViewDialog(QDialog):
    """只读展示若干合同台账(含明细)。``contracts`` = [(head_dict, [line_dict, ...]), ...]。"""

    def __init__(self, contracts: Sequence, *, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(_lbl("查看合同台账"))
        self.resize(720, 460)
        layout = QVBoxLayout(self)
        if not contracts:
            layout.addWidget(QLabel(_lbl("未在合同台账找到对应合同。")))
            return
        for head, lines in contracts:
            layout.addWidget(self._head_label(head))
            layout.addWidget(self._lines_table(lines))

    def _head_label(self, head) -> QLabel:
        def g(key):
            try:
                return str(head[key] or "")
            except (KeyError, IndexError, TypeError):
                return ""

        amt = g("contract_amount")
        text = (
            f"<b>{_lbl('合同范围')}：</b>{g('contract_name')}　"
            f"<b>{_lbl('供应商')}：</b>{g('vendor_name')}<br>"
            f"<b>{_lbl('项目')}：</b>{g('project_id')}　"
            f"<b>{_lbl('承包方式')}：</b>{g('contracting_method')}<br>"
            f"<b>{_lbl('合同金额')}：</b>{_fmt_amount(amt) if amt else ''}　"
            f"<b>{_lbl('报价/签订日期')}：</b>{g('signed_date')}<br>"
            f"<b>{_lbl('备注')}：</b>{g('remark')}"
        )
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setStyleSheet("padding:6px; background:#F5F7FA; border:1px solid #D7DCE3;")
        return label

    def _lines_table(self, lines: Sequence) -> QTableWidget:
        headers = ["拆分项目", "合同拆分 Cost Code", "拆分金额"]
        table = QTableWidget(len(lines), len(headers))
        table.setHorizontalHeaderLabels([_lbl(h) for h in headers])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        for r, ln in enumerate(lines):

            def g(key):
                try:
                    return str(ln[key] or "")
                except (KeyError, IndexError, TypeError):
                    return ""

            amt = g("split_amount")
            cells = [g("project_id"), g("scope_cost_code"), _fmt_amount(amt) if amt else ""]
            for c, val in enumerate(cells):
                item = QTableWidgetItem(val)
                if c == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(r, c, item)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        return table


def lookup_contracts_by_name(db, names: Sequence[str], org_id: str = "local") -> List:
    """按合同范围(名)在台账查合同 + 明细。``names`` 来自被点单元格(科目视角合同列, 可能 ' | ' 多个)。"""
    from costflow.db import ContractLedgerDAO

    wanted = {str(n or "").strip() for n in names if str(n or "").strip()}
    if not wanted or db is None:
        return []
    out = []
    for head, lines in ContractLedgerDAO(db).list_with_lines(org_id):
        if str(head["contract_name"] or "").strip() in wanted:
            out.append((head, lines))
    return out

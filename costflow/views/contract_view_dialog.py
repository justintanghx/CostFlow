"""第二验收批·本批5: 科目视角右键「查看该笔合同」只读弹窗。

显示一份(或多份同名)合同台账的头信息 + 拆分明细(项目 / Cost Code / 拆分金额),
让 owner 在科目视角直接核对「合同范围 / 合同金额」对应的真实台账内容, 不必切到合同台账视角。
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QGuiApplication
from PyQt6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow import ui_colors
from costflow.services.i18n import t as _ui_t


def _fmt_amount(value) -> str:
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value or "")


class ContractViewDialog(QDialog):
    """只读展示若干合同台账(含明细)。``contracts`` = [(head_dict, [line_dict, ...]), ...]。"""

    def __init__(
        self,
        contracts: Sequence,
        *,
        combined_by_code: dict[str, str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        inherited_index = getattr(parent, "_costflow_cost_codes", None)
        inherited = {
            str(getattr(entry, "code", "") or "").strip(): str(
                getattr(entry, "combined", "") or ""
            ).strip()
            for entry in (getattr(inherited_index, "ordered", None) or [])
            if str(getattr(entry, "code", "") or "").strip()
        }
        self._combined_by_code = dict(inherited)
        self._combined_by_code.update(combined_by_code or {})
        self.setWindowTitle(_ui_t("ui.chrome.view_contract_ledger"))
        layout = QVBoxLayout(self)
        if not contracts:
            # 空: 小固定窗, 不建滚动区。
            self.resize(420, 140)
            layout.addWidget(QLabel(_ui_t("ui.chrome.no_matching_contract_found_in_the_ledger")))
            return
        # owner 报障: 合同多份时整窗撑满屏、内容够不到。把各合同块放进 QScrollArea(内层可滚),
        # 弹窗本身夹到屏幕可用区 ~0.8, 避免超出屏幕。
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        inner = QVBoxLayout(content)
        for head, lines in contracts:
            inner.addWidget(self._head_label(head))
            inner.addWidget(self._lines_table(lines))
        inner.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        self._resize_clamped(760, 560)

    def _resize_clamped(self, base_w: int, base_h: int) -> None:
        """开成 base 尺寸, 但不超过当前屏幕可用区的 ~0.8(防多合同撑满屏)。取不到屏幕→退回 base。"""
        w, h = base_w, base_h
        try:
            scr = QGuiApplication.primaryScreen()
            avail = scr.availableGeometry() if scr is not None else None
            if avail is not None:
                w = min(base_w, int(avail.width() * 0.8))
                h = min(base_h, int(avail.height() * 0.8))
        except Exception:
            w, h = base_w, base_h
        self.resize(w, h)

    def _head_label(self, head) -> QLabel:
        def g(key):
            try:
                return str(head[key] or "")
            except (KeyError, IndexError, TypeError):
                return ""

        amt = g("contract_amount")
        text = (
            f"<b>{_ui_t("ui.chrome.contract_scope")}：</b>{g('contract_name')}　"
            f"<b>{_ui_t("ui.chrome.vendor")}：</b>{g('vendor_name')}<br>"
            f"<b>{_ui_t("ui.chrome.project")}：</b>{g('project_id')}　"
            f"<b>{_ui_t("ui.chrome.contracting_method")}：</b>{g('contracting_method')}<br>"
            f"<b>{_ui_t("ui.chrome.contract_amount")}：</b>{_fmt_amount(amt) if amt else ''}　"
            f"<b>{_ui_t("ui.chrome.quote_sign_date")}：</b>{g('signed_date')}<br>"
            f"<b>{_ui_t("ui.chrome.remark")}：</b>{g('remark')}"
        )
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setStyleSheet("padding:6px; background:#F5F7FA; border:1px solid #D7DCE3;")
        return label

    def _lines_table(self, lines: Sequence) -> QTableWidget:
        headers = [
            _ui_t("dlg.contract_view.col.project"),
            _ui_t("dlg.contract_view.col.cost_code"),
            _ui_t("dlg.contract_view.col.amount"),
        ]
        table = QTableWidget(len(lines), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        for r, ln in enumerate(lines):

            def g(key, line=ln):
                try:
                    return str(line[key] or "")
                except (KeyError, IndexError, TypeError):
                    return ""

            amt = g("split_amount")
            raw_code = g("scope_cost_code").strip()
            candidate = str(
                self._combined_by_code.get(raw_code)
                or g("scope_cost_code_display")
                or ""
            ).strip()
            english = (
                candidate[len(raw_code) :].strip()
                if raw_code
                and (candidate == raw_code or candidate.startswith(f"{raw_code} "))
                else candidate
            )
            code_matched = bool(
                raw_code
                and english
                and any(ch.isascii() and ch.isalpha() for ch in english)
            )
            code_display = f"{raw_code} {english}" if code_matched else raw_code
            cells = [g("project_id"), code_display, _fmt_amount(amt) if amt else ""]
            for c, val in enumerate(cells):
                item = QTableWidgetItem(val)
                if c == 1 and raw_code and not code_matched:
                    item.setBackground(QColor(ui_colors.RECOGNITION_UNMATCHED))
                if c == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(r, c, item)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        # 每张明细表高度封顶(超出在表内滚), 防单合同明细很多时把整窗顶高 → 外层滚动区+本表内滚双保险。
        header_h = table.horizontalHeader().height() or 24
        row_h = table.verticalHeader().defaultSectionSize() or 24
        wanted = header_h + row_h * max(1, len(lines)) + 4
        table.setMaximumHeight(min(wanted, 280))
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        return table


def lookup_contracts_by_name(db, names: Sequence[str], org_id: str = "local") -> list:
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

"""核对结果弹窗(大改造III F·核对结果重做, owner 2026-06-15/16 详规) —— 专业表格版。

渲染 ``review_result.ReviewResult``:
  一、文件分析结果(每个附件一块): 基本信息表 + (5)成本科目拆分表(码+英文名+金额) +
       (6)AI管理建议(**按需点生成**, 省 token) + (7)识别小票表(序号/金额 + 一致性校验)
  二、与流程信息比对: 比对项 / 文件识别值 / 流程现有值 / 是否一致
  三、AI识别 vs 流程现有 9 列对照表(方案A·带文件名列 + 采纳勾选)
  四、应用勾选写回(勾选项交控制器写回 —— 紫色/可撤销)

全表格、专业措辞、无口水话。``checked_rows()`` 给控制器拿勾选的对照行写回。
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


def _money(x) -> str:
    try:
        return f"${float(x):,.2f}"
    except (TypeError, ValueError):
        return "—"


def _split_label(label: str):
    """ "26-05-0020 Rough Electrical Materials" → ("26-05-0020", "Rough Electrical Materials")。"""
    s = str(label or "").strip()
    if not s:
        return ("", "")
    parts = s.split(" ", 1)
    return (parts[0], parts[1] if len(parts) > 1 else "")


def _section_title(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet("font-size:14px; font-weight:600; color:#1f2937; margin-top:6px;")
    return lab


def _readonly_item(text: str, *, align_right: bool = False) -> QTableWidgetItem:
    it = QTableWidgetItem("" if text is None else str(text))
    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    if align_right:
        it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return it


def _fit_table(table: QTableWidget, *, stretch_last: bool = False) -> None:
    """表头铺满 + 关纵向滚动(高度随内容), 让多张表在一个滚动区里自然堆叠。"""
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
    hh = table.horizontalHeader()
    hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    if stretch_last:
        hh.setStretchLastSection(True)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    rows = table.rowCount()
    h = table.horizontalHeader().height() + 2
    for r in range(rows):
        h += table.rowHeight(r) or 26
    table.setFixedHeight(h + 2)


class DocAnalysisDialog(QDialog):
    """核对结果(新版): 一文件分析 / 二比对 / 三对照表 / 四应用。

    ``result``: ReviewResult。``labels``: {record_id: 显示名}(标题用)。
    ``advice_provider``: 可选 ``(FileAnalysis)->str`` —— (6)建议**按需生成**(点按钮才调网关, 省 token)。
    """

    def __init__(self, parent=None, *, result=None, labels=None, advice_provider=None):
        super().__init__(parent)
        self._result = result
        self._labels = dict(labels or {})
        self._advice_provider: Callable | None = advice_provider
        self._checks: list[tuple] = []  # (CompareRow, QCheckBox)
        self._applied = False
        rid = getattr(result, "record_id", -1)
        name = self._labels.get(rid) or self._labels.get(str(rid)) or f"流程 {rid}"
        self.setWindowTitle(f"核对结果 — {name}")
        self.setMinimumSize(820, 640)
        self._build()

    # ---- 构建 ----
    def _build(self):
        outer = QVBoxLayout(self)
        intro = QLabel(
            "金额由软件代码核对；成本科目码与释义取自科目释义字典。勾选「采纳」并点"
            "「应用勾选写回」即把该项写入本流程（紫色标记、可撤销）。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#6b7280; font-size:12px;")
        outer.addWidget(intro)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setSpacing(10)

        self._body_lay.addWidget(_section_title("一、文件分析结果"))
        for fa in getattr(self._result, "files", []) or []:
            self._add_file_block(fa)

        cons = getattr(self._result, "consistency", []) or []
        if cons:
            self._body_lay.addWidget(_section_title("二、与流程信息比对"))
            self._add_consistency_table(cons)

        table = getattr(self._result, "table", []) or []
        self._body_lay.addWidget(_section_title("三、AI 识别 vs 流程现有 — 明细对照"))
        self._add_compare_table(table)

        self._body_lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        bb = QDialogButtonBox(self)
        self._btn_apply = QPushButton("应用勾选写回", self)
        self._btn_apply.setDefault(True)
        self._btn_apply.clicked.connect(self._on_apply)
        bb.addButton(self._btn_apply, QDialogButtonBox.ButtonRole.AcceptRole)
        btn_close = QPushButton("关闭", self)
        btn_close.clicked.connect(self.reject)
        bb.addButton(btn_close, QDialogButtonBox.ButtonRole.RejectRole)
        outer.addWidget(bb)

    def _add_file_block(self, fa):
        name = QLabel(f"文件：{getattr(fa, 'file_name', '')}")
        name.setStyleSheet("font-size:12px; color:#374151; font-weight:600; margin-top:4px;")
        self._body_lay.addWidget(name)

        # 基本信息(2 列键值表)
        info = QTableWidget(4, 2)
        info.setHorizontalHeaderLabels(["项目", "值"])
        rows = [
            ("项目名称", getattr(fa, "project", "") or "—"),
            ("收款单位", getattr(fa, "payee", "") or "—"),
            ("文件类型", getattr(fa, "doc_type", "") or "—"),
            ("文件金额", _money(getattr(fa, "total", None))),
        ]
        for r, (k, v) in enumerate(rows):
            info.setItem(r, 0, _readonly_item(k))
            info.setItem(r, 1, _readonly_item(v))
        _fit_table(info)
        self._body_lay.addWidget(info)

        # (5) 成本科目拆分
        splits = list(getattr(fa, "cost_splits", []) or [])
        cap = QLabel("成本科目及拆分金额（来自科目释义字典）")
        cap.setStyleSheet("font-size:12px; color:#6b7280;")
        self._body_lay.addWidget(cap)
        st = QTableWidget(len(splits) + 1, 3)
        st.setHorizontalHeaderLabels(["成本科目码", "名称", "拆分金额"])
        total = 0.0
        for r, (label, amt) in enumerate(splits):
            code, desc = _split_label(label)
            st.setItem(r, 0, _readonly_item(code))
            st.setItem(r, 1, _readonly_item(desc))
            st.setItem(r, 2, _readonly_item(_money(amt), align_right=True))
            try:
                total += float(amt)
            except (TypeError, ValueError):
                pass
        tot_row = len(splits)
        st.setItem(tot_row, 0, _readonly_item("合计"))
        st.setItem(tot_row, 1, _readonly_item(""))
        st.setItem(tot_row, 2, _readonly_item(_money(total), align_right=True))
        _fit_table(st)
        self._body_lay.addWidget(st)

        # (6) AI 管理建议 —— 按需生成
        self._add_advice_block(fa)

        # (7) 识别小票
        self._add_receipts_block(fa)

    def _add_advice_block(self, fa):
        row = QHBoxLayout()
        cap = QLabel("AI 管理建议")
        cap.setStyleSheet("font-size:12px; color:#6b7280;")
        row.addWidget(cap)
        row.addStretch(1)
        adv = QLabel(getattr(fa, "advice", "") or "（点右侧按钮生成，避免不必要的用量）")
        adv.setWordWrap(True)
        adv.setStyleSheet("font-size:12px; color:#374151; background:#f9fafb; padding:6px 8px;")
        if self._advice_provider is not None and not getattr(fa, "advice", ""):
            btn = QPushButton("生成 AI 管理建议", self)

            def _gen(_=False, fa=fa, adv=adv, btn=btn):
                btn.setEnabled(False)
                btn.setText("生成中…")
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    text = self._advice_provider(fa) or ""
                except Exception:  # noqa: BLE001 — 生成失败不崩
                    text = ""
                finally:
                    QApplication.restoreOverrideCursor()
                adv.setText(text or "（未生成，可能未登录或网络不可用）")
                btn.setText("重新生成" if text else "生成 AI 管理建议")
                btn.setEnabled(True)

            btn.clicked.connect(_gen)
            row.addWidget(btn)
        self._body_lay.addLayout(row)
        self._body_lay.addWidget(adv)

    def _add_receipts_block(self, fa):
        amts = list(getattr(fa, "receipt_amounts", []) or [])
        if not amts:
            return
        cap = QLabel("识别小票数量（校验识别可信度）")
        cap.setStyleSheet("font-size:12px; color:#6b7280;")
        self._body_lay.addWidget(cap)
        rt = QTableWidget(len(amts) + 1, 2)
        rt.setHorizontalHeaderLabels(["序号", "单张金额"])
        for r, a in enumerate(amts):
            rt.setItem(r, 0, _readonly_item(str(r + 1)))
            rt.setItem(r, 1, _readonly_item(_money(a), align_right=True))
        cnt = getattr(fa, "receipt_count", None) or len(amts)
        rt.setItem(len(amts), 0, _readonly_item(f"合计（{cnt} 张）"))
        rt.setItem(
            len(amts), 1, _readonly_item(_money(getattr(fa, "receipts_sum", 0.0)), align_right=True)
        )
        _fit_table(rt)
        self._body_lay.addWidget(rt)

        ok = getattr(fa, "receipts_consistent", None)
        if ok is True:
            txt, color = "各张小票合计与文件金额一致，识别结果可信。", "#047857"
        elif ok is False:
            txt, color = (
                f"各张小票合计 {_money(getattr(fa, 'receipts_sum', 0.0))} 与文件金额 "
                f"{_money(getattr(fa, 'total', None))} 不一致，建议人工复核。",
                "#b45309",
            )
        else:
            txt, color = "", ""
        if txt:
            status = QLabel(txt)
            status.setWordWrap(True)
            status.setStyleSheet(f"font-size:12px; color:{color};")
            self._body_lay.addWidget(status)

    def _add_consistency_table(self, cons):
        ct = QTableWidget(len(cons), 4)
        ct.setHorizontalHeaderLabels(["比对项", "文件识别值", "流程现有值", "是否一致"])
        for r, c in enumerate(cons):
            ct.setItem(r, 0, _readonly_item(getattr(c, "field_name", "")))
            ct.setItem(r, 1, _readonly_item(getattr(c, "file_value", "")))
            ct.setItem(r, 2, _readonly_item(getattr(c, "flow_value", "")))
            ok = getattr(c, "ok", False)
            it = _readonly_item("一致" if ok else "不一致")
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it.setForeground(Qt.GlobalColor.darkGreen if ok else Qt.GlobalColor.darkYellow)
            ct.setItem(r, 3, it)
        _fit_table(ct)
        self._body_lay.addWidget(ct)

    def _add_compare_table(self, rows):
        headers = [
            "文件名称",
            "费用项",
            "AI 成本科目",
            "AI 拆分额",
            "AI 文件总额",
            "流程科目",
            "流程金额",
            "流程文件总额",
            "采纳",
        ]
        ct = QTableWidget(len(rows), len(headers))
        ct.setHorizontalHeaderLabels(headers)
        for r, row in enumerate(rows):
            ct.setItem(r, 0, _readonly_item(getattr(row, "file_name", "")))
            ct.setItem(r, 1, _readonly_item(getattr(row, "expense_names", "")))
            ct.setItem(r, 2, _readonly_item(getattr(row, "ai_code", "")))
            ct.setItem(
                r, 3, _readonly_item(_money(getattr(row, "ai_amount", None)), align_right=True)
            )
            ct.setItem(
                r, 4, _readonly_item(_money(getattr(row, "ai_total", None)), align_right=True)
            )
            ct.setItem(r, 5, _readonly_item(getattr(row, "flow_code", "") or "—"))
            ct.setItem(
                r, 6, _readonly_item(_money(getattr(row, "flow_amount", None)), align_right=True)
            )
            ct.setItem(
                r, 7, _readonly_item(_money(getattr(row, "flow_total", None)), align_right=True)
            )
            cb = QCheckBox(self)
            cb.setChecked(bool(getattr(row, "adopt", False)))
            holder = QWidget(self)
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.addStretch(1)
            hl.addWidget(cb)
            hl.addStretch(1)
            ct.setCellWidget(r, 8, holder)
            self._checks.append((row, cb))
        _fit_table(ct)
        self._body_lay.addWidget(ct)

    # ---- 结果 ----
    def _on_apply(self):
        self._applied = True
        self.accept()

    def checked_rows(self):
        """勾选「采纳」的对照行 [CompareRow, …](供控制器写回)。"""
        return [row for (row, cb) in self._checks if cb.isChecked()]

    @property
    def applied(self) -> bool:
        return self._applied

"""本地核对审阅弹窗(大改造III F-M4, req1⑥): 左=系统识别值 / 中=AI分析值 / 右=勾选 → 勾选写回。

固定 6 段(①项目+收款单位 ②CostCode ③金额/拆分 ④指标 ⑤建议 ⑥勾选表)。多行 = 多 Tab。
``review_sections_html`` 纯函数可单测; 勾选项经 ``checked_items()`` 交控制器 ``_v2_apply_ai_suggestions``
写回(白名单 + 紫色 + 可撤销)。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

_VERDICT_ICON = {"ok": "✅", "warn": "⚠️", "mismatch": "❌", "missing": "▫"}
_VERDICT_ZH = {"ok": "一致", "warn": "存疑", "mismatch": "不符", "missing": "缺值"}


def _esc(x) -> str:
    return (
        str(x if x is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def review_sections_html(review) -> str:
    """RecordReview → 6 段复核 HTML(纯函数, 可单测)。"""
    s = getattr(review, "sections", None) or {}
    icon = _VERDICT_ICON.get(getattr(review, "status", ""), "")
    status_zh = _VERDICT_ZH.get(getattr(review, "status", ""), "")
    rows = [
        ("① 项目 + 收款单位识别对否", s.get("identity", "")),
        ("② 属什么 Cost Code", s.get("cost_code", "")),
        ("③ 文件金额 / 各拆分对否", s.get("amount", "")),
        ("④ 造价指标(单方)", s.get("metric", "")),
        ("⑤ 成本 / 合同 / 现场 / 项目管理建议", s.get("advice", "")),
    ]
    parts = [f"<p style='font-size:13px'><b>总体核对: {icon} {status_zh}</b></p>"]
    for title, body in rows:
        parts.append(
            f"<p style='margin:6px 0'><b style='color:#1a73e8'>{_esc(title)}</b><br>"
            f"<span style='color:#333'>{_esc(body).replace(chr(10), '<br>')}</span></p>"
        )
    return "".join(parts)


class DocReviewDialog(QDialog):
    """逐行复核包 → Tab(每行一页): 6 段说明 + 勾选写回表(左系统/中AI/右勾选)。"""

    def __init__(self, parent=None, *, reviews=None, labels=None):
        super().__init__(parent)
        self._reviews = list(reviews or [])
        self._labels = dict(labels or {})
        self._checks: list = []  # (record_id, ReconItem, QCheckBox)
        self._gen_splits: list = []  # (record_id, [(code, amount), …], QCheckBox) 一键生成拆分行
        self._applied = False
        self.setWindowTitle("本地核对结果（勾选确认写回）")
        self.setMinimumSize(740, 580)
        self._build()

    def _build(self):
        v = QVBoxLayout(self)
        intro = QLabel(
            "金额一律由软件代码核对；下表 左=系统识别值 / 中=AI分析值 / 右=勾选。勾选并点"
            "「应用勾选写回」即把该项写入本行（紫色标记、可撤销）。纯本地离线，数据不出本机。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        v.addWidget(intro)
        tabs = QTabWidget(self)
        for rv in self._reviews:
            tabs.addTab(self._review_tab(rv), self._tab_label(rv))
        v.addWidget(tabs, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_apply = QPushButton("应用勾选写回", self)
        btn_apply.setDefault(True)
        btn_apply.clicked.connect(self._on_apply)
        btn_close = QPushButton("关闭", self)
        btn_close.clicked.connect(self.reject)
        row.addWidget(btn_apply)
        row.addWidget(btn_close)
        v.addLayout(row)

    def _tab_label(self, rv) -> str:
        rid = getattr(rv, "record_id", -1)
        name = self._labels.get(rid) or self._labels.get(str(rid)) or f"行{rid}"
        return f"{_VERDICT_ICON.get(getattr(rv, 'status', ''), '')} {name}"

    def _review_tab(self, rv) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        browser = QTextBrowser(w)
        browser.setHtml(review_sections_html(rv))
        browser.setMaximumHeight(240)
        lay.addWidget(browser)
        self._add_gen_split_box(w, lay, rv)
        items = list(getattr(rv, "items", []) or [])
        table = QTableWidget(len(items), 5, w)
        table.setHorizontalHeaderLabels(["字段", "系统识别值", "AI 分析值", "判定", "采纳"])
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        rid = getattr(rv, "record_id", -1)
        for r, it in enumerate(items):
            table.setItem(
                r, 0, QTableWidgetItem(str(getattr(it, "label", "") or getattr(it, "field", "")))
            )
            table.setItem(r, 1, QTableWidgetItem(str(getattr(it, "system_value", ""))))
            table.setItem(r, 2, QTableWidgetItem(str(getattr(it, "ai_value", ""))))
            vdt = getattr(it, "verdict", "")
            table.setItem(
                r, 3, QTableWidgetItem(f"{_VERDICT_ICON.get(vdt, '')} {_VERDICT_ZH.get(vdt, '')}")
            )
            if getattr(it, "writable", False):
                cb = QCheckBox(w)
                cb.setChecked(bool(getattr(it, "checked", False)))
                holder = QWidget(w)
                hl = QHBoxLayout(holder)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.addStretch(1)
                hl.addWidget(cb)
                hl.addStretch(1)
                table.setCellWidget(r, 4, holder)
                self._checks.append((rid, it, cb))
            else:
                na = QTableWidgetItem("—")
                na.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(r, 4, na)
        lay.addWidget(table, 1)
        return w

    def _add_gen_split_box(self, parent, lay, rv) -> None:
        """零售小票多工种(trade_split ≥2 码)→ 顶部放"一键生成拆分科目行"勾选框 + 预览(默认勾)。"""
        ts = getattr(getattr(rv, "mapping", None), "trade_split", None)
        if ts is None or len(getattr(ts, "by_code", {}) or {}) < 2:
            return
        try:
            alloc = ts.allocated_by_code()
        except Exception:  # noqa: BLE001
            return
        pairs = sorted(alloc.items(), key=lambda kv: -kv[1])
        if len(pairs) < 2:
            return
        rid = getattr(rv, "record_id", -1)
        box = QGroupBox("⚡ 一键生成拆分科目行（零售小票多工种）", parent)
        bl = QVBoxLayout(box)
        cb = QCheckBox(f"生成下面 {len(pairs)} 个拆分科目行（税费已按比例摊入各码）", box)
        cb.setChecked(True)
        bl.addWidget(cb)
        code_desc = getattr(ts, "code_desc", {}) or {}
        lines = [f"　{code}　{code_desc.get(code, '')}　${amt:,.2f}" for code, amt in pairs]
        preview = QLabel("\n".join(lines), box)
        preview.setStyleSheet("color:#222; font-family:Consolas,monospace;")
        bl.addWidget(preview)
        full = round(
            sum(a for _c, a in pairs)
            + getattr(ts, "misc_amount", 0.0)
            + getattr(ts, "unmatched_amount", 0.0),
            2,
        )
        foot = QLabel(
            f"合计=${full:,.2f}。与本行金额的差额（销售税/非材料/认不出/OCR差）会自动进一条"
            "「待核对」余额行，保证求和=总额。勾选后点「应用勾选写回」即在本行下生成这些拆分行"
            "（紫色标记、可撤销）。",
            box,
        )
        foot.setWordWrap(True)
        foot.setStyleSheet("color:#666; font-size:11px;")
        bl.addWidget(foot)
        lay.addWidget(box)
        self._gen_splits.append((rid, [(c, a) for c, a in pairs], cb))

    def _on_apply(self):
        self._applied = True
        self.accept()

    def checked_items(self):
        """勾选的可写项 [(record_id, ReconItem), …](供控制器写回)。"""
        return [(rid, it) for (rid, it, cb) in self._checks if cb.isChecked()]

    def receipt_splits_to_generate(self):
        """勾选了"一键生成拆分行"的: [(record_id, [(code, amount), …]), …](供控制器落地)。"""
        return [(rid, list(pairs)) for (rid, pairs, cb) in self._gen_splits if cb.isChecked()]

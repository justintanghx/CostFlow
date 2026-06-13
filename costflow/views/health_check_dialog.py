"""本地体检 / 附件全文搜索弹窗(大改造III F-M5)。

- 异常体检: 显示 ``anomaly.scan_anomalies`` 的规则发现(重复付款/凑整大额/拆分不平/缺附件), 只提示。
- 附件全文搜索: 在已 OCR 过的附件文字(``ocr_text_cache``)里按关键词找文件/行号。
``search_fn`` 注入(``callable(query)->list[dict]``)便于 offscreen 单测。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

_SEV_ICON = {"high": "🔴", "medium": "🟡", "low": "⚪"}
_KIND_ZH = {
    "duplicate_payment": "重复付款",
    "round_amount": "凑整大额",
    "split_imbalance": "拆分不平",
    "missing_attachment": "缺附件大额",
    "over_budget": "超预算",
}


class HealthCheckDialog(QDialog):
    def __init__(self, parent=None, *, findings=None, search_fn=None):
        super().__init__(parent)
        self._findings = list(findings or [])
        self._search_fn = search_fn
        self.setWindowTitle("本地体检 / 附件搜索")
        self.setMinimumSize(680, 520)
        self._build()

    def _build(self):
        v = QVBoxLayout(self)
        tabs = QTabWidget(self)
        tabs.addTab(self._anomaly_tab(), f"异常体检（{len(self._findings)}）")
        tabs.addTab(self._search_tab(), "附件全文搜索")
        v.addWidget(tabs, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("关闭", self)
        btn.clicked.connect(self.accept)
        row.addWidget(btn)
        v.addLayout(row)

    def _anomaly_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        if not self._findings:
            lay.addWidget(QLabel("✅ 未发现异常（重复付款 / 凑整大额 / 拆分不平 / 缺附件大额）。"))
            lay.addStretch(1)
            return w
        lay.addWidget(QLabel("纯规则体检，只提示不自动改；记下问题行号再去右键『本地核对』。"))
        t = QTableWidget(len(self._findings), 3, w)
        t.setHorizontalHeaderLabels(["严重度", "类型", "说明（含行号）"])
        t.verticalHeader().setVisible(False)
        t.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for r, f in enumerate(self._findings):
            t.setItem(r, 0, QTableWidgetItem(f"{_SEV_ICON.get(f.severity, '')} {f.severity}"))
            t.setItem(r, 1, QTableWidgetItem(_KIND_ZH.get(f.kind, f.kind)))
            ids = ("  行号: " + ",".join(map(str, f.record_ids))) if f.record_ids else ""
            t.setItem(r, 2, QTableWidgetItem(str(f.message) + ids))
        lay.addWidget(t, 1)
        return w

    def _search_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("搜索已 OCR 过的附件文字（先用过『本地核对』的附件才在库里）："))
        row = QHBoxLayout()
        self._q = QLineEdit(w)
        self._q.setPlaceholderText("输入关键词，如 Home Depot / 06-12 / lumber")
        self._q.returnPressed.connect(self._do_search)
        btn = QPushButton("搜索", w)
        btn.clicked.connect(self._do_search)
        row.addWidget(self._q, 1)
        row.addWidget(btn)
        lay.addLayout(row)
        self._results = QTableWidget(0, 3, w)
        self._results.setHorizontalHeaderLabels(["行号", "文件", "行数"])
        self._results.verticalHeader().setVisible(False)
        self._results.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._results, 1)
        return w

    def _do_search(self):
        if self._search_fn is None:
            return
        q = self._q.text().strip()
        rows = self._search_fn(q) if q else []
        self._results.setRowCount(len(rows))
        for r, item in enumerate(rows):
            rid = item.get("record_id")
            self._results.setItem(r, 0, QTableWidgetItem("" if rid is None else str(rid)))
            self._results.setItem(r, 1, QTableWidgetItem(str(item.get("file_path", ""))))
            self._results.setItem(r, 2, QTableWidgetItem(str(item.get("line_count", ""))))

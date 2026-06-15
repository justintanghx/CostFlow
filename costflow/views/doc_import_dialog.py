"""AI 识别文档助手(大改造III F-M1③) —— 选文件 → 三类分流抽取 → **代码校验** → 展示供复核。

owner 流水线: 结构化(xlsx/csv)直接读行; 数字文档/图片走本地模型(Phi-4-mm)抽成统一结构 →
``validate_document`` 用**代码核对算术**(行 数量×单价、各行合计 vs 总额)→ 低置信标人工复核。
本对话框只管「选文件 + 跑抽取(后台线程) + 渲染结果(含置信/问题红标)」; ``extractor`` 注入便于
offscreen 冒烟(不依赖真装 Ollama)。``extraction_to_html`` 是纯函数, 单独可测。
"""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)


def _esc(x) -> str:
    return str(x if x is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt_num(x) -> str:
    try:
        return f"{float(x):,.2f}"
    except (TypeError, ValueError):
        return _esc(x)


def extraction_to_html(result) -> str:
    """把 ExtractionResult 渲染成复核用 HTML(纯函数, 可单测)。低置信/问题红标, 缺模型给提示。"""
    if result is None:
        return "<p style='color:#9aa0a6'>（无结果）</p>"
    parts: list[str] = [f"<p><b>分流类别：</b>{_esc(getattr(result, 'kind', ''))}</p>"]
    if getattr(result, "error", ""):
        parts.append(f"<p style='color:#8a1f11'>⚠ {_esc(result.error)}</p>")
    if getattr(result, "needs_model", False):
        parts.append(
            "<p style='color:#8a6d00'>该文件无文字层、且未启用识别。请安装 rapidocr-onnxruntime"
            "(图片/扫描件 OCR), 或到「AI ▾ → 本地 AI 设置」启用本地 AI 后重试。</p>"
        )
    rows = getattr(result, "rows", None)
    if rows:
        parts.append("<p><b>结构化文件内容（前 20 行）：</b></p><table border=1 cellspacing=0 cellpadding=3>")
        for r in rows[:20]:
            cells = "".join(f"<td>{_esc(c)}</td>" for c in (r or []))
            parts.append(f"<tr>{cells}</tr>")
        parts.append("</table>")
        if len(rows) > 20:
            parts.append(f"<p style='color:#9aa0a6'>… 共 {len(rows)} 行</p>")
    doc = getattr(result, "document", None)
    if doc is not None:
        parts.append("<p><b>抽取结果：</b></p><ul>")
        for label, val in (
            ("类型", doc.doc_type), ("供应商", doc.vendor), ("日期", doc.date),
            ("币种", doc.currency), ("总额", _fmt_num(doc.total) if doc.total is not None else ""),
        ):
            if val:
                parts.append(f"<li>{label}：{_esc(val)}</li>")
        parts.append("</ul>")
        if doc.line_items:
            parts.append(
                "<table border=1 cellspacing=0 cellpadding=3><tr>"
                "<th>说明</th><th>数量</th><th>单价</th><th>金额</th></tr>"
            )
            for it in doc.line_items:
                parts.append(
                    f"<tr><td>{_esc(it.description)}</td><td align=right>{_fmt_num(it.quantity)}</td>"
                    f"<td align=right>{_fmt_num(it.unit_price)}</td>"
                    f"<td align=right>{_fmt_num(it.amount)}</td></tr>"
                )
            parts.append("</table>")
    val = getattr(result, "validation", None)
    if val is not None:
        pct = int(round(val.confidence * 100))
        color = "#0b6b2f" if val.ok else ("#8a6d00" if val.confidence >= 0.5 else "#8a1f11")
        parts.append(
            f"<p style='color:{color}'><b>代码校验置信度：{pct}%</b>"
            f"{'（✅ 通过）' if val.ok else '（需人工复核）'}</p>"
        )
        if val.issues:
            parts.append("<ul style='color:#8a1f11'>")
            for iss in val.issues:
                parts.append(f"<li>{_esc(iss)}</li>")
            parts.append("</ul>")
    return "\n".join(parts)


class _ExtractWorker(QThread):
    done = pyqtSignal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            out = self._fn()
        except Exception as e:  # noqa: BLE001
            out = e
        self.done.emit(out)


class DocImportDialog(QDialog):
    """选文件 → AI 识别文档 → 展示结构化结果 + 代码校验置信(供复核)。"""

    def __init__(self, parent=None, *, extractor=None):
        super().__init__(parent)
        self._extractor = extractor  # callable(path)->ExtractionResult
        self._path = ""
        self._worker = None
        self.setWindowTitle("AI 识别文档")
        self.setMinimumSize(620, 460)
        self._build_ui()

    def _build_ui(self) -> None:
        v = QVBoxLayout(self)
        intro = QLabel(
            "选择 发票/小票/合同/PDF/Excel 等文件 → 图片/扫描件由本机 OCR 读字、抽成结构化数据；"
            "金额由软件代码核对，低置信项会标红供人工复核。纯本地离线，数据不出本机。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        v.addWidget(intro)
        row = QHBoxLayout()
        self.lbl_path = QLabel("未选择文件", self)
        self.lbl_path.setStyleSheet("color:#5f6368;")
        row.addWidget(self.lbl_path, 1)
        self.btn_pick = QPushButton("选择文件…", self)
        self.btn_pick.clicked.connect(self._pick)
        row.addWidget(self.btn_pick)
        self.btn_run = QPushButton("识别", self)
        self.btn_run.clicked.connect(self._run)
        self.btn_run.setEnabled(False)
        row.addWidget(self.btn_run)
        v.addLayout(row)
        self.result = QTextBrowser(self)
        v.addWidget(self.result, 1)

    def _pick(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要识别的文件", "",
            "支持的文件 (*.xlsx *.xls *.csv *.pdf *.docx *.png *.jpg *.jpeg);;所有文件 (*.*)",
        )
        if path:
            self.set_path(path)

    def set_path(self, path: str) -> None:
        self._path = path
        self.lbl_path.setText(path)
        self.btn_run.setEnabled(bool(path))

    def _run(self) -> None:
        if not self._path or self._extractor is None or self._worker is not None:
            if self._extractor is None:
                self.result.setHtml(
                    "<p style='color:#8a1f11'>未配置识别器（请先在「AI ▾ → 本地 AI 设置」启用本地 AI）。</p>"
                )
            return
        self.btn_run.setEnabled(False)
        self.result.setHtml("<p style='color:#5f6368'>识别中…（本地模型较慢，请稍候）</p>")
        path = self._path
        self._worker = _ExtractWorker(lambda: self._extractor(path), self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, result) -> None:
        self._worker = None
        self.btn_run.setEnabled(True)
        if isinstance(result, Exception):
            self.result.setHtml(f"<p style='color:#8a1f11'>识别失败：{_esc(result)}</p>")
            return
        self.result.setHtml(extraction_to_html(result))

"""文件翻译弹窗(大改造III F-M6, req5): 选文件 → 提取文字(图片本机 OCR)→ 逐行翻译 → 双语对照。

``translator`` = ``callable(text, dst)->str``(控制器注入, 默认接软件既有 translate_text);
``ocr_provider`` 给图片/扫描件 OCR。后台线程跑(复用 doc_import_dialog 的 ``_ExtractWorker``)。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


class FileTranslateDialog(QDialog):
    def __init__(self, parent=None, *, translator=None, ocr_provider=None):
        super().__init__(parent)
        self._translator = translator
        self._ocr_provider = ocr_provider
        self._path = ""
        self._worker = None
        self.setWindowTitle("文件翻译")
        self.setMinimumSize(720, 560)
        self._build()

    def _build(self):
        v = QVBoxLayout(self)
        notice = QLabel(
            "提取文件文字（图片/扫描件用本机 OCR）后逐行翻译。翻译走与「单元格翻译」相同的翻译服务；"
            "财务敏感文件请斟酌。"
        )
        notice.setWordWrap(True)
        notice.setStyleSheet("color:#8a6d00;")
        v.addWidget(notice)
        row = QHBoxLayout()
        self.lbl = QLabel("未选择文件", self)
        self.lbl.setStyleSheet("color:#5f6368;")
        row.addWidget(self.lbl, 1)
        self.cmb = QComboBox(self)
        self.cmb.addItem("→ 中文", "zh")
        self.cmb.addItem("→ English", "en")
        row.addWidget(self.cmb)
        btn_pick = QPushButton("选择文件…", self)
        btn_pick.clicked.connect(self._pick)
        row.addWidget(btn_pick)
        self.btn_run = QPushButton("翻译", self)
        self.btn_run.setEnabled(False)
        self.btn_run.clicked.connect(self._run)
        row.addWidget(self.btn_run)
        v.addLayout(row)
        self.table = QTableWidget(0, 2, self)
        self.table.setHorizontalHeaderLabels(["原文", "译文"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setWordWrap(True)
        v.addWidget(self.table, 1)

    def _pick(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要翻译的文件",
            "",
            "支持的文件 (*.xlsx *.xls *.csv *.pdf *.docx *.txt *.png *.jpg *.jpeg);;所有文件 (*.*)",
        )
        if path:
            self._path = path
            self.lbl.setText(path)
            self.btn_run.setEnabled(True)

    def _run(self):
        if not self._path or self._translator is None or self._worker is not None:
            return
        from costflow.services.doc_intelligence.file_translate import translate_file
        from costflow.views.doc_import_dialog import _ExtractWorker

        dst = self.cmb.currentData()
        self.btn_run.setEnabled(False)
        self.table.setRowCount(0)
        path, translator, ocr = self._path, self._translator, self._ocr_provider
        self._worker = _ExtractWorker(
            lambda: translate_file(
                path, translate_fn=lambda t: translator(t, dst), ocr_provider=ocr
            ),
            self,
        )
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, result):
        self._worker = None
        self.btn_run.setEnabled(True)
        if isinstance(result, Exception):
            QMessageBox.warning(self, "文件翻译", f"翻译失败：\n{result}")
            return
        if getattr(result, "error", ""):
            QMessageBox.information(self, "文件翻译", str(result.error))
            return
        pairs = list(getattr(result, "pairs", []) or [])
        self.table.setRowCount(len(pairs))
        for r, (o, t) in enumerate(pairs):
            self.table.setItem(r, 0, QTableWidgetItem(str(o)))
            self.table.setItem(r, 1, QTableWidgetItem(str(t)))
        self.table.resizeRowsToContents()

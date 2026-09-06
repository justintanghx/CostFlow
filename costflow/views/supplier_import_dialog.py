"""Explicit worksheet, header and supplier column selection before uploading."""

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
)

from costflow.services.i18n import current_language, t
from costflow.services.supplier_import_mapping import (
    SUPPLIER_IMPORT_ALIASES,
    validate_supplier_mapping,
)
from costflow.workers.supplier_import_preview_worker import SupplierImportPreviewWorker


class SupplierImportDialog(QDialog):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("import.type.vendor_master"))
        self._closing = False
        self._sheets = {}
        self._english = current_language() == "en"
        self.resize(650, 370)
        available = self.screen().availableGeometry()
        self.setMaximumSize(max(1, available.width() - 32), max(1, available.height() - 64))
        layout = QVBoxLayout(self)
        self.message = QLabel(self._text("正在本地读取表头…", "Reading local headers…"))
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        form = QFormLayout()
        layout.addLayout(form)
        self.sheet = QComboBox()
        self.header = QSpinBox()
        self.header.setRange(1, 50)
        form.addRow(self._text("工作表", "Worksheet"), self.sheet)
        form.addRow(self._text("表头行（前50行）", "Header row (first 50 rows)"), self.header)
        self.columns = {}
        for key, zh, en in (
            ("vendor_number", "供应商编号（可选）", "Supplier number (optional)"),
            ("vendor_name", "供应商名称 *", "Supplier name *"),
            ("scope_of_work", "承包范围（可选）", "Contracting scope (optional)"),
            ("scope_cost_codes", "承包范围对应科目代码（可选）", "Scope cost codes (optional)"),
        ):
            combo = QComboBox()
            combo.setMinimumWidth(250)
            self.columns[key] = combo
            form.addRow(self._text(zh, en), combo)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        layout.addWidget(self.buttons)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.sheet.currentIndexChanged.connect(self._refresh_columns)
        self.header.valueChanged.connect(self._refresh_columns)
        self.worker = SupplierImportPreviewWorker(path, self)
        self.worker.finished.connect(self._loaded)
        self.worker.start()

    def _text(self, zh, en):
        return en if self._english else zh

    def _loaded(self):
        if self._closing:
            super().reject()
            return
        if self.worker.error:
            self.message.setText(self._text("读取失败：", "Read failed: ") + str(self.worker.error))
            return
        self._sheets = dict(self.worker.sheets)
        self.sheet.addItems(list(self._sheets))
        # Prefer the row with the most literal known supplier headers.
        names = {name.casefold() for values in SUPPLIER_IMPORT_ALIASES.values() for name in values}
        rows = self._sheets[self.sheet.currentText()]
        best = max(range(len(rows)), key=lambda i: sum(str(cell or "").strip().casefold() in names for cell in rows[i]))
        self.header.setValue(best + 1)
        self._refresh_columns()
        self.message.setText(self._text("选择要导入的列。多个科目代码可用分号分隔；不选择代码列时保留已有人工代码。",
                                        "Choose columns to import. Separate multiple codes with semicolons; omitting codes preserves manual defaults."))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

    def _refresh_columns(self):
        rows = self._sheets.get(self.sheet.currentText(), [])
        index = self.header.value() - 1
        headers = rows[index] if index < len(rows) else ()
        for key, combo in self.columns.items():
            combo.clear()
            combo.addItem(self._text("不导入", "Do not import"), None)
            aliases = {alias.casefold() for alias in SUPPLIER_IMPORT_ALIASES[key]}
            for col, value in enumerate(headers):
                label = str(value or "").strip()
                combo.addItem(f"{col + 1}: {label}", col)
                if label.casefold() in aliases:
                    combo.setCurrentIndex(col + 1)

    def selection(self):
        return validate_supplier_mapping({
            "sheet": self.sheet.currentText(), "header_row": self.header.value(),
            "columns": {key: combo.currentData() for key, combo in self.columns.items() if combo.currentData() is not None},
        })

    def accept(self):
        try:
            self.selection()
        except ValueError:
            self.message.setText(self._text("请选择供应商名称列，同一列不可重复分配。", "Choose a supplier name column; each column can only be assigned once."))
            return
        super().accept()

    def reject(self):
        if self.worker.isRunning():
            self._closing = True
            self.worker.requestInterruption()
            self.message.setText(self._text("正在取消…", "Cancelling…"))
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker.isRunning():
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)

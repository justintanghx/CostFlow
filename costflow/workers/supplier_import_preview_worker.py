"""Read a bounded local supplier header preview without blocking the desktop."""

from itertools import islice
from pathlib import Path

from PyQt6.QtCore import QThread


class SupplierImportPreviewWorker(QThread):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = path
        self.sheets = []
        self.error = None

    def run(self):
        from costflow.services.excel_safe_read import safe_load_workbook

        try:
            if Path(self.path).stat().st_size > 50 * 1024 * 1024:
                raise ValueError("Supplier workbook exceeds 50 MB")
            workbook = safe_load_workbook(self.path, read_only=True, data_only=True)
            try:
                if len(workbook.sheetnames) > 64:
                    raise ValueError("Supplier workbook exceeds 64 worksheets")
                for name in workbook.sheetnames:
                    if self.isInterruptionRequested():
                        return
                    sheet = workbook[name]
                    rows = list(islice(sheet.iter_rows(max_row=50, max_col=min(sheet.max_column or 1, 256), values_only=True), 50))
                    if any(any(str(value or "").strip() for value in row) for row in rows):
                        self.sheets.append((name, rows))
            finally:
                workbook.close()
            if not self.sheets:
                raise ValueError("Supplier workbook has no headers in the first 50 rows")
        except Exception as exc:
            self.error = exc

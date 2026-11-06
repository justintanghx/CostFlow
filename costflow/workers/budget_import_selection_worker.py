"""Cancellable, local-only budget discovery before creating an upload lifecycle."""

import hashlib

from PyQt6.QtCore import QThread

from costflow.services.budget_workbook_reader import BudgetScanCancelled, scan_budget_workbook


class BudgetImportSelectionWorker(QThread):
    def __init__(self, path, parent=None, *, cached=None):
        super().__init__(parent)
        self.path, self.cached = path, cached
        self.catalog = None
        self.error = None
        self.cancelled = False

    def run(self):
        try:
            digest = hashlib.sha256()
            with open(self.path, "rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    if self.isInterruptionRequested():
                        raise BudgetScanCancelled()
                    digest.update(chunk)
            if self.cached and self.cached.get("file_sha256") == digest.hexdigest():
                catalog = self.cached
            else:
                catalog = scan_budget_workbook(self.path, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                raise BudgetScanCancelled()
            self.catalog = catalog
        except BudgetScanCancelled:
            self.cancelled = True
        except Exception as exc:
            self.error = exc

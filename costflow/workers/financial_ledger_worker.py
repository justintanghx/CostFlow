"""Cancellable ledger parsing/comparison and explicit accounting operations."""

from __future__ import annotations

import threading

from PyQt6.QtCore import QThread


class FinancialLedgerWorker(QThread):
    def __init__(self, *, identity, operation, parent=None):
        super().__init__(parent)
        self.identity = identity
        self.operation = operation
        self.cancelled = threading.Event()
        self.result = None
        self.error = None

    def cancel(self):
        self.cancelled.set()

    def run(self):
        try:
            if self.cancelled.is_set():
                return
            self.result = self.operation(self.cancelled.is_set)
        except Exception as error:
            self.error = error

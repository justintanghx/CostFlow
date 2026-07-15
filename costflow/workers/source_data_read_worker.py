"""Cancellable off-UI-thread source-data reads."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PyQt6.QtCore import QThread, pyqtSignal


class SourceDataReadWorker(QThread):
    """Run one authoritative row/page request without blocking Qt."""

    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, load: Callable[[], dict], parent=None) -> None:
        super().__init__(parent)
        self._load = load
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if self._cancelled.is_set():
            return
        try:
            payload = self._load()
        except Exception as exc:  # noqa: BLE001 - surface transport/authority failures
            if not self._cancelled.is_set():
                self.failed.emit(str(exc))
            return
        if not self._cancelled.is_set():
            self.loaded.emit(payload)

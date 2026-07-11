"""Qt worker for an explicit Business API source-import lifecycle."""

from __future__ import annotations

import queue
import threading
from typing import Protocol

from PyQt6.QtCore import QThread, pyqtSignal


class SourceImportLifecycle(Protocol):
    def preview(self, *, progress=None) -> dict: ...

    def confirm(self) -> dict: ...

    def cancel_preview(self) -> dict: ...

    def cancel(self) -> None: ...


class BusinessApiSourceImportWorker(QThread):
    """Upload, await a UI decision, then confirm or cancel in one worker thread."""

    preview_ready = pyqtSignal(object)
    confirmed = pyqtSignal(object)
    cancelled = pyqtSignal(object)
    failed = pyqtSignal(object)
    progress = pyqtSignal(int, int)

    def __init__(self, lifecycle: SourceImportLifecycle, *, parent=None) -> None:
        super().__init__(parent)
        self._lifecycle = lifecycle
        self._decisions: queue.Queue[str] = queue.Queue(maxsize=1)
        self._decision_lock = threading.Lock()
        self._decision_submitted = False
        self._failure: Exception | None = None

    @property
    def failure(self) -> Exception | None:
        return self._failure

    def confirm_preview(self) -> None:
        self._submit_decision("confirm")

    def cancel_preview(self) -> None:
        self._submit_decision("cancel")

    def cancel(self) -> None:
        self._lifecycle.cancel()
        self._submit_decision("cancel")

    def run(self) -> None:
        try:
            preview = self._lifecycle.preview(
                progress=lambda sent, total: self.progress.emit(int(sent), int(total))
            )
            self.preview_ready.emit(preview)
            decision = self._decisions.get()
            if decision == "confirm":
                self.confirmed.emit(self._lifecycle.confirm())
            else:
                self.cancelled.emit(self._lifecycle.cancel_preview())
        except Exception as exc:  # noqa: BLE001 - surface lifecycle diagnostics to UI
            self._failure = exc
            self.failed.emit(exc)

    def _submit_decision(self, decision: str) -> None:
        with self._decision_lock:
            if self._decision_submitted:
                return
            self._decision_submitted = True
            self._decisions.put_nowait(decision)

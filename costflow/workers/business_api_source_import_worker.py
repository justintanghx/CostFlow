"""Qt worker for an explicit Business API source-import lifecycle."""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from typing import Protocol

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.services.raw_file_import_client import ImportCancelled


class SourceImportLifecycle(Protocol):
    def preview(self, *, progress=None) -> dict: ...

    def confirm(self, *, ramp_resolutions=None) -> dict: ...

    def cancel_preview(self) -> dict: ...

    def request_cancel(self) -> None: ...


class BusinessApiSourceImportWorker(QThread):
    """Upload, await a UI decision, then confirm or cancel in one worker thread."""

    preview_ready = pyqtSignal(object)
    confirmed = pyqtSignal(object)
    cancelled = pyqtSignal(object)
    failed = pyqtSignal(object)
    progress = pyqtSignal(int, int)

    def __init__(
        self,
        lifecycle: SourceImportLifecycle | Callable[[], SourceImportLifecycle],
        *,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._lifecycle: SourceImportLifecycle | None = (
            None if callable(lifecycle) else lifecycle
        )
        self._lifecycle_factory = (
            lifecycle if callable(lifecycle) else lambda: lifecycle
        )
        self._decisions: queue.Queue[str] = queue.Queue(maxsize=1)
        self._decision_lock = threading.Lock()
        self._decision_submitted = False
        self._ramp_resolutions: list[dict] = []
        self._failure: Exception | None = None
        self._preview_result: dict = {}
        self._confirmed_result: dict = {}
        self._cancelled_result: dict = {}
        self._close_cancel_requested = threading.Event()
        self._user_cancel_requested = threading.Event()

    @property
    def failure(self) -> Exception | None:
        return self._failure

    @property
    def preview_result(self) -> dict:
        return dict(self._preview_result)

    @property
    def confirmed_result(self) -> dict:
        return dict(self._confirmed_result)

    @property
    def cancelled_result(self) -> dict:
        return dict(self._cancelled_result)

    @property
    def close_cancel_requested(self) -> bool:
        return self._close_cancel_requested.is_set()

    def confirm_preview(self, ramp_resolutions: list[dict] | None = None) -> None:
        self._submit_decision(
            "confirm",
            ramp_resolutions=list(ramp_resolutions or []),
        )

    def cancel_preview(self) -> None:
        self._submit_decision("cancel")

    def cancel(self) -> None:
        """Cancel because the owning window is closing; suppress late UI signals."""

        self._close_cancel_requested.set()
        self._interrupt_active_preview()

    def request_user_cancel(self) -> None:
        """Cancel the visible preview while preserving an observable terminal signal."""

        self._user_cancel_requested.set()
        self._interrupt_active_preview()

    def _interrupt_active_preview(self) -> None:
        request_cancel = getattr(self._lifecycle, "request_cancel", None)
        if callable(request_cancel):
            request_cancel()
        self.requestInterruption()
        self._submit_decision("cancel")

    def run(self) -> None:
        try:
            lifecycle = self._lifecycle_factory()
            self._lifecycle = lifecycle
            if self.close_cancel_requested:
                return
            preview = lifecycle.preview(
                progress=self._emit_progress
            )
            if str(preview.get("status") or "") == "succeeded":
                self._confirmed_result = dict(preview)
                self.confirmed.emit(preview)
                return
            if self.close_cancel_requested:
                self._cancel_preview_after_close()
                return
            while True:
                if self.close_cancel_requested:
                    self._cancel_preview_after_close()
                    return
                self._preview_result = dict(preview)
                self.preview_ready.emit(preview)
                decision = self._decisions.get()
                if decision == "confirm":
                    if self.close_cancel_requested:
                        self._cancel_preview_after_close()
                        return
                    if self._ramp_resolutions:
                        result = lifecycle.confirm(
                            ramp_resolutions=list(self._ramp_resolutions)
                        )
                    else:
                        result = lifecycle.confirm()
                    if self.close_cancel_requested:
                        self._cancel_preview_after_close()
                        return
                    if (
                        result.get("status") == "awaiting_confirmation"
                        and result.get("preview_token")
                    ):
                        preview = dict(result)
                        self._prepare_next_decision()
                        continue
                    self._confirmed_result = dict(result)
                    self.confirmed.emit(result)
                else:
                    result = lifecycle.cancel_preview()
                    if not self.close_cancel_requested:
                        self._cancelled_result = dict(result)
                        self.cancelled.emit(result)
                return
        except ImportCancelled:
            if self.close_cancel_requested:
                return
            if self._user_cancel_requested.is_set():
                result = {"status": "cancelled", "stage": "preview"}
                self._cancelled_result = result
                self.cancelled.emit(result)
                return
            exc = ImportCancelled("file import cancelled")
            self._failure = exc
            self.failed.emit(exc)
        except Exception as exc:  # noqa: BLE001 - surface lifecycle diagnostics to UI
            if self.close_cancel_requested:
                return
            self._failure = exc
            self.failed.emit(exc)

    def _emit_progress(self, sent: int, total: int) -> None:
        if not self.close_cancel_requested:
            self.progress.emit(int(sent), int(total))

    def _cancel_preview_after_close(self) -> None:
        if self._lifecycle is None:
            return
        try:
            self._lifecycle.cancel_preview()
        except Exception:
            pass

    def _submit_decision(
        self,
        decision: str,
        *,
        ramp_resolutions: list[dict] | None = None,
    ) -> None:
        with self._decision_lock:
            if self._decision_submitted:
                return
            if decision == "confirm":
                self._ramp_resolutions = list(
                    ramp_resolutions or []
                )
            self._decision_submitted = True
            self._decisions.put_nowait(decision)

    def _prepare_next_decision(self) -> None:
        with self._decision_lock:
            self._ramp_resolutions = []
            self._decision_submitted = False

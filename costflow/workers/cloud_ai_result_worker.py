"""Qt worker for cloud-authoritative AI result lifecycle operations."""

from __future__ import annotations

import threading

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.services.cloud_ai_result_authority import CloudAIResultAuthority


class CloudAIResultWorker(QThread):
    completed = pyqtSignal(str, object)
    failed = pyqtSignal(str, str)

    def __init__(
        self,
        *,
        runtime,
        action: str,
        command=None,
        scope=None,
        job_factory=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._action = str(action or "")
        self._command = command
        self._scope = scope
        self._job_factory = job_factory
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if self._cancelled.is_set():
            return
        authority = CloudAIResultAuthority(self._runtime)
        try:
            if self._action == "load_context":
                summary_scope, cost_code_scope = self._scope
                result = (
                    authority.load(summary_scope),
                    authority.load(cost_code_scope),
                )
            elif self._action in {"pending", "discard"}:
                result = authority.persist(self._command)
            elif self._action == "batch_pending":
                result = authority.persist_many(tuple(self._command or ()))
            elif self._action == "apply":
                result = authority.apply(
                    self._command,
                    scope=self._scope,
                    job_factory=self._job_factory,
                    stop_event=self._cancelled,
                )
            else:
                raise ValueError(f"unsupported cloud AI result action: {self._action}")
        except Exception as exc:  # noqa: BLE001 - emit every authority failure
            if not self._cancelled.is_set():
                self.failed.emit(self._action, str(exc))
            return
        if not self._cancelled.is_set():
            self.completed.emit(self._action, result)


__all__ = ["CloudAIResultWorker"]

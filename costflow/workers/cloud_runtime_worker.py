"""Cancelable Qt workers for authoritative cloud snapshots, mutations and jobs."""

from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal


class CloudSnapshotWorker(QThread):
    loaded = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, str)

    def __init__(
        self,
        *,
        state,
        runtime,
        scope,
        generation: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._runtime = runtime
        self._scope = scope
        self._generation = int(generation)
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if self._cancelled.is_set():
            return
        try:
            snapshot = self._state.load(
                self._runtime,
                self._scope,
                generation=self._generation,
            )
        except Exception as exc:  # noqa: BLE001 - surface every authority failure
            _mark_perf("CLOUD-VIEW-FAILED", error=str(exc)[:160])
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, self._scope, str(exc))
            return
        if not self._cancelled.is_set():
            _mark_perf(
                "CLOUD-VIEW-READY",
                view=str(getattr(self._scope, "view_key", "") or ""),
                revision=str(getattr(snapshot, "revision", "") or ""),
                rows=len(getattr(snapshot, "rows", ()) or ()),
            )
            self.loaded.emit(self._generation, self._scope, snapshot)


class CloudMutationWorker(QThread):
    completed = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        runtime,
        command,
        generation: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._command = command
        self._generation = int(generation)
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if self._cancelled.is_set():
            return
        try:
            commands = (
                tuple(self._command)
                if isinstance(self._command, (list, tuple))
                else (self._command,)
            )
            ready = self._runtime.ensure_session_ready()
            if not bool(getattr(ready, "active", False)):
                raise RuntimeError("active cloud session is required")
            results = []
            for command in commands:
                if self._cancelled.is_set():
                    return
                _mark_perf(
                    "CLOUD-MUTATION-PENDING",
                    entity=str(getattr(command, "entity_type", "") or ""),
                    entity_id=str(getattr(command, "entity_id", "") or ""),
                    field=str(getattr(command, "field_key", "") or ""),
                )
                results.append(self._runtime.submit_mutation(command))
            result = results[0] if len(results) == 1 else tuple(results)
        except Exception as exc:  # noqa: BLE001 - emit diagnosable cloud failure
            _mark_perf("CLOUD-MUTATION-FAILED", error=str(exc)[:160])
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, exc)
            return
        if not self._cancelled.is_set():
            _mark_perf(
                "CLOUD-MUTATION-CONFIRMED",
                revision=str(
                    getattr(results[-1], "revision", "") if results else ""
                ),
                count=len(results),
            )
            self.completed.emit(self._generation, result)


class CloudChangeListenerWorker(QThread):
    """Bridge validated runtime scope events into Qt's queued signal boundary."""

    changed = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, str)

    def __init__(
        self,
        *,
        runtime,
        scope,
        generation: int,
        last_event_id: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._scope = scope
        self._generation = int(generation)
        self._last_event_id = max(0, int(last_event_id or 0))
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            events = self._runtime.subscribe_scope_changes(
                self._scope,
                last_event_id=self._last_event_id,
                stop_event=self._cancelled,
            )
            for event in events:
                if self._cancelled.is_set():
                    return
                self.changed.emit(self._generation, self._scope, event)
        except Exception as exc:  # noqa: BLE001 - surface terminal listener failure
            _mark_perf("CLOUD-CHANGE-LISTENER-FAILED", error=str(exc)[:160])
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, self._scope, str(exc))


class CloudJobWorker(QThread):
    started = pyqtSignal(int, object)
    progress = pyqtSignal(int, object)
    completed = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    TERMINAL = frozenset({"succeeded", "failed", "cancelled", "dead"})

    def __init__(
        self,
        *,
        runtime,
        command,
        generation: int,
        poll_interval_seconds: float = 0.1,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._command = command
        self._generation = int(generation)
        self._poll_interval = max(0.01, min(float(poll_interval_seconds), 0.5))
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            ready = self._runtime.ensure_session_ready()
            if not bool(getattr(ready, "active", False)):
                raise RuntimeError("active cloud session is required")
            status = self._runtime.start_job(self._command)
            self.started.emit(self._generation, status)
            while not self._cancelled.is_set():
                state = str(getattr(status, "status", "") or "").casefold()
                if state in self.TERMINAL:
                    if state == "succeeded":
                        self.completed.emit(self._generation, status)
                    else:
                        raise RuntimeError(
                            f"cloud job {getattr(status, 'job_id', '')} ended as {state}"
                        )
                    return
                if self._cancelled.wait(self._poll_interval):
                    return
                status = self._runtime.observe_job(getattr(status, "job_id", ""))
                self.progress.emit(self._generation, status)
        except Exception as exc:  # noqa: BLE001 - surface every terminal job failure
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, str(exc))


def _mark_perf(event: str, **fields: Any) -> None:
    """Write diagnostics from a worker thread, never the Qt event loop."""
    try:
        from costflow.services import perf_log

        perf_log.mark(event, **fields)
    except Exception:
        pass


__all__ = [
    "CloudChangeListenerWorker",
    "CloudJobWorker",
    "CloudMutationWorker",
    "CloudSnapshotWorker",
]

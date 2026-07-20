"""Generation-guarded background reads for Business API models."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.services.business_api_client import ConditionalReadResult
from costflow.services.business_api_read_cache import (
    BusinessApiReadCache,
    ReadCacheEntry,
    ReadCacheKey,
)


class ReadGenerationGuard:
    """Tracks the latest requested scope so stale workers cannot publish or write."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._generation = 0

    def begin(self) -> int:
        with self._lock:
            self._generation += 1
            return self._generation

    def is_current(self, generation: int) -> bool:
        with self._lock:
            return int(generation) == self._generation

    def run_if_current(self, generation: int, operation: Callable[[], None]) -> bool:
        """Run a cache write atomically with the current-generation check."""
        with self._lock:
            if int(generation) != self._generation:
                return False
            operation()
            return True


FetchRead = Callable[[str], ConditionalReadResult]
LoadProjection = Callable[[], object]
RunMutation = Callable[[], object]


class BusinessApiReadWorker(QThread):
    """Read cache then validate remotely without blocking the Qt event loop."""

    cached = pyqtSignal(int, object)
    loaded = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(
        self,
        *,
        cache: BusinessApiReadCache,
        key: ReadCacheKey,
        generation: int,
        guard: ReadGenerationGuard,
        fetch: FetchRead,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._cache = cache
        self._key = key
        self._generation = int(generation)
        self._guard = guard
        self._fetch = fetch
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            cached = self._cache.get(self._key)
            if cached is not None and self._may_publish():
                self.cached.emit(self._generation, cached)
            if not self._may_publish():
                return
            response = self._fetch(cached.etag if cached is not None else "")
            if not self._may_publish():
                return
            entry: ReadCacheEntry | None = None

            def apply() -> None:
                nonlocal entry
                entry = self._apply_response(cached, response)

            if not self._guard.run_if_current(self._generation, apply) or self._cancelled.is_set():
                return
            if entry is not None and self._may_publish():
                self.loaded.emit(self._generation, entry)
        except Exception as exc:  # noqa: BLE001 - worker reports all transport/cache failures
            if self._may_publish():
                self.failed.emit(self._generation, str(exc))

    def _apply_response(
        self,
        cached: ReadCacheEntry | None,
        response: ConditionalReadResult,
    ) -> ReadCacheEntry | None:
        if response.not_modified:
            return self._cache.mark_validated(self._key) if cached is not None else None
        if response.envelope is None:
            return None
        return self._cache.put(
            self._key,
            response.envelope,
            etag=response.etag,
            revision=str(
                response.envelope.get("revision")
                or response.envelope.get("snapshot_version")
                or ""
            ),
            canonical_hash=str(response.envelope.get("canonical_hash") or ""),
        )

    def _may_publish(self) -> bool:
        return not self._cancelled.is_set() and self._guard.is_current(self._generation)


class FlowProjectionReadWorker(QThread):
    """Run the complete B5a projection loader without blocking the Qt thread."""

    loaded = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        load: LoadProjection,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._generation = int(generation)
        self._guard = guard
        self._load = load
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            result = self._load()
            if self._may_publish():
                self.loaded.emit(self._generation, result)
        except Exception as exc:  # noqa: BLE001 - worker exposes loader failures to the UI
            if self._may_publish():
                self.failed.emit(self._generation, exc)

    def _may_publish(self) -> bool:
        return not self._cancelled.is_set() and self._guard.is_current(self._generation)


class AnalysisProjectionReadWorker(FlowProjectionReadWorker):
    """Run one complete B5c analysis projection load off the Qt event loop."""


class ProjectMappingReadWorker(QThread):
    """Load one exact mapping snapshot while preserving structured failures."""

    loaded = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        load: LoadProjection,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._generation = int(generation)
        self._guard = guard
        self._load = load
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if not self._may_publish():
            return
        try:
            result = self._load()
        except Exception as exc:  # noqa: BLE001 - preserve auth/conflict identity
            if self._may_publish():
                self.failed.emit(self._generation, exc)
            return
        if self._may_publish():
            self.loaded.emit(self._generation, result)

    def _may_publish(self) -> bool:
        return not self._cancelled.is_set() and self._guard.is_current(self._generation)


class ProjectMappingMutationWorker(QThread):
    """Run one project-mapping mutation batch behind a guarded Qt boundary."""

    completed = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        operation: RunMutation,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._generation = int(generation)
        self._guard = guard
        self._operation = operation
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if not self._may_publish():
            return
        try:
            result = self._operation()
        except Exception as exc:  # noqa: BLE001 - UI must surface authority failures
            if self._may_publish():
                self.failed.emit(self._generation, exc)
            return
        if self._may_publish():
            self.completed.emit(self._generation, result)

    def _may_publish(self) -> bool:
        return not self._cancelled.is_set() and self._guard.is_current(self._generation)

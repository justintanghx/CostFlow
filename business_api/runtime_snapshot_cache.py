"""Bounded, shared construction of exact-revision desktop snapshots."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from .cache_memory import retained_payload_bytes
from .read_models import ReadModelUnavailable

MaterializedSnapshot = tuple[dict[str, Any], str, str, str]


class RuntimeSnapshotCache:
    def __init__(
        self,
        *,
        max_bytes: int = 128 * 1024 * 1024,
        max_entries: int = 16,
        max_constructions: int = 2,
        max_pending: int = 16,
        wait_seconds: float = 30.0,
    ) -> None:
        self._max_bytes = max(1, int(max_bytes))
        self._max_entries = max(1, int(max_entries))
        self._bytes = 0
        self._entries: OrderedDict[tuple, tuple[MaterializedSnapshot, int]] = OrderedDict()
        self._pending: dict[tuple, asyncio.Task[MaterializedSnapshot]] = {}
        self._max_pending = max(1, int(max_pending))
        self._slots = asyncio.Semaphore(max(1, int(max_constructions)))
        self._wait_seconds = max(0.01, float(wait_seconds))

    async def get_or_load(
        self,
        key: tuple,
        loader: Callable[[], Awaitable[MaterializedSnapshot]],
    ) -> MaterializedSnapshot:
        cached = self._entries.get(key)
        if cached is not None:
            self._entries.move_to_end(key)
            return cached[0]
        pending = self._pending.get(key)
        if pending is None:
            if len(self._pending) >= self._max_pending:
                raise ReadModelUnavailable("snapshot request capacity is busy; retry")
            pending = asyncio.create_task(self._load(key, loader))
            self._pending[key] = pending
            pending.add_done_callback(self._finished)
        # One disconnected reader must not cancel construction shared by others.
        return await asyncio.shield(pending)

    @staticmethod
    def _finished(task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()  # Observe errors even if every waiting reader left.

    async def _load(
        self,
        key: tuple,
        loader: Callable[[], Awaitable[MaterializedSnapshot]],
    ) -> MaterializedSnapshot:
        acquired = False
        try:
            try:
                await asyncio.wait_for(self._slots.acquire(), timeout=self._wait_seconds)
                acquired = True
            except TimeoutError as exc:
                raise ReadModelUnavailable("snapshot construction is busy; retry") from exc
            loaded = await loader()
            size = retained_payload_bytes(loaded, ceiling=self._max_bytes)
            if size <= self._max_bytes:
                self._entries[key] = (loaded, size)
                self._bytes += size
                while len(self._entries) > self._max_entries or self._bytes > self._max_bytes:
                    _old_key, (_old_payload, old_size) = self._entries.popitem(last=False)
                    self._bytes -= old_size
            return loaded
        finally:
            self._pending.pop(key, None)
            if acquired:
                self._slots.release()

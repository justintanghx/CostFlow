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
        max_constructions: int = 1,
        max_pending: int = 16,
        wait_seconds: float = 30.0,
        max_manifest_bytes: int = 2 * 1024 * 1024,
        max_manifests: int = 128,
    ) -> None:
        self._max_bytes = max(1, int(max_bytes))
        self._max_entries = max(1, int(max_entries))
        self._bytes = 0
        self._entries: OrderedDict[tuple, tuple[MaterializedSnapshot, int]] = OrderedDict()
        self._pending: dict[tuple, asyncio.Task[MaterializedSnapshot]] = {}
        self._max_pending = max(1, int(max_pending))
        self._slots = asyncio.Semaphore(max(1, int(max_constructions)))
        self._wait_seconds = max(0.01, float(wait_seconds))
        self._max_manifest_bytes = max(1, int(max_manifest_bytes))
        self._max_manifests = max(1, int(max_manifests))
        self._manifest_bytes = 0
        self._manifests: OrderedDict[tuple, tuple[MaterializedSnapshot, int]] = OrderedDict()

    def peek(self, key: tuple) -> MaterializedSnapshot | None:
        """Read an already retained exact identity without bypassing cache bounds."""
        entry = self._entries.get(key)
        return entry[0] if entry is not None else None

    def peek_parts(self, identity: tuple, root: str) -> MaterializedSnapshot | None:
        # Continuations already name the immutable bytes. Look only among this
        # reader's retained indexes; eviction releases both index and lookup.
        for key, (snapshot, _) in self._entries.items():
            if key[0] == identity and snapshot[0].get("root") == root:
                return snapshot
        return None

    async def get_manifest_or_load(
        self,
        key: tuple,
        loader: Callable[[], Awaitable[MaterializedSnapshot]],
    ) -> MaterializedSnapshot:
        """Keep small exact-hash manifests after their large payload is evicted.

        A desktop with the matching local data only needs this metadata. Its
        version check must not reconstruct that table to satisfy the hash check.
        Missing generations still join the existing bounded snapshot build.
        """
        cached = self._manifests.get(key)
        if cached is not None:
            self._manifests.move_to_end(key)
            return cached[0]
        return self._manifest(await self.get_or_load(key, loader))

    @staticmethod
    def _manifest(snapshot: MaterializedSnapshot) -> MaterializedSnapshot:
        payload, content_hash, revision, generated_at = snapshot
        presentation = payload.get("presentation") or {}
        metadata = presentation.get("metadata") or {}
        summary = {key: payload[key] for key in (
            "state", "presentation_contract_version", "missing_requirements",
            "total_count", "paging", "projection_revision", "generated_at",
        ) if key in payload}
        summary["presentation"] = {"metadata": {"authoritative_footer": metadata.get("authoritative_footer") or {}}}
        return summary, content_hash, revision, generated_at

    def _retain_manifest(self, key: tuple, snapshot: MaterializedSnapshot) -> None:
        if snapshot[0].get("state") not in {"ready", "verified_empty"}:
            return
        manifest = self._manifest(snapshot)
        size = retained_payload_bytes(manifest, ceiling=self._max_manifest_bytes)
        if size > self._max_manifest_bytes:
            return
        previous = self._manifests.pop(key, None)
        if previous is not None:
            self._manifest_bytes -= previous[1]
        self._manifests[key] = manifest, size
        self._manifest_bytes += size
        while len(self._manifests) > self._max_manifests or self._manifest_bytes > self._max_manifest_bytes:
            _old_key, (_old_manifest, old_size) = self._manifests.popitem(last=False)
            self._manifest_bytes -= old_size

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
            self._retain_manifest(key, loaded)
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

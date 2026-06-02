"""Lightweight in-process cache for grid row payloads keyed by view revision."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Hashable, Tuple


class ViewSessionCache:
    def __init__(self, *, max_entries: int = 32):
        self._max_entries = max(4, int(max_entries))
        self._lock = threading.RLock()
        self._entries: Dict[Hashable, Tuple[str, Any, float]] = {}

    def get(self, key: Hashable, revision: str, builder) -> Any:
        with self._lock:
            hit = self._entries.get(key)
            if hit and hit[0] == revision:
                return hit[1]
        value = builder()
        with self._lock:
            self._entries[key] = (revision, value, time.time())
            self._trim()
        return value

    def invalidate(self, key: Hashable | None = None) -> None:
        with self._lock:
            if key is None:
                self._entries.clear()
            else:
                self._entries.pop(key, None)

    def _trim(self) -> None:
        if len(self._entries) <= self._max_entries:
            return
        ordered = sorted(self._entries.items(), key=lambda item: item[1][2])
        for stale_key, _ in ordered[: len(self._entries) - self._max_entries]:
            self._entries.pop(stale_key, None)

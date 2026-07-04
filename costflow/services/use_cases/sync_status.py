"""Sync status summary use case."""

from __future__ import annotations

import time

from ..ports import SyncStatusReadPort
from .base import UseCaseResult


def _emit_perf(label: str, *, start: float, **fields: object) -> None:
    try:
        from .. import perf_log

        perf_log.emit(label, (time.perf_counter() - start) * 1000.0, **fields)
    except Exception:
        pass


class SyncStatusUseCase:
    def __init__(self, *, sync_status: SyncStatusReadPort):
        self.sync_status = sync_status

    def load(self) -> UseCaseResult:
        start = time.perf_counter()
        try:
            snapshot = self.sync_status.get_sync_status()
            return UseCaseResult(
                ok=True,
                message="",
                changed=False,
                refresh_hint="status_only",
                diagnostics={
                    "pending_count": snapshot.pending_count,
                    "dead_count": snapshot.dead_count,
                    "conflict_count": snapshot.conflict_count,
                },
            )
        finally:
            _emit_perf("sync.status.total", start=start)

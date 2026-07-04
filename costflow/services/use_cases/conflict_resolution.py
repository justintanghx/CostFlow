"""Conflict resolution use case."""

from __future__ import annotations

import time

from ..ports import ConflictEntry, ConflictMutationPort
from .base import UseCaseResult


def _emit_perf(label: str, *, start: float, **fields: object) -> None:
    try:
        from .. import perf_log

        perf_log.emit(label, (time.perf_counter() - start) * 1000.0, **fields)
    except Exception:
        pass


class ConflictResolutionUseCase:
    def __init__(self, *, conflicts: ConflictMutationPort):
        self.conflicts = conflicts

    def adopt_cloud(self, conflict: ConflictEntry, *, resolved_by: str) -> UseCaseResult:
        start = time.perf_counter()
        try:
            self.conflicts.adopt_cloud(conflict, resolved_by=resolved_by)
            return UseCaseResult(
                ok=True,
                message="",
                changed=True,
                refresh_hint="status_only",
                diagnostics={"conflict_id": conflict.conflict_id, "resolution": "adopt_cloud"},
            )
        finally:
            _emit_perf(
                "use_case.conflict_resolution.total",
                start=start,
                action="adopt_cloud",
                conflict_id=conflict.conflict_id,
            )

    def force_local_over_cloud(
        self,
        conflict: ConflictEntry,
        *,
        resolved_by: str,
    ) -> UseCaseResult:
        start = time.perf_counter()
        try:
            ok = self.conflicts.force_local_over_cloud(conflict, resolved_by=resolved_by)
            return UseCaseResult(
                ok=ok,
                message="" if ok else "Unable to queue an explicit overwrite for this conflict.",
                changed=ok,
                refresh_hint="status_only",
                diagnostics={"conflict_id": conflict.conflict_id, "resolution": "force_local"},
            )
        finally:
            _emit_perf(
                "use_case.conflict_resolution.total",
                start=start,
                action="force_local_over_cloud",
                conflict_id=conflict.conflict_id,
            )

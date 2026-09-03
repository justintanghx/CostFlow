from __future__ import annotations

from types import SimpleNamespace

from costflow.services.cloud_view_authority import SnapshotValidationError
from costflow.workers.cloud_runtime_worker import CloudFlowPrefetchWorker


def _snapshot(*, rows, page_cursor: str, next_cursor: str, has_more: bool):
    return SimpleNamespace(
        state="ready",
        missing_requirements=(),
        rows=tuple(rows),
        page_cursor=page_cursor,
        next_cursor=next_cursor,
        has_more=has_more,
        revision="flow-r1",
        projection_revision="projection-r1",
        event_sequence=7,
        preferences_revision="prefs-r1",
        presentation_contract_version="v1",
        total_count=3,
        base_total_count=3,
        logical_hash="logical-r1",
        base_logical_hash="logical-r1",
        query_hash="",
        full_content_hash="full-r1",
        result_content_hash="full-r1",
    )


class _CurrentState:
    @staticmethod
    def is_current(_scope, _generation: int) -> bool:
        return True


def test_flow_prefetch_rejects_a_repeated_cursor_without_looping(monkeypatch) -> None:
    base = _snapshot(
        rows=({"row_key": "row-1"},),
        page_cursor="",
        next_cursor="cursor-2",
        has_more=True,
    )
    repeated = _snapshot(
        rows=({"row_key": "row-2"},),
        page_cursor="cursor-2",
        next_cursor="cursor-2",
        has_more=True,
    )

    class _Runtime:
        calls = 0

        def load_authoritative_page(self, _scope, **_kwargs):
            self.calls += 1
            return repeated

        @staticmethod
        def load_cached_complete_snapshot(_scope):
            raise AssertionError("a cyclic cursor chain must never be activated")

    runtime = _Runtime()
    monkeypatch.setattr(
        "costflow.services.cloud_view_authority.validate_view_snapshot",
        lambda envelope, *, expected_scope: envelope,
    )
    worker = CloudFlowPrefetchWorker(
        state=_CurrentState(),
        runtime=runtime,
        scope=SimpleNamespace(view_key="flow"),
        generation=1,
        base_snapshot=base,
    )
    failures = []
    worker.failed.connect(lambda _generation, _scope, error: failures.append(error))

    worker.run()

    assert runtime.calls == 1
    assert len(failures) == 1
    assert isinstance(failures[0], SnapshotValidationError)
    assert "cursor did not advance" in str(failures[0])


def test_flow_prefetch_rejects_an_empty_continuation_page(monkeypatch) -> None:
    base = _snapshot(
        rows=({"row_key": "row-1"},),
        page_cursor="",
        next_cursor="cursor-2",
        has_more=True,
    )
    empty = _snapshot(
        rows=(),
        page_cursor="cursor-2",
        next_cursor="cursor-3",
        has_more=True,
    )

    class _Runtime:
        calls = 0
        complete_calls = 0

        def load_authoritative_page(self, _scope, **_kwargs):
            self.calls += 1
            return empty

        def load_cached_complete_snapshot(self, _scope):
            self.complete_calls += 1
            return None

    runtime = _Runtime()
    monkeypatch.setattr(
        "costflow.services.cloud_view_authority.validate_view_snapshot",
        lambda envelope, *, expected_scope: envelope,
    )
    worker = CloudFlowPrefetchWorker(
        state=_CurrentState(),
        runtime=runtime,
        scope=SimpleNamespace(view_key="flow"),
        generation=1,
        base_snapshot=base,
    )
    failures = []
    worker.failed.connect(lambda _generation, _scope, error: failures.append(error))

    worker.run()

    assert runtime.calls == 1
    assert runtime.complete_calls == 0
    assert len(failures) == 1
    assert isinstance(failures[0], SnapshotValidationError)
    assert "continuation page is empty" in str(failures[0])

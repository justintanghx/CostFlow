from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

import pytest

from business_api.analysis_projections import RevisionBoundAnalysisRowsCache
from business_api.read_models import ReadModelUnavailable


def test_concurrent_readers_share_one_revision_load() -> None:
    cache = RevisionBoundAnalysisRowsCache()
    ready = Barrier(4)
    release = Event()
    entered = Event()
    lock = Lock()
    calls = 0

    def load():
        nonlocal calls
        with lock:
            calls += 1
        entered.set()
        assert release.wait(2)
        return [{"row_id": "leaf-1", "amount": "2000.00"}]

    def read():
        ready.wait(2)
        return cache.get_or_load(("org", "project", "view", "revision"), load)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(read) for _ in range(4)]
        assert entered.wait(2)
        # Wait until all submitted readers have started their calls. The short
        # bound leaves the owner blocked, exposing duplicate constructions.
        release.wait(0.1)
        release.set()
        results = [future.result(timeout=2) for future in futures]
    assert calls == 1
    assert all(result is results[0] for result in results)


def test_large_nested_rows_are_not_retained_by_row_count_alone() -> None:
    cache = RevisionBoundAnalysisRowsCache(max_bytes=1024)
    calls = 0

    def load():
        nonlocal calls
        calls += 1
        return [{"row_id": "large", "values": {"text": "x" * 2048}}]

    key = ("org", "project", "view", "revision")
    assert cache.get_or_load(key, load)[0]["row_id"] == "large"
    cache.get_or_load(key, load)
    assert calls == 2


def test_generation_changes_cannot_grow_pending_work_without_bound():
    cache = RevisionBoundAnalysisRowsCache(max_pending=1)
    entered, release = Event(), Event()
    key = ("org", "project", "view", "revision")

    def load():
        entered.set()
        assert release.wait(2)
        return [{"row_id": "old"}]

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(cache.get_or_load, key, load)
        assert entered.wait(2)
        with pytest.raises(ReadModelUnavailable, match="capacity"):
            cache.get_or_load(("org", "other", "view", "revision"), load)
        # Clearing cached content cannot create an unbounded second generation
        # of waiting constructors while the earlier one still holds resources.
        cache.clear()
        with pytest.raises(ReadModelUnavailable, match="capacity"):
            cache.get_or_load(key, load)
        release.set()
        assert first.result(timeout=2)[0]["row_id"] == "old"
    assert cache.get_or_load(key, lambda: [{"row_id": "new"}])[0]["row_id"] == "new"


def test_failed_loader_can_be_retried_and_clear_fences_pending_publication() -> None:
    cache = RevisionBoundAnalysisRowsCache()
    key = ("org", "project", "view", "revision")

    def fail():
        raise ValueError("unavailable")

    with pytest.raises(ValueError, match="unavailable"):
        cache.get_or_load(key, fail)

    def clear_while_loading():
        cache.clear()
        return [{"row_id": "old"}]

    assert cache.get_or_load(key, clear_while_loading)[0]["row_id"] == "old"
    assert cache.get_or_load(key, lambda: [{"row_id": "new"}])[0]["row_id"] == "new"

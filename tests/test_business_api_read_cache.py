from __future__ import annotations

import sqlite3
import threading
import time

from PyQt6.QtCore import QTimer

from costflow.services.business_api_client import ConditionalReadResult
from costflow.services.business_api_read_cache import BusinessApiReadCache, ReadCacheKey
from costflow.workers.business_api_read_worker import BusinessApiReadWorker, ReadGenerationGuard


class _TestProtector:
    def protect(self, plaintext: bytes) -> bytes:
        return b"protected:" + plaintext[::-1]

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not ciphertext.startswith(b"protected:"):
            raise ValueError("invalid protected cache payload")
        return ciphertext.removeprefix(b"protected:")[::-1]


def _cache(tmp_path, *, ttl_seconds: float = 60, capacity_bytes: int = 1024 * 1024):
    return BusinessApiReadCache(
        tmp_path / "read-cache.sqlite",
        protector=_TestProtector(),
        ttl_seconds=ttl_seconds,
        capacity_bytes=capacity_bytes,
    )


def _key(*, scope: str = "alpha") -> ReadCacheKey:
    return ReadCacheKey(
        account_id="account-1",
        org_id="org-1",
        read_model="cost-summary",
        scope={"project": scope},
        filters={"status": "active"},
        page={"cursor": "cursor-1"},
        schema_version="v1",
    )


def _envelope(value: str) -> dict:
    return {"snapshot_version": f"revision-{value}", "payload": {"secret": value}}


def test_read_cache_cold_hot_stale_and_plaintext_is_not_stored(tmp_path) -> None:
    cache = _cache(tmp_path, ttl_seconds=10)
    key = _key()

    assert cache.get(key, now=100) is None
    written = cache.put(key, _envelope("plain-source-payload"), etag="etag-1", now=100)
    hot = cache.get(key, now=105)
    stale = cache.get(key, now=111)

    assert written.revision == "revision-plain-source-payload"
    assert hot is not None and hot.state == "current" and hot.etag == "etag-1"
    assert stale is not None and stale.state == "stale"
    assert b"plain-source-payload" not in (tmp_path / "read-cache.sqlite").read_bytes()


def test_read_cache_deletes_corrupt_payload_and_clears_by_logout_account(tmp_path) -> None:
    cache = _cache(tmp_path)
    key = _key()
    cache.put(key, _envelope("keep"), now=100)
    with sqlite3.connect(cache.path) as conn:
        conn.execute("UPDATE read_cache SET payload=?", (b"tampered",))

    assert cache.get(key, now=101) is None
    assert cache.count() == 0

    cache.put(key, _envelope("logout"), now=102)
    cache.put(_key(scope="beta"), _envelope("logout-2"), now=102)

    assert cache.clear_account("account-1") == 2
    assert cache.count() == 0


def test_read_cache_evicts_oldest_payload_when_capacity_is_exceeded(tmp_path) -> None:
    first = _key(scope="first")
    second = _key(scope="second")
    measured = _cache(tmp_path / "measure")
    measured.put(first, _envelope("first-" + "x" * 600), now=100)
    measured.put(second, _envelope("second-" + "y" * 600), now=101)
    with sqlite3.connect(measured.path) as conn:
        entry_sizes = [int(row[0]) for row in conn.execute("SELECT byte_size FROM read_cache")]
    cache = _cache(tmp_path / "bounded", capacity_bytes=sum(entry_sizes) - 1)
    cache.put(first, _envelope("first-" + "x" * 600), now=100)
    cache.put(second, _envelope("second-" + "y" * 600), now=101)

    assert cache.get(first, now=102) is None
    assert cache.get(second, now=102) is not None


def _wait_until(qapp, predicate, timeout: float = 2) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def test_read_worker_discards_old_generation_before_cache_or_ui_write(qapp, tmp_path) -> None:
    cache = _cache(tmp_path)
    guard = ReadGenerationGuard()
    slow_started = threading.Event()
    release_slow = threading.Event()
    emitted: list[tuple[int, str]] = []

    def slow_fetch(_etag: str) -> ConditionalReadResult:
        slow_started.set()
        release_slow.wait(1)
        return ConditionalReadResult(_envelope("old"), 200, "old-etag", False)

    first_generation = guard.begin()
    first_worker = BusinessApiReadWorker(
        cache=cache,
        key=_key(scope="old"),
        generation=first_generation,
        guard=guard,
        fetch=slow_fetch,
    )
    first_worker.loaded.connect(
        lambda generation, entry: emitted.append((generation, entry.envelope["payload"]["secret"]))
    )
    first_worker.start()
    assert _wait_until(qapp, slow_started.is_set)

    second_generation = guard.begin()
    second_worker = BusinessApiReadWorker(
        cache=cache,
        key=_key(scope="new"),
        generation=second_generation,
        guard=guard,
        fetch=lambda _etag: ConditionalReadResult(_envelope("new"), 200, "new-etag", False),
    )
    second_worker.loaded.connect(
        lambda generation, entry: emitted.append((generation, entry.envelope["payload"]["secret"]))
    )
    second_worker.start()
    assert _wait_until(qapp, lambda: emitted == [(second_generation, "new")])
    release_slow.set()
    assert _wait_until(qapp, lambda: not first_worker.isRunning() and not second_worker.isRunning())

    assert emitted == [(second_generation, "new")]
    assert cache.get(_key(scope="old")) is None
    assert cache.get(_key(scope="new")) is not None


def test_read_worker_304_revalidates_a_stale_cached_snapshot(qapp, tmp_path) -> None:
    cache = _cache(tmp_path, ttl_seconds=0)
    key = _key()
    cache.put(key, _envelope("cached"), etag="etag-cached", now=1)
    guard = ReadGenerationGuard()
    loaded = []
    requested_etags = []
    worker = BusinessApiReadWorker(
        cache=cache,
        key=key,
        generation=guard.begin(),
        guard=guard,
        fetch=lambda etag: (
            requested_etags.append(etag)
            or ConditionalReadResult(None, 304, "etag-cached", True)
        ),
    )
    worker.loaded.connect(lambda generation, entry: loaded.append((generation, entry)))
    worker.start()

    assert _wait_until(qapp, lambda: bool(loaded) and not worker.isRunning())
    assert requested_etags == ["etag-cached"]
    assert loaded[0][1].state == "current"


def test_read_worker_does_not_block_qt_event_loop(qapp, tmp_path) -> None:
    cache = _cache(tmp_path)
    guard = ReadGenerationGuard()
    started = threading.Event()
    release = threading.Event()
    event_loop_tick = []

    def slow_fetch(_etag: str) -> ConditionalReadResult:
        started.set()
        release.wait(1)
        return ConditionalReadResult(_envelope("late"), 200, "etag", False)

    worker = BusinessApiReadWorker(
        cache=cache,
        key=_key(),
        generation=guard.begin(),
        guard=guard,
        fetch=slow_fetch,
    )
    QTimer.singleShot(10, lambda: event_loop_tick.append(True))
    worker.start()

    assert _wait_until(qapp, started.is_set)
    assert _wait_until(qapp, lambda: bool(event_loop_tick))
    release.set()
    assert _wait_until(qapp, lambda: not worker.isRunning())

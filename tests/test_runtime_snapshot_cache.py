import asyncio

import pytest

from business_api.read_models import ReadModelUnavailable
from business_api.runtime_snapshot_cache import RuntimeSnapshotCache


def test_cancelled_reader_does_not_cancel_other_readers_shared_construction() -> None:
    async def scenario():
        cache = RuntimeSnapshotCache()
        entered, release = asyncio.Event(), asyncio.Event()
        calls = 0

        async def load():
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return ({"rows": [{"id": "leaf"}]}, "hash", "revision", "time")

        first = asyncio.create_task(cache.get_or_load(("org", "p1", "r1"), load))
        await entered.wait()
        second = asyncio.create_task(cache.get_or_load(("org", "p1", "r1"), load))
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        result = await second
        assert calls == 1
        assert await cache.get_or_load(("org", "p1", "r1"), load) is result
        await cache.get_or_load(("org", "p2", "r1"), load)
        assert calls == 2

    asyncio.run(scenario())


def test_overload_rejects_new_scope_but_keeps_shared_read_and_releases_capacity():
    async def scenario():
        cache = RuntimeSnapshotCache(max_pending=1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def load():
            entered.set()
            await release.wait()
            return ({"rows": []}, "hash", "revision", "time")

        first = asyncio.create_task(cache.get_or_load(("p1",), load))
        await entered.wait()
        with pytest.raises(ReadModelUnavailable, match="capacity"):
            await cache.get_or_load(("p2",), load)
        shared = asyncio.create_task(cache.get_or_load(("p1",), load))
        release.set()
        assert await first is await shared
        assert await cache.get_or_load(("p2",), load)

    asyncio.run(scenario())


def test_payload_budget_and_failed_load_allow_later_retry() -> None:
    async def scenario():
        cache = RuntimeSnapshotCache(max_bytes=1024)
        calls = 0

        async def load():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("not ready")
            return ({"large": "x" * 2048}, "hash", "revision", "time")

        with pytest.raises(ValueError, match="not ready"):
            await cache.get_or_load(("org", "r1"), load)
        for _ in range(2):
            assert (await cache.get_or_load(("org", "r1"), load))[0]["large"]
        assert calls == 3

    asyncio.run(scenario())


def test_different_scopes_have_bounded_construction_concurrency() -> None:
    async def scenario():
        cache = RuntimeSnapshotCache(max_constructions=2)
        active = maximum = 0

        async def load():
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.01)
            active -= 1
            return ({"rows": []}, "hash", "revision", "time")

        await asyncio.gather(*(cache.get_or_load(("org", project), load) for project in range(8)))
        assert maximum == 2

    asyncio.run(scenario())


def test_user_preferences_share_one_business_payload_without_leaking_between_users(monkeypatch):
    import business_api.app as app
    from business_api.models import UserContext
    from costflow.services.cloud_runtime import (
        canonical_preferences_hash,
        canonical_snapshot_content_hash,
    )

    async def scenario():
        cache = RuntimeSnapshotCache()
        calls = []
        widths = {"alice": 150, "bob": 220}
        class Provider:
            def user_column_preferences(self, *, user_id, view_key):
                return {"preferences": {"width": widths[user_id]}, "revision": widths[user_id]}
        provider = Provider()
        async def build(*args, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0)
            return {"rows": [{"row_key": "row", "values": {}}], "projection_revision": "published-1",
                    "preferences": {"preferences": {}, "revision": 0}}
        monkeypatch.setattr(app, "_runtime_complete_snapshot_payload", build)
        async def fetch(user_id, **kwargs):
            return await app._runtime_materialized_snapshot(cache, provider, view_key="supplier", scope_key="p1",
                user=UserContext(user_id=user_id, role="editor", project_ids=["p1"]), event_sequence=42, **kwargs)
        alice, bob = await asyncio.gather(fetch("alice"), fetch("bob"))
        assert len(calls) == 1 and calls[0]["preferences"] == {}
        assert alice[0]["rows"] is bob[0]["rows"]
        assert alice[1] == bob[1] == canonical_snapshot_content_hash(alice[0])
        assert alice[0]["preferences"]["preferences"]["width"] == 150
        assert bob[0]["preferences"]["preferences"]["width"] == 220
        widths["alice"] = 180
        latest = await fetch("alice")
        assert latest[0]["preferences"]["preferences"]["width"] == 180 and len(calls) == 1
        assert latest[0]["preferences"]["content_hash"] == canonical_preferences_hash(latest[0]["preferences"])
        assert bob[0]["preferences"]["preferences"]["width"] == 220
        def forbid_preferences(**kwargs):
            raise AssertionError("a shared manifest must not load personal preferences")
        monkeypatch.setattr(provider, "user_column_preferences", forbid_preferences)
        manifest = await fetch("alice", include_preferences=False)
        assert manifest[0]["preferences"]["preferences"] == {} and manifest[1] == alice[1]
        assert len(cache._entries) == 1
    asyncio.run(scenario())

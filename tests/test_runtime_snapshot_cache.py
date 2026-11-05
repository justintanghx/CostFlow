import asyncio

import pytest

from business_api.read_models import ReadModelUnavailable
from business_api.runtime_query_transfers import RuntimeTransferPending
from business_api.runtime_snapshot_cache import RuntimeSnapshotCache


def test_slow_manifest_reports_pending_then_reuses_the_same_exact_build():
    async def scenario():
        cache = RuntimeSnapshotCache()
        release = asyncio.Event()
        calls = 0

        async def load():
            nonlocal calls
            calls += 1
            await release.wait()
            return ({"state": "ready", "total_count": 1, "rows": [{"id": "leaf"}]},
                    "verified-hash", "verified-revision", "time")

        for _ in range(2):
            with pytest.raises(RuntimeTransferPending) as pending:
                await asyncio.wait_for(cache.get_manifest_or_load(("flow",), load,
                                                                 wait_seconds=0.01), timeout=0.2)
            assert pending.value.code == "runtime_transfer_pending"
            assert ("flow",) not in cache._manifests
        assert calls == 1
        release.set()
        ready = await cache.get_manifest_or_load(("flow",), load, wait_seconds=0.1)
        assert ready[0]["state"] == "ready"
        assert ready[1:3] == ("verified-hash", "verified-revision")
        assert calls == 1 and "rows" not in ready[0]
        assert (await cache.get_or_load(("flow",), load))[0]["rows"] == [{"id": "leaf"}]

    asyncio.run(scenario())


def test_manifest_deadline_does_not_disguise_a_loader_timeout():
    async def scenario():
        async def load():
            raise TimeoutError("actual source timeout")
        with pytest.raises(TimeoutError, match="actual source timeout"):
            await RuntimeSnapshotCache().get_manifest_or_load(("flow",), load, wait_seconds=0.1)
    asyncio.run(scenario())


def test_only_complete_flow_manifest_uses_a_bounded_construction_wait():
    import business_api.app as app
    from business_api.models import UserContext

    async def scenario():
        calls = []
        class Cache:
            async def get_manifest_or_load(self, key, loader, **kwargs):
                calls.append(("manifest", kwargs))
                return ({"state": "ready"}, "hash", "revision", "time")
            async def get_or_load(self, key, loader):
                calls.append(("body", {}))
                return ({"state": "ready"}, "hash", "revision", "time")
        class Provider:
            pass
        for view, bundle in (("flow", True), ("cost_summary", False)):
            await app._runtime_materialized_snapshot(Cache(), Provider(), view_key=view,
                scope_key="__org__", user=UserContext(user_id="reader"), event_sequence=0,
                include_preferences=False, complete_flow=bundle, flow_bundle=bundle)
        assert calls == [("manifest", {"wait_seconds": 2.0}), ("manifest", {})]

    asyncio.run(scenario())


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


def test_manifest_survives_payload_eviction_without_retaining_rows_or_rebuilding():
    async def scenario():
        cache = RuntimeSnapshotCache(max_entries=1, max_manifests=2)
        calls = []
        async def load(key):
            calls.append(key)
            return ({"rows": [{"data": "x" * 10000}], "state": "ready", "total_count": 1,
                     "presentation": {"widget_payload": {"large": "y" * 10000},
                                      "metadata": {"authoritative_footer": {"flow_count": 17}}}},
                    f"hash-{key}", f"revision-{key}", "time")
        for key in ("a", "b"):
            await cache.get_or_load((key,), lambda key=key: load(key))
        assert ("a",) not in cache._entries
        manifest = await cache.get_manifest_or_load(("a",), lambda: load("a"))
        assert calls == ["a", "b"] and manifest[1:3] == ("hash-a", "revision-a")
        assert "rows" not in manifest[0] and "widget_payload" not in manifest[0]["presentation"]
        assert manifest[0]["presentation"]["metadata"]["authoritative_footer"] == {"flow_count": 17}
        await cache.get_or_load(("c",), lambda: load("c"))
        assert ("b",) not in cache._manifests and len(cache._manifests) == 2
        # The actual data endpoint still reloads evicted data; metadata is never
        # mistaken for a complete snapshot. Replacing its manifest keeps bounds.
        assert (await cache.get_or_load(("a",), lambda: load("a")))[0]["rows"]
        assert calls == ["a", "b", "c", "a"]
        assert cache._manifest_bytes == sum(size for _, size in cache._manifests.values())
    asyncio.run(scenario())


def test_manifest_budget_does_not_keep_incomplete_or_oversized_metadata():
    async def scenario():
        cache = RuntimeSnapshotCache(max_manifest_bytes=2048, max_bytes=1)
        for state in ("incomplete", "building", "failed", "ready"):
            async def load(state=state):
                return ({"state": state, "missing_requirements": ["x" * 4096]}, "hash", "r", "t")
            await cache.get_manifest_or_load((state,), load)
        assert not cache._manifests and cache._manifest_bytes == 0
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
        assert "preferences" not in manifest[0] and manifest[1] == alice[1]
        assert len(cache._entries) == 1
    asyncio.run(scenario())

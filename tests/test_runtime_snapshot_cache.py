import asyncio
from copy import deepcopy

import pytest

from business_api.read_models import ReadModelUnavailable
from business_api.runtime_snapshot_cache import RuntimeSnapshotCache


@pytest.mark.parametrize("record_bytes", [80, 6000])
def test_background_records_cannot_displace_a_live_flow_transfer(record_bytes):
    async def run():
        cache = RuntimeSnapshotCache(max_entries=2, max_bytes=9000)
        reader = ("snapshot-parts", "org", "alice")
        key = (reader, "preferences", "generation")

        async def flow_index():
            return {"root": "flow-root", "nodes": bytes(4000)}, "hash", "r1", ""

        async def record_index():
            return {"nodes": bytes(record_bytes)}, "record-hash", "r1", ""

        original = await cache.get_or_load(key, flow_index, use="flow_parts")
        for bucket in range(20):
            record = await cache.get_or_load(("business-record", bucket), record_index, use="background_records")
            assert len(record[0]["nodes"]) == record_bytes
        assert cache.peek_parts(reader, "flow-root") is original
        assert cache.peek_parts(("snapshot-parts", "org", "bob"), "flow-root") is None
        assert cache.peek_parts(reader, "different-root") is None
        assert len(cache._entries) <= 2 and cache._bytes <= 9000

        for project in ("p1", "p2"):
            await cache.get_or_load(("view", project), record_index)
        assert cache.peek_parts(reader, "flow-root") is None

    asyncio.run(run())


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
            assert await cache.get_or_load(("org", "r1"), load) == (
                {"large": "x" * 2048}, "hash", "revision", "time")
        assert calls == 3

    asyncio.run(scenario())


@pytest.mark.parametrize(("cache_kwargs", "expected_maximum"), [
    ({}, 1),
    ({"max_constructions": 2}, 2),
])
def test_different_scopes_have_bounded_construction_concurrency(cache_kwargs, expected_maximum) -> None:
    async def scenario():
        cache = RuntimeSnapshotCache(**cache_kwargs)
        active = maximum = 0
        expected = [({"rows": [{"id": f"{project}-a", "amount": project},
                              {"id": f"{project}-b", "amount": project + 1}], "total_count": 2},
                     f"hash-{project}", f"revision-{project}", f"time-{project}")
                    for project in range(8)]

        async def load(project):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.01)
            active -= 1
            return deepcopy(expected[project])

        results = await asyncio.gather(*(cache.get_or_load(
            ("org", project), lambda project=project: load(project)) for project in range(8)))
        assert maximum == expected_maximum
        assert results == expected

    asyncio.run(scenario())


def test_queued_construction_timeout_keeps_owner_and_allows_retry() -> None:
    async def scenario():
        cache = RuntimeSnapshotCache(max_pending=2, wait_seconds=0.02)
        entered, release = asyncio.Event(), asyncio.Event()
        expected = ({"rows": [{"id": "first"}]}, "hash-1", "revision-1", "time-1")
        retried = ({"rows": [{"id": "second"}]}, "hash-2", "revision-2", "time-2")
        queued_calls = 0

        async def load_first():
            entered.set()
            await release.wait()
            return deepcopy(expected)

        async def load_queued():
            nonlocal queued_calls
            queued_calls += 1
            return deepcopy(retried)

        first = asyncio.create_task(cache.get_or_load(("first",), load_first))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            with pytest.raises(ReadModelUnavailable, match="construction is busy"):
                await cache.get_or_load(("second",), load_queued)
            assert queued_calls == 0 and not first.done()
            release.set()
            assert await first == expected
            assert await cache.get_or_load(("second",), load_queued) == retried
            assert queued_calls == 1
        finally:
            release.set()
            await asyncio.gather(first, return_exceptions=True)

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


@pytest.mark.parametrize("wire_version", ["costflow.view_presentation.v1", "costflow.view_presentation.v4"])
def test_flow_content_scope_binds_display_derivation_for_existing_wire_versions(monkeypatch, wire_version):
    import business_api.flow_content_publication as publication

    monkeypatch.setattr(publication, "DISPLAY_DERIVATION_VERSION", "display.before", raising=False)
    scope = publication.FlowContentScope("local", "__org__", "editor", ("p1",), (), (), wire_version)
    old_identity, old_hash = scope.identity, scope.scope_hash
    monkeypatch.setattr(publication, "DISPLAY_DERIVATION_VERSION", "display.after")
    assert scope.scope_hash != old_hash
    assert {key for key in scope.identity if scope.identity[key] != old_identity.get(key)} == {"display_derivation_version"}
    assert scope.identity["presentation_contract_version"] == wire_version


@pytest.mark.parametrize("wire_version", ["costflow.view_presentation.v1", "costflow.view_presentation.v4"])
def test_server_flow_cache_rebuilds_same_generation_for_new_display(monkeypatch, wire_version):
    import business_api.app as app
    from business_api.models import UserContext

    async def scenario():
        cache = RuntimeSnapshotCache()
        calls = []
        async def build(*args, **kwargs):
            calls.append(kwargs)
            return {"rows": [{"row_key": "row", "values": {"split_basis": app.DISPLAY_DERIVATION_VERSION}}],
                "projection_revision": "published-1", "state": "ready"}
        monkeypatch.setattr(app, "_runtime_complete_snapshot_payload", build)
        async def fetch():
            return await app._runtime_materialized_snapshot(cache, object(), view_key="flow", scope_key="p1",
                user=UserContext(user_id="test", role="editor", project_ids=["p1"]), event_sequence=42,
                presentation_contract_version=wire_version)
        monkeypatch.setattr(app, "DISPLAY_DERIVATION_VERSION", "display.before", raising=False)
        first = await fetch()
        assert await fetch() == first and len(calls) == 1
        monkeypatch.setattr(app, "DISPLAY_DERIVATION_VERSION", "display.after")
        refreshed = await fetch()
        assert len(calls) == 2
        assert refreshed[1] != first[1] and refreshed[2] == first[2] == "published-1"
    asyncio.run(scenario())


def test_server_project_display_cache_rebuilds_without_republishing_facts(monkeypatch):
    import business_api.app as app
    from business_api.models import UserContext
    from costflow.services import project_fact_snapshot

    async def scenario():
        cache = RuntimeSnapshotCache()
        facts = {"schema_version": "project_facts.v3", "financial_revision": 17, "amount": 264150}
        original = deepcopy(facts)
        class Provider:
            def project_runtime_snapshot(self, **kwargs):
                return facts, "unchanged-facts-hash", "17", "time"
        calls = []
        def build(payload, *args, **kwargs):
            calls.append(kwargs)
            assert payload == original and kwargs["expected_hash"] == "unchanged-facts-hash"
            return {"rows": [{"row_key": "row", "values": {"split_basis": app.DISPLAY_DERIVATION_VERSION}}],
                "projection_revision": "17", "state": "ready", "total_count": 1}
        monkeypatch.setattr(project_fact_snapshot, "materialize_project_view", build)
        async def fetch():
            return await app._runtime_materialized_snapshot(cache, Provider(), view_key="supplier", scope_key="p1",
                user=UserContext(user_id="test", role="editor", project_ids=["p1"]), event_sequence=42)
        monkeypatch.setattr(app, "DISPLAY_DERIVATION_VERSION", "display.before", raising=False)
        first = await fetch()
        await fetch()
        assert len(calls) == 1
        monkeypatch.setattr(app, "DISPLAY_DERIVATION_VERSION", "display.after")
        refreshed = await fetch()
        assert len(calls) == 2 and facts == original
        assert refreshed[1] != first[1] and refreshed[2] == first[2] == "17"
    asyncio.run(scenario())

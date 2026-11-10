"""Regression at the same preview/revalidate seam used by CloudSnapshotWorker."""

import os
from time import perf_counter

import pytest
from test_cloud_runtime import _Adapter, _block_envelope, _Protector


@pytest.mark.parametrize("root_authority", [False, True])
def test_flow_view_revisit_reuses_one_verified_preview_after_manifest_check(
    tmp_path, monkeypatch, record_property, root_authority
):
    from costflow.services import flow_block_cache
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    row_count = 50000 if os.environ.get("COSTFLOW_MEASURE_FLOW_REVISIT_CACHE") == "1" else 400
    initial = _block_envelope(root_authority=root_authority, row_count=row_count)
    scope = initial.manifest.scope
    adapter = _Adapter([initial.manifest, initial.manifest], [initial])
    store = VerifiedSnapshotStore(tmp_path / "revisit.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=store)
    first = runtime.load_authoritative_snapshot(scope)
    reads = []
    read = flow_block_cache.read

    def measured_read(*args, **kwargs):
        started = perf_counter()
        result = read(*args, **kwargs)
        reads.append((perf_counter() - started) * 1000)
        return result

    monkeypatch.setattr(flow_block_cache, "read", measured_read)
    started = perf_counter()
    with runtime.snapshot_load_cycle():
        preview = runtime.load_last_known_snapshot(scope)
        preview_ms = (perf_counter() - started) * 1000
        # CloudAuthorityState.load requests this online revalidation whenever
        # a previously accepted view is revisited. Keep the runtime seam real;
        # these transport fixtures do not carry the full UI presentation rows.
        current = runtime.revalidate_authoritative_snapshot(scope)
    elapsed_ms = (perf_counter() - started) * 1000
    record_property("row_count", row_count)
    record_property("root_authority", root_authority)
    record_property("preview_ms", preview_ms)
    record_property("revisit_ms", elapsed_ms)
    record_property("full_block_reads", len(reads))
    record_property("block_read_ms", str(reads))
    assert len(first.payload["rows"]) == len(current.payload["rows"]) == row_count
    assert (adapter.manifest_calls, adapter.snapshot_calls) == (2, 1)
    assert not reads, "unchanged view revisit decoded FLOW buckets already retained in memory"
    assert preview.payload["rows"] is first.payload["rows"]
    assert current.payload["rows"] is preview.payload["rows"]


@pytest.mark.parametrize("root_authority", [False, True])
@pytest.mark.parametrize("change", ["same", "new", "offline"])
def test_independent_runtime_reuses_disk_only_after_online_check(tmp_path, monkeypatch, root_authority, change):
    from costflow.services import flow_block_cache
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    first = _block_envelope(root_authority=root_authority, row_count=20)
    target = (_block_envelope(root_authority=root_authority, row_count=20, revision="r2", changed=True)
              if change == "new" else first)
    scope = first.manifest.scope
    path = tmp_path / "shared.sqlite"
    first_runtime = HttpCloudRuntime(_Adapter([first.manifest], [first]),
                                    cache=VerifiedSnapshotStore(path, protector=_Protector()))
    first_runtime.load_authoritative_snapshot(scope)
    store = VerifiedSnapshotStore(path, protector=_Protector())
    adapter = _Adapter([CloudRuntimeError("offline") if change == "offline" else target.manifest], [target])
    runtime = HttpCloudRuntime(adapter, cache=store)
    reads = []
    read = flow_block_cache.read
    monkeypatch.setattr(flow_block_cache, "read", lambda *args, **kwargs: (reads.append(1), read(*args, **kwargs))[1])
    with runtime.snapshot_load_cycle():
        preview = runtime.load_last_known_snapshot(scope)
        assert runtime.peek_verified_snapshot(scope) is None
        if change == "offline":
            with pytest.raises(CloudRuntimeError, match="offline"):
                runtime.load_authoritative_snapshot(scope)
            assert runtime.peek_verified_snapshot(scope) is None
            assert len(reads) == 1 and adapter.snapshot_calls == 0
            assert store.current_manifest(scope).revision == first.manifest.revision
            return
        current = runtime.load_authoritative_snapshot(scope)
    assert len(reads) == 1
    assert current.manifest == target.manifest
    assert (current.payload["rows"] is preview.payload["rows"]) == (change == "same")
    assert (adapter.manifest_calls, adapter.snapshot_calls) == (1, int(change == "new"))
    if change == "new":
        assert current.payload["rows"][10]["values"]["split_amount"] == 35


@pytest.mark.parametrize("root_authority", [False, True])
@pytest.mark.parametrize("change", ["revision", "event-before", "event-during", "session-during", "permissions", "offline"])
def test_revisit_preview_keeps_online_and_invalidation_boundaries(
    tmp_path, monkeypatch, root_authority, change
):
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        SessionReady,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    first = _block_envelope(root_authority=root_authority, row_count=20)
    target = (_block_envelope(root_authority=root_authority, row_count=20,
                             revision="r2", changed=True)
              if change == "revision" else first)
    adapter = _Adapter([first.manifest, target.manifest], [first, target])
    store = VerifiedSnapshotStore(tmp_path / "boundaries.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=store, authorized_project_ids=("p1", "p2"))
    scope = first.manifest.scope
    runtime.load_authoritative_snapshot(scope)
    with runtime.snapshot_load_cycle():
        preview = runtime.load_last_known_snapshot(scope)
        if change == "event-before":
            runtime.invalidate_snapshot(scope)
        elif change == "permissions":
            runtime._authorized_project_ids = ("p2",)
        elif change == "offline":
            adapter.manifests[-1] = CloudRuntimeError("offline")
        elif change in {"event-during", "session-during"}:
            fetch = adapter.fetch_snapshot_manifest

            def change_while_fetching(requested):
                result = fetch(requested)
                if change == "event-during":
                    runtime.invalidate_snapshot(scope)
                else:
                    monkeypatch.setattr(adapter, "ensure_session_ready",
                                        lambda: SessionReady("u1", "s2", True))
                return result

            monkeypatch.setattr(adapter, "fetch_snapshot_manifest", change_while_fetching)
        if change in {"event-during", "session-during", "permissions", "offline"}:
            expected = CloudRuntimeError if change == "offline" else SnapshotVerificationError
            with pytest.raises(expected):
                runtime.revalidate_authoritative_snapshot(scope)
            assert runtime.peek_verified_snapshot(scope) is None
            assert not runtime.is_view_snapshot_current(first.manifest)
        else:
            current = runtime.revalidate_authoritative_snapshot(scope)
            assert current.manifest == target.manifest
            assert current.payload["rows"] is not preview.payload["rows"]
            if change == "revision":
                assert current.payload["rows"][10]["values"]["split_amount"] == 35
                assert adapter.snapshot_calls == 2

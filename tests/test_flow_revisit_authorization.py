"""Cached display preparation preserves real runtime authorization boundaries."""

import pytest

from costflow.services.cloud_runtime import (
    CloudScope,
    HttpCloudRuntime,
    SessionReady,
    SnapshotEnvelope,
    SnapshotVerificationError,
    VerifiedSnapshotStore,
)
from costflow.services.cloud_view_authority import CloudAuthorityState
from costflow.workers import cloud_runtime_worker
from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker
from tests.test_cloud_runtime import _Adapter, _manifest, _Protector
from tests.test_cloud_view_authority import _envelope

pytestmark = pytest.mark.gate_b


def _verified_runtime(tmp_path):
    scope = CloudScope("u1", "org", "project", "flow")
    payload = _envelope(scope, flow_row_count=3).payload
    payload["presentation"]["authority_evidence"]["project_row_counts"] = {"project": len(payload["rows"])}
    wire = SnapshotEnvelope(_manifest("flow:r1", payload, 7, scope=scope), payload)
    adapter = _Adapter([wire.manifest] * 4, [wire] * 4)
    runtime = HttpCloudRuntime(adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
        authorized_project_ids=("project",))
    state = CloudAuthorityState()
    generation = state.begin(scope)
    snapshot = state.load(runtime, scope, generation=generation)
    return scope, adapter, runtime, state, generation, snapshot


@pytest.mark.parametrize("prepare_enabled", [False, True], ids=["reuse-display", "prepare-display"])
@pytest.mark.parametrize("mode", ["cached_snapshot", "preview_snapshot"])
@pytest.mark.parametrize("when", ["before", "during"])
@pytest.mark.parametrize("boundary", ["user", "grants", "session", "epoch"])
def test_cached_worker_checks_real_authority_before_and_after_preparation(
    tmp_path, qapp, monkeypatch, mode, when, boundary, prepare_enabled,
):
    scope, adapter, runtime, state, generation, snapshot = _verified_runtime(tmp_path)
    monkeypatch.setattr(cloud_runtime_worker, "_mark_perf", lambda *args, **kwargs: None)
    reads = []
    original_reader = runtime.load_validated_view_snapshot

    def reader(*args, **kwargs):
        reads.append(bool(kwargs.get("last_known")))
        return original_reader(*args, **kwargs)

    monkeypatch.setattr(runtime, "load_validated_view_snapshot", reader)

    def change_boundary():
        if boundary == "user":
            monkeypatch.setattr(adapter, "ensure_session_ready", lambda: SessionReady("u2", "s2", True))
        elif boundary == "grants":
            runtime._authorized_project_ids = ()
        elif boundary == "session":
            monkeypatch.setattr(adapter, "ensure_session_ready", lambda: SessionReady("u1", "s2", True))
        else:
            runtime.invalidate_snapshot(scope)

    prepared_sessions = []

    def prepare(value, **kwargs):
        prepared_sessions.append(runtime.ensure_session_ready())
        if when == "during" and len(prepared_sessions) == 1:
            change_boundary()
        return value

    if not prepare_enabled:
        # Authorization-only reuse still checks both sides of the worker cycle.
        original_authorize = runtime.ensure_cached_view_authorized
        authorization_checks = []

        def authorize(value):
            ready = original_authorize(value)
            authorization_checks.append(ready)
            if when == "during" and len(authorization_checks) == 1:
                change_boundary()
            return ready

        monkeypatch.setattr(runtime, "ensure_cached_view_authorized", authorize)
    if when == "before":
        change_boundary()
    if when == "before" and boundary in {"user", "grants"}:
        # These are rejected by the original entry too; supplying an already
        # validated object must not bypass the same active authorization.
        with pytest.raises(SnapshotVerificationError):
            runtime.load_last_known_snapshot(scope)
    worker = CloudSnapshotWorker(state=state, runtime=runtime, scope=scope,
        generation=generation, prepare_snapshot=prepare if prepare_enabled else None, **{mode: snapshot})
    loaded, previews, failures, prepared = [], [], [], []
    worker.loaded.connect(lambda *args: loaded.append(args[2]))
    worker.last_known.connect(lambda *args: previews.append(args[2]))
    worker.failed.connect(lambda *args: failures.append(args[2]))
    worker.prepared.connect(lambda *args: prepared.append(args[3]))
    worker.run()
    if boundary in {"user", "grants"}:
        assert not loaded and not previews
        assert failures
        assert len(prepared) == int(prepare_enabled and when == "during")
    elif mode == "cached_snapshot":
        if boundary == "epoch" or when == "during":
            assert not loaded and failures
        else:
            assert loaded == [snapshot] and not failures
        assert not previews and not reads
    else:
        assert loaded and not failures
        assert False in reads, "online runtime validation must run after the preview attempt"
        if when == "during":
            assert not previews, "a cache prepared across an authority boundary cannot be published"
        elif boundary == "epoch":
            assert True in reads, "invalidated preview must use the original last-known validation entry"
        else:
            assert previews == [snapshot]


@pytest.mark.parametrize("metadata", [None, [], "invalid"])
def test_cached_authorization_rejects_malformed_metadata(tmp_path, metadata):
    _scope, _adapter, runtime, _state, _generation, snapshot = _verified_runtime(tmp_path)
    snapshot.presentation["metadata"] = metadata
    with pytest.raises(SnapshotVerificationError, match="metadata is malformed"):
        runtime.ensure_cached_view_authorized(snapshot)


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
@pytest.mark.parametrize("current_is_finished", [False, True])
def test_cached_worker_terminal_release_frees_owned_data_and_detaches(
    qapp, outcome, current_is_finished,
):
    import gc
    import weakref

    from PyQt6.QtCore import QObject

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from tests.test_cloud_view_authority import _wait_until

    class Owner(QObject, CloudAuthorityMixin):
        pass

    class Probe:
        pass

    class Runtime:
        def ensure_cached_view_authorized(self, _snapshot):
            if outcome == "failure":
                raise RuntimeError("injected cached authorization failure")
            return SessionReady("u1", "s1", True)

    owner = Owner()
    snapshot, prepared, preview, state = Probe(), Probe(), Probe(), Probe()
    runtime = Runtime()
    probes = [weakref.ref(value) for value in (snapshot, prepared, preview, state, runtime)]
    worker = CloudSnapshotWorker(state=state, runtime=runtime,
        scope=CloudScope("u1", "org", "project", "flow"), generation=1,
        cached_snapshot=snapshot, parent=owner)
    worker._prepared_rows = prepared
    worker._prepared_identity = prepared
    worker._preview_snapshot = preview
    next_worker = object()
    owner._v2_cloud_snapshot_worker = worker if current_is_finished else next_worker
    owner._v2_retain_cloud_worker(worker)
    worker_ref = weakref.ref(worker)
    del snapshot, prepared, preview, state, runtime
    if outcome == "cancel":
        worker.cancel()
    worker.start()
    assert _wait_until(qapp, lambda: not owner._v2_cloud_workers)
    assert worker._cached_only
    assert worker.parent() is None
    assert not owner.children()
    assert worker.wait(1000) and not worker.isRunning()
    assert owner._v2_cloud_snapshot_worker is (None if current_is_finished else next_worker)
    gc.collect()
    assert all(reference() is None for reference in probes)
    del worker
    qapp.processEvents()
    gc.collect()
    assert worker_ref() is None


def test_online_worker_release_only_drops_the_added_preview_reference(qapp):
    import gc
    import weakref

    from PyQt6.QtCore import QObject

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    class Owner(QObject, CloudAuthorityMixin):
        pass

    class Probe:
        pass

    owner = Owner()
    preview, state, runtime = Probe(), Probe(), Probe()
    reference = weakref.ref(preview)
    worker = CloudSnapshotWorker(state=state, runtime=runtime,
        scope=CloudScope("u1", "org", "project", "flow"), generation=1,
        preview_snapshot=preview, parent=owner)
    owner._v2_cloud_snapshot_worker = worker
    owner._v2_cloud_workers = [worker]
    del preview
    owner._v2_release_finished_cloud_worker(worker)
    gc.collect()
    assert reference() is None
    assert worker.parent() is owner
    assert owner._v2_cloud_snapshot_worker is worker
    assert worker._state is state and worker._runtime is runtime

"""User-visible last-known data during a failed refresh of an authorized view."""

import pytest

from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until


def test_transient_refresh_keeps_last_complete_project_visible_readonly(loaded_window, qapp):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="last-known-project-row")})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    previous = window._v2_cloud_snapshot

    def unavailable(_scope):
        raise TimeoutError("temporary network interruption")

    runtime.load_authoritative_snapshot = unavailable
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)

    assert window._v2_cloud_snapshot is previous
    rows = window._v2_dyn_grid.grid_model().rows()
    assert any(row.raw_cells.get("flow_detail") == "last-known-project-row" for row in rows)
    assert window._v2_cloud_publication_error
    assert not window._v2_dispatch_authoritative_mutation(object())
    assert runtime.mutations == []
    window._v2_cloud_mutation_context = {"refresh_scoped_dialog": object()}
    assert not window._v2_dispatch_authoritative_mutation(object())


@pytest.mark.parametrize("mode", list(ViewMode), ids=lambda mode: mode.value)
def test_last_known_disk_view_precedes_slow_online_read(loaded_window, qapp, mode):
    import threading

    from costflow.services.cloud_view_authority import validate_view_snapshot

    window = loaded_window
    scope = _Scope("acct", "org", "project", mode.value)
    cached = _envelope(scope, marker="saved-before-relaunch")
    entered = threading.Event()
    release = threading.Event()
    runtime = _Runtime({mode.value: cached})
    runtime.load_last_known_snapshot = lambda _scope: cached

    def blocked(_scope):
        entered.set()
        release.wait(8)
        raise TimeoutError("temporary network interruption")

    runtime.load_authoritative_snapshot = blocked
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = mode
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: entered.is_set())
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
        assert window._v2_cloud_snapshot == validate_view_snapshot(cached, expected_scope=scope)
        assert window._v2_cloud_authority_state.current(scope) is None
        assert not window._v2_dispatch_authoritative_mutation(object())
        assert runtime.mutations == []
    finally:
        release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)


def test_relaunched_runtime_reads_complete_cache_without_freshness_authority(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore
    from tests.test_cloud_runtime import (
        _Adapter,
        _envelope,
        _manifest,
        _Protector,
        _scope,
        _ui_payload,
    )

    scope = _scope()
    payload = _ui_payload([{"id": "1", "amount": "10"}])
    manifest = _manifest("r1", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    HttpCloudRuntime(_Adapter([manifest], [_envelope(manifest, payload)]), cache=store).load_authoritative_snapshot(scope)
    adapter = _Adapter([], [])
    relaunched = HttpCloudRuntime(adapter, cache=store, authorized_project_ids=("p1",))
    last_known = relaunched.load_last_known_snapshot(scope)
    assert last_known.payload == payload
    assert adapter.manifest_calls == adapter.snapshot_calls == 0
    assert relaunched.peek_verified_snapshot(scope) is None


def test_manual_refresh_keeps_verified_cache_for_a_later_relaunch(loaded_window, qapp):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_recalc_and_refresh()
    assert _wait_until(qapp, lambda: len(runtime.scopes) == 2)
    assert runtime.discarded == [], "refresh invalidates freshness, not last verified bytes"


@pytest.mark.parametrize("failure", ["account", "project", "revoked", "corrupt"])
def test_last_known_cache_does_not_bypass_identity_or_integrity(tmp_path, failure):
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        CloudRuntimeAuthError,
        HttpCloudRuntime,
        SessionReady,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )
    from tests.test_cloud_runtime import (
        _Adapter,
        _envelope,
        _manifest,
        _Protector,
        _scope,
        _ui_payload,
    )

    scope = _scope()
    payload = _ui_payload([{"id": "1", "amount": "10"}])
    manifest = _manifest("r1", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(manifest, payload))
    adapter = _Adapter([], [])
    runtime = HttpCloudRuntime(adapter, cache=store, authorized_project_ids=("p1",))
    if failure == "corrupt":
        import sqlite3

        with sqlite3.connect(tmp_path / "cache.sqlite") as conn:
            conn.execute("update verified_snapshots set payload=?", (b"not a verified envelope",))
        assert runtime.load_last_known_snapshot(scope) is None
    else:
        if failure == "account":
            scope = replace(scope, account_id="another-user")
        elif failure == "project":
            scope = replace(scope, project_id="another-project")
        else:
            adapter.ensure_session_ready = lambda: SessionReady("u1", "s1", False)
        with pytest.raises((CloudRuntimeAuthError, SnapshotVerificationError)):
            runtime.load_last_known_snapshot(scope)
    assert adapter.manifest_calls == adapter.snapshot_calls == 0

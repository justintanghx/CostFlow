"""Real worker/main-grid ownership and last-known-to-fresh installation."""

import threading

import pytest
from PyQt6.QtCore import QThread

from costflow.services.cloud_runtime import CloudScope, canonical_preferences_hash
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _wait_until
from tests.test_project_facts_runtime import _runtime

pytestmark = pytest.mark.gate_b


def test_current_grid_is_usable_while_sibling_views_prepare_then_switch_without_rebuild(
    tmp_path, loaded_window, qapp, monkeypatch,
):
    from costflow.services import project_fact_snapshot

    runtime, adapter, _, scope = _runtime(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = project_fact_snapshot.materialize_project_view
    builds = []

    def build(payload, view, **kwargs):
        builds.append((view, QThread.currentThread()))
        if view == "fee_category":
            entered.set()
            assert release.wait(5)
        return original(payload, view, **kwargs)

    monkeypatch.setattr(project_fact_snapshot, "materialize_project_view", build)
    window = loaded_window
    # This facts-only adapter does not implement the independent edit-history API.
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: entered.is_set() and window._v2_cloud_loading_scope is None)
        assert window._v2_dyn_grid.grid_model().rows()
        assert not window._v2_dyn_grid.grid_model()._business_read_only
        release.set()
        assert _wait_until(qapp, lambda: window.__dict__.get("_v2_project_preload_state", {}).get("state") == "ready")
        from costflow.services.i18n import t
        assert t("status.cloud.project_preparation.ready") in window.lbl_table_hint.text()
        assert len(builds) == 5
        assert all(thread is not qapp.thread() for _, thread in builds)
        source = window._v2_cloud_snapshot.source_manifest
        window._v2_view_mode = ViewMode.SUPPLIER
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert window._v2_cloud_snapshot.source_manifest == source
        assert len(builds) == 5
        assert adapter.manifest_calls == adapter.snapshot_calls == 1
        # A queued callback from the previous view must not replace current state or user feedback.
        window.lbl_table_hint.setText("selection total: 100")
        window._v2_on_project_preparation(-1, scope, source, {"state": "failed"})
        assert window.lbl_table_hint.text() == "selection total: 100"
    finally:
        release.set()
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.cancel()
            worker.wait(5000)


@pytest.mark.parametrize("change", ["same", "preferences", "source", "context"])
def test_facts_prepare_off_thread_and_fresh_generation_respects_installed_grid(
    tmp_path, loaded_window, qapp, monkeypatch, change,
):
    from costflow.app.controllers import cloud_authority

    runtime, adapter, _, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    runtime.invalidate_snapshot(scope)
    entered, release = threading.Event(), threading.Event()
    original_manifest = adapter.fetch_snapshot_manifest

    def online(selected):
        entered.set()
        assert release.wait(5)
        return original_manifest(selected)

    monkeypatch.setattr(adapter, "fetch_snapshot_manifest", online)
    prepare_threads = []
    original_prepare = cloud_authority._prepare_cloud_grid

    def prepare(*args, **kwargs):
        prepare_threads.append(QThread.currentThread())
        return original_prepare(*args, **kwargs)

    monkeypatch.setattr(cloud_authority, "_prepare_cloud_grid", prepare)
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    grid = window._v2_dyn_grid
    installs = []
    original_apply = grid.apply_authoritative_rows

    def apply(**kwargs):
        if kwargs.get("rows"):
            installs.append(kwargs)
        return original_apply(**kwargs)

    monkeypatch.setattr(grid, "apply_authoritative_rows", apply)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: entered.is_set() and window._v2_cloud_showing_last_known)
        assert len(installs) == 1
        assert grid.grid_model()._business_read_only
        before = tuple(grid.grid_model().rows())
        metadata = window._v2_cloud_row_metadata
        assert before and any(row.record_key for row in before)
        assert not window._v2_dispatch_authoritative_mutation(object())
        if change == "preferences":
            pref = {"view_key": "cost_code", "revision": 2, "preferences": {"hidden_keys": ["remark"]}}
            pref["content_hash"] = canonical_preferences_hash(pref)
            adapter.preferences = {"cost_code": pref}
            adapter.sequence += 1
        elif change == "source":
            adapter.bundle["source_records"][0]["flow_details"] = "new authoritative detail"
            adapter.bundle["revision"] = str(int(adapter.bundle["revision"]) + 1)
            adapter.sequence += 1
        elif change == "context":
            hidden = window._v2_hidden_keys_for_mode(ViewMode.COST_CODE) | {"remark"}
            monkeypatch.setattr(window, "_v2_hidden_keys_for_mode", lambda _mode: hidden)
        release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert not window._v2_cloud_showing_last_known
        assert not grid.grid_model()._business_read_only
        if change == "same":
            assert len(installs) == 1, "freshness alone must not reset selection/filter/scroll"
            assert all(left is right for left, right in zip(before, grid.grid_model().rows(), strict=True))
            assert window._v2_cloud_row_metadata is metadata
            assert len(prepare_threads) == 1
        else:
            assert len(installs) == 2, "new authority/preferences/context must not reuse an old installation"
            assert len(prepare_threads) == 2
            if change == "context":
                assert "remark" in installs[-1]["hidden_keys"]
            elif change == "preferences":
                assert window._v2_cloud_snapshot.preferences_revision == "2"
            else:
                assert any(row.raw_cells.get("flow_details") == "new authoritative detail"
                           for row in grid.grid_model().rows())
        assert all(thread is not qapp.thread() for thread in prepare_threads)
        assert window._v2_cloud_authority_state.current(window._v2_cloud_snapshot.scope) is not None
    finally:
        release.set()
        worker = window.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None:
            worker.cancel()
            worker.wait(5000)


def test_committed_root_uses_worker_and_reconciles_current_grid_without_download(
    tmp_path, loaded_window, qapp, monkeypatch,
):
    from dataclasses import replace
    from types import SimpleNamespace

    from PyQt6.QtTest import QSignalSpy

    from costflow.services.cloud_runtime import _scope_key
    from costflow.services.flow_row_store import thaw_flow_value
    from costflow.services.project_bucket_hash import project_bucket_index
    from costflow.services.project_fact_store import ProjectFactStore

    runtime, adapter, _, scope = _runtime(tmp_path, canonical_financial_values=True)
    adapter.bundle["bucket_manifest"] = project_bucket_index(adapter.bundle).manifest()
    window = loaded_window
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
                           and window.__dict__.get("_v2_project_preload_state", {}).get("state") == "ready")
        facts_scope = runtime._project_facts_scope(scope)
        base = runtime._memory_snapshots[_scope_key(facts_scope)]
        target = thaw_flow_value(base.payload)
        target["leaves"][0]["remark"] = "Committed display note"
        target["bucket_manifest"] = project_bucket_index(target).manifest()
        store = ProjectFactStore(target)
        # Supply an already committed generation to isolate the real worker/UI
        # handoff. PostgreSQL ACK/SSE acceptance is tested separately.
        committed = replace(base, payload=store, manifest=replace(base.manifest,
            content_hash_schema="project_bucket_root.v2", content_hash=store.bucket_index.root,
            event_sequence=base.manifest.event_sequence + 1))
        runtime._memory_snapshots[_scope_key(facts_scope)] = committed
        model = window._v2_dyn_grid.grid_model()
        resets = QSignalSpy(model.modelReset)
        before_downloads = adapter.snapshot_calls
        before_manifests = adapter.manifest_calls
        request = SimpleNamespace(financial_candidates=(SimpleNamespace(
            project_id=scope.project_id, org_id=scope.org_id, project_store=store),))
        window._v2_cloud_active_mutation = {"generation": 777, "context": {}}
        window._v2_on_authoritative_mutation_completed(777, request)
        assert window._v2_cloud_active_mutation is None
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
                           and window._v2_cloud_snapshot.source_manifest.content_hash == store.bucket_index.root)
        assert len(resets) == 0
        assert adapter.snapshot_calls == before_downloads
        assert adapter.manifest_calls == before_manifests
        assert any(row.cells.get("remark") == "Committed display note" for row in model.rows())
    finally:
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.cancel()
            worker.wait(5000)

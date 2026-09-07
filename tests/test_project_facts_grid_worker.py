"""Real worker/main-grid ownership and last-known-to-fresh installation."""

import threading

import pytest
from PyQt6.QtCore import QThread

from costflow.services.cloud_runtime import CloudScope, canonical_preferences_hash
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _wait_until
from tests.test_project_facts_runtime import _runtime

pytestmark = pytest.mark.gate_b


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

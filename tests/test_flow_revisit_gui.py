"""A cached FLOW revisit must keep full-table preparation off the GUI thread."""

import threading
from dataclasses import replace

import pytest
from PyQt6.QtCore import Qt, QThread, QTimer

from costflow.app.controllers import cloud_authority
from costflow.services.cloud_runtime import MutationCommand, SnapshotEnvelope
from costflow.services.flow_bucket_hash import bundle_root_context
from costflow.services.flow_row_store import FlowRowStore
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_runtime import _manifest
from tests.test_cloud_view_authority import (
    _envelope,
    _pending_leaf_edit_window,
    _Runtime,
    _Scope,
    _wait_until,
)


def _cached_views(window, qapp, monkeypatch, protocol="shipping", error=False):
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    envelope = _envelope(flow, flow_row_count=3)
    if protocol == "root":
        payload = {**envelope.payload, "projection_revision": "flow:r1", "complete": True}
        store = FlowRowStore(bundle_root_context(
            {"scope_key": flow.project_id, "view_key": "flow", "revision": "flow:r1"},
            payload,
        ), payload["rows"])
        payload["rows"] = store
        manifest = replace(_manifest("flow:r1", payload, 7, scope=flow),
                           content_hash_schema="flow_bucket_root.v1",
                           content_hash=store.bucket_index.root)
        envelope = SnapshotEnvelope(manifest, payload)
    runtime = _Runtime({"flow": envelope, "supplier": _envelope(supplier)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window._v2_cloud_workers))
    if error:
        window._v2_cloud_last_mutation_error = "Previous write remains unconfirmed"
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == supplier)
    assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window._v2_cloud_workers))
    return flow, supplier, runtime


@pytest.mark.parametrize("protocol,error", [
    ("shipping", False), ("root", False), ("root", True),
], ids=["shipping", "root-control", "root-with-write-error"])
def test_cached_flow_revisit_never_prepares_the_full_table_on_gui(
    loaded_window, qapp, monkeypatch, record_property, protocol, error,
):
    window = loaded_window
    flow, _supplier, runtime = _cached_views(window, qapp, monkeypatch, protocol, error)
    reads = list(runtime.scopes)
    rebuilds = []
    original = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata

    def build(owner, snapshot, mode, **kwargs):
        if mode == ViewMode.FLOW:
            rebuilds.append({"on_gui": QThread.currentThread() is qapp.thread(),
                             "rows": len(snapshot.rows)})
        return original(owner, snapshot, mode, **kwargs)

    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", build)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    qapp.processEvents()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow)
    record_property("full_table_rebuilds", rebuilds)
    assert runtime.scopes == reads, "navigation must retain verified authority without downloading"
    assert len(window._v2_base_grid_rows) == 3
    if error:
        assert window._v2_cloud_last_mutation_error == "Previous write remains unconfirmed"
    assert not any(call["on_gui"] for call in rebuilds), rebuilds


@pytest.mark.parametrize("outcome", ["ready", "context", "cancel", "session", "invalidate", "failure", "invalidate-failure"])
def test_cached_flow_preparation_is_responsive_and_fenced(
    loaded_window, qapp, monkeypatch, outcome,
):
    window = loaded_window
    flow, supplier, runtime = _cached_views(window, qapp, monkeypatch, error=True)
    reads = list(runtime.scopes)
    pending = {
        "command": MutationCommand(
            operation="field.update", entity_type="split_row", entity_id="flow-row",
            field_key="remark", expected_revision="1", payload={"value": "pending note"},
            idempotency_key="retained-operation", client_mutation_id="retained-mutation",
        ),
        "context": {
            "retain_leaf_input": True, "unconfirmed_operation": True,
            "leaf_edit_contract": {"field_key": "remark", "automatic": False},
        },
    }
    window._v2_cloud_mutation_queue = [pending]
    entered, release = threading.Event(), threading.Event()
    original = cloud_authority._prepare_cloud_grid
    calls = []

    def prepare(context, snapshot, **kwargs):
        calls.append(context)
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
            if outcome in {"failure", "invalidate-failure"}:
                raise ValueError("display preparation failed")
        return original(context, snapshot, **kwargs)

    monkeypatch.setattr(cloud_authority, "_prepare_cloud_grid", prepare)
    try:
        window._v2_on_view_mode_changed(ViewMode.FLOW)
        assert _wait_until(qapp, entered.is_set)
        worker = window._v2_cloud_snapshot_worker
        heartbeat = []
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        assert _wait_until(qapp, lambda: bool(heartbeat))
        assert window._v2_cloud_snapshot is None
        assert not window._v2_dyn_grid.grid_model().rows()
        assert window._v2_cloud_loading_scope == flow
        assert window._v2_dyn_grid.grid_model()._business_read_only
        if outcome == "context":
            window._v2_flow_group_by_cost_code = not window._v2_flow_group_by_cost_code
        elif outcome == "cancel":
            window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
        elif outcome == "session":
            window._v2_on_cloud_session_lost("expired")
        elif outcome in {"invalidate", "invalidate-failure"}:
            window._v2_cloud_authority_state.invalidate(flow)
            runtime.envelopes["flow"] = _envelope(flow, marker="new-authority", flow_row_count=3)
        release.set()
        assert worker.wait(10000)
        if outcome in {"ready", "context", "invalidate", "invalidate-failure"}:
            assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                               and window._v2_cloud_snapshot.scope == flow)
            assert window._v2_cloud_loading_scope is None
            assert window._v2_cloud_mutation_queue == [pending]
            assert window._v2_cloud_last_mutation_error == "Previous write remains unconfirmed"
            assert window._v2_dyn_grid.grid_model()._business_read_only
            assert not window._v2_dyn_grid.grid_model()._pending_editable_cells
            assert not runtime.mutations
            if outcome in {"invalidate", "invalidate-failure"}:
                assert runtime.scopes != reads
                assert window._v2_base_grid_rows[0].raw_cells["marker"] == "new-authority"
            else:
                assert runtime.scopes == reads
        elif outcome == "failure":
            assert _wait_until(qapp, lambda: bool(window._v2_cloud_publication_error))
            assert window._v2_cloud_loading_scope is None
            assert window.lbl_table_hint.text()
            assert window._v2_cloud_mutation_queue == [pending]
        else:
            qapp.processEvents()
            if outcome == "cancel":
                assert window._v2_cloud_snapshot.scope == supplier
                assert window._v2_cloud_mutation_queue == [pending]
            else:
                assert window._v2_cloud_snapshot is None
                assert window._v2_cloud_session_loss_applied
    finally:
        release.set()
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.wait(10000)


def test_cached_repaint_retains_real_pending_edits(loaded_window, qapp):
    window = loaded_window
    runtime, _scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "remark"), "first pending")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        assert model.setData(cell("leaf-b", "remark"), "second pending")
        active = window._v2_cloud_active_mutation
        queued = list(window._v2_cloud_mutation_queue)
        snapshot = window._v2_cloud_snapshot
        assert active is not None and len(queued) == 1
        assert window._v2_restore_cached_authoritative_view(ViewMode.FLOW)
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is snapshot
                           and window._v2_cloud_loading_scope is None)
        assert window._v2_cloud_active_mutation is active
        assert window._v2_cloud_mutation_queue == queued
        assert len(runtime.mutations) == 1
        assert model.data(cell("leaf-a", "remark")) == "first pending"
        assert model.data(cell("leaf-b", "remark")) == "second pending"
        assert model._business_read_only and model._pending_leaf_edit_busy
        blocked = cell("leaf-b", "recognized_cost_code")
        assert not model.flags(blocked) & Qt.ItemFlag.ItemIsEditable
        assert not model.setData(blocked, "02-00-0000")
    finally:
        runtime.release.set()
        wait_pending()

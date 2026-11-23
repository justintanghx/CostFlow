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


def _cached_views(window, qapp, monkeypatch, protocol="shipping", error=False, envelope=None):
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    envelope = envelope or _envelope(flow, flow_row_count=3)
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
    ("shipping", False), ("root", False), ("root", True), ("shipping", True),
], ids=["shipping", "root-control", "root-with-write-error", "shipping-with-write-error"])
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
    if not error:
        assert not rebuilds, "an untouched verified view must reuse its display without full-table preparation"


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


def test_shipping_projection_is_bound_to_the_exact_validated_snapshot(loaded_window, qapp, monkeypatch):
    window = loaded_window
    flow, _supplier, _runtime = _cached_views(window, qapp, monkeypatch)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    snapshot = window._v2_cloud_snapshot
    retained = window._v2_flow_display_projection
    assert type(snapshot.rows) is tuple
    assert retained["snapshot"] is snapshot  # Keep the identity alive for the retained key.
    key = window._v2_flow_projection_reuse_key(snapshot)
    assert key is not None
    assert window._v2_flow_projection_reuse_key(replace(snapshot)) != key
    assert window._v2_flow_projection_reuse_key(replace(snapshot, rows=list(snapshot.rows))) is None
    assert window._v2_flow_projection_reuse_key(replace(snapshot, has_more=True)) is None


@pytest.mark.parametrize("protocol", ["shipping", "root"])
def test_reused_projection_checks_authority_before_display_and_rechecks_context(
    loaded_window, qapp, monkeypatch, protocol,
):
    from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker

    window = loaded_window
    flow, _supplier, runtime = _cached_views(window, qapp, monkeypatch, protocol)
    reads = list(runtime.scopes)
    retained = window._v2_flow_display_projection
    entered, release = threading.Event(), threading.Event()
    checks, rebuilds = [], []
    original_check = CloudSnapshotWorker._cached_view_session
    original_build = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata

    def check(worker, snapshot):
        checks.append(QThread.currentThread() is qapp.thread())
        if len(checks) == 1:
            entered.set()
            assert release.wait(10)
        return original_check(worker, snapshot)

    def build(owner, snapshot, mode, **kwargs):
        if mode == ViewMode.FLOW:
            rebuilds.append(QThread.currentThread() is qapp.thread())
        return original_build(owner, snapshot, mode, **kwargs)

    monkeypatch.setattr(CloudSnapshotWorker, "_cached_view_session", check)
    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", build)
    try:
        window._v2_on_view_mode_changed(ViewMode.FLOW)
        assert _wait_until(qapp, entered.is_set)
        worker = window._v2_cloud_snapshot_worker
        assert worker._prepare_snapshot is None
        assert window._v2_cloud_snapshot is None
        assert not window._v2_dyn_grid.grid_model().rows()
        assert window._v2_flow_display_projection is retained
        assert not rebuilds
        heartbeat = []
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        assert _wait_until(qapp, lambda: bool(heartbeat))
        window._v2_flow_group_by_cost_code = not window._v2_flow_group_by_cost_code
        release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                           and window._v2_cloud_snapshot.scope == flow
                           and window._v2_cloud_loading_scope is None)
        assert checks and not any(checks)
        assert not rebuilds
        assert not any(row.is_group for row in window._v2_dyn_grid.grid_model().rows())
        assert window._v2_flow_display_projection is not retained
        assert window._v2_flow_display_projection["key"] != retained["key"]
        assert runtime.scopes == reads
    finally:
        release.set()
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.wait(10000)


@pytest.mark.parametrize("cache_fault", ["none", "missing_metadata", "truncated_rows", "duplicate_rows"])
def test_filter_only_preparation_reuses_complete_canonical_rows(
    loaded_window, qapp, monkeypatch, cache_fault,
):
    window = loaded_window
    flow, _supplier, _runtime = _cached_views(window, qapp, monkeypatch)
    snapshot = window._v2_cloud_authority_state.current(flow)
    retained = window._v2_flow_display_projection
    base_rows = retained["base_rows"]
    expected_ids = {row.row_id for row in base_rows}
    retained["source_rows"] = base_rows[:1]
    retained["metadata"]["stale-derived"] = {"must_not_survive": True}
    if cache_fault == "missing_metadata":
        retained["metadata"].pop(base_rows[-1].row_id)
    elif cache_fault == "truncated_rows":
        retained["base_rows"] = base_rows[:1]
    elif cache_fault == "duplicate_rows":
        retained["base_rows"] = [base_rows[0], base_rows[0], *base_rows[2:]]
    prior_metadata = dict(retained["metadata"])
    expected_flat = not any(row.cost_code_level or row.parent_row_key or row.level for row in base_rows)
    retained["flat_layout"] = not expected_flat
    conversions = []
    original = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata

    def convert(owner, value, mode, **kwargs):
        conversions.append(True)
        return original(owner, value, mode, **kwargs)

    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", convert)
    context = cloud_authority._capture_cloud_grid_context(window, ViewMode.FLOW, candidate_fallback=False)
    prepared = cloud_authority._prepare_cloud_grid(context, snapshot, base_projection=retained)
    assert {row.row_id for row in prepared.rows} == expected_ids
    assert set(prepared.metadata) == expected_ids
    assert prepared.flat_layout == expected_flat
    assert retained["metadata"] == prior_metadata
    assert len(conversions) == int(cache_fault != "none")
    if cache_fault == "none":
        assert all(a is b for a, b in zip(prepared.rows, base_rows, strict=True))


@pytest.mark.gate_b
def test_cached_worker_release_after_owner_destruction(qapp):
    import gc
    import weakref

    from PyQt6 import sip
    from PyQt6.QtCore import QObject

    from costflow.services.cloud_runtime import CloudScope, SessionReady
    from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker

    class Owner(QObject, cloud_authority.CloudAuthorityMixin):
        pass

    class Probe:
        pass

    class Runtime:
        def ensure_cached_view_authorized(self, _snapshot):
            return SessionReady("u1", "s1", True)

    owner = Owner()
    snapshot, prepared, state, runtime = Probe(), Probe(), Probe(), Runtime()
    probes = [weakref.ref(value) for value in (snapshot, prepared, state, runtime)]
    worker = CloudSnapshotWorker(state=state, runtime=runtime,
        scope=CloudScope("u1", "org", "project", "flow"), generation=1,
        cached_snapshot=snapshot, parent=owner)
    worker._prepared_rows = prepared
    owner._v2_cloud_snapshot_worker = worker
    owner._v2_retain_cloud_worker(worker)
    del snapshot, prepared, state, runtime
    worker.start()
    assert worker.wait(1000)
    released = []

    def release():
        owner._v2_release_finished_cloud_worker(worker)
        released.append(True)

    # A Python timer closure can survive the QObject parent and its children.
    # Delete before dispatching the queued terminal release, without a grace wait.
    QTimer.singleShot(0, release)
    sip.delete(owner)
    assert sip.isdeleted(worker)
    assert _wait_until(qapp, lambda: bool(released))
    assert owner._v2_cloud_snapshot_worker is None
    assert not owner._v2_cloud_workers
    gc.collect()
    assert all(reference() is None for reference in probes)


def test_alternate_filter_reuses_only_the_same_ordered_rows(loaded_window, qapp, monkeypatch):
    from costflow.services.grid_filter_sort import HeaderFilterSpec

    window = loaded_window
    flow, _supplier, _runtime = _cached_views(window, qapp, monkeypatch)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    first, second = window._v2_base_grid_rows[:2]
    apply = window._v2_apply_current_cloud_rows_locally
    assert apply(row_ids={first.row_id})
    initial = window._v2_cloud_financial_display
    assert apply()
    window._v2_grid_header_filters = {"flow_detail": HeaderFilterSpec(
        column_key="flow_detail", selected_values={str(first.cells["flow_detail"])})}
    assert apply(row_ids={first.row_id})
    assert window._v2_cloud_financial_display is initial
    assert apply(row_ids={second.row_id})
    assert window._v2_cloud_financial_display is not initial


@pytest.mark.parametrize("protocol", ["shipping", "root"])
def test_filter_only_revisit_retains_private_children_from_the_complete_generation(
    loaded_window, qapp, monkeypatch, protocol,
):
    from costflow.services.grid_filter_sort import HeaderFilterSpec
    from costflow.views.grid import GridRow

    window = loaded_window
    flow, supplier, runtime = _cached_views(window, qapp, monkeypatch, protocol)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    assert window._v2_flow_group_by_cost_code and window._v2_hide_split_rows
    base = list(window._v2_base_grid_rows)
    original_children = {row.raw_cells["_canonical_row_id"]: row
                         for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group}
    assert set(original_children) == {row.row_id for row in base}
    original_footer = dict(window._v2_cloud_financial_display.footer_raw_cells)
    original_headers = [dict(row.raw_cells) for row in window._v2_dyn_grid.grid_model().rows() if row.is_group]
    downloads = list(runtime.scopes)
    copies = []
    original_copy = GridRow.__deepcopy__

    def copy_row(row, memo):
        copies.append((row.row_id, QThread.currentThread() is qapp.thread()))
        return original_copy(row, memo)

    monkeypatch.setattr(GridRow, "__deepcopy__", copy_row)
    assert window._v2_apply_current_cloud_rows_locally(row_ids={base[0].row_id})
    assert not copies
    assert window._v2_cloud_financial_display.visible_detail_count == 1
    assert len(window._v2_flow_display_projection["source_rows"]) == 1
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == supplier
                       and window._v2_cloud_loading_scope is None)
    # An exact filtered revisit resets the model before retaining its rows.
    # It must keep the hidden siblings from this same complete generation.
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    assert len(window._v2_flow_display_projection["source_rows"]) == 1
    assert set(window._v2_flow_display_projection["private_children"]) == set(original_children)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == supplier
                       and window._v2_cloud_loading_scope is None)
    window._v2_header_filters_by_mode["flow"] = {
        "flow_detail": HeaderFilterSpec(column_key="flow_detail", selected_values={"cloud"})}
    copies.clear()
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    assert not copies, copies
    children = [row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group]
    assert len(children) == len(base)
    assert all(row is original_children[row.raw_cells["_canonical_row_id"]] for row in children)
    assert window._v2_cloud_financial_display.footer_raw_cells == original_footer
    assert [dict(row.raw_cells) for row in window._v2_dyn_grid.grid_model().rows() if row.is_group] == original_headers
    assert window._v2_cloud_financial_display.visible_detail_count == len(base)
    assert runtime.scopes == downloads
    for row, canonical in zip(children, base, strict=True):
        assert row is not canonical and row.raw_cells is not canonical.raw_cells
        assert window._v2_cloud_row_metadata[row.row_id] == window._v2_cloud_row_metadata[canonical.row_id]


@pytest.mark.parametrize("invalidate", [False, True])
def test_clearing_filter_reuses_only_untouched_complete_display(
    loaded_window, qapp, monkeypatch, invalidate,
):
    window = loaded_window
    flow, _supplier, runtime = _cached_views(window, qapp, monkeypatch)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    original_rows = list(window._v2_dyn_grid.grid_model().rows())
    original_footer = dict(window._v2_cloud_financial_display.footer_raw_cells)
    original_metadata = dict(window._v2_cloud_row_metadata)
    downloads = list(runtime.scopes)
    assert window._v2_apply_current_cloud_rows_locally(row_ids=set())
    assert window._v2_dyn_grid.grid_model().rowCount() == 0
    if invalidate:
        window._v2_invalidate_flow_display_projection()
    preparations = []
    original_prepare = cloud_authority._prepare_flow_display

    def prepare(*args, **kwargs):
        preparations.append(len(args[0]))
        return original_prepare(*args, **kwargs)

    monkeypatch.setattr(cloud_authority, "_prepare_flow_display", prepare)
    assert window._v2_apply_current_cloud_rows_locally()
    rows = window._v2_dyn_grid.grid_model().rows()
    assert [row.row_id for row in rows] == [row.row_id for row in original_rows]
    assert window._v2_cloud_financial_display.footer_raw_cells == original_footer
    assert window._v2_cloud_row_metadata == original_metadata
    assert runtime.scopes == downloads
    if invalidate:
        assert preparations
    else:
        assert not preparations
        assert all(row is old for row, old in zip(rows, original_rows, strict=True))


@pytest.mark.parametrize("protocol", ["shipping", "root"])
@pytest.mark.parametrize("change", ["group", "hide", "both"])
@pytest.mark.parametrize("money", [False, True], ids=["empty-amounts", "nonzero-amounts"])
def test_presentation_change_reuses_only_complete_canonical_facts(
    loaded_window, qapp, monkeypatch, protocol, change, money,
):
    window = loaded_window
    envelope = None
    if money:
        from costflow.services.cloud_runtime import (
            canonical_content_hash,
            canonical_flow_content_hash,
        )
        from tests.test_cloud_view_authority import _Envelope, _hash

        envelope = _envelope(_Scope("acct", "org", "project", "flow"), flow_row_count=3)
        payload = envelope.payload
        for row, (record, amount, split) in zip(payload["rows"], ((1, 100, 40), (1, 100, 60), (2, 25, 25)), strict=True):
            row["record_id"] = record
            row["values"].update(record_id=record, flow_amount=amount, split_amount=split,
                                 recognized_cost_code_key="A")
        full_hash = canonical_flow_content_hash(payload["rows"])
        payload["paging"].update(full_content_hash=full_hash, result_content_hash=full_hash)
        footer = dict(payload["presentation"]["metadata"]["authoritative_footer"])
        footer.pop("content_hash")
        footer.update(result_content_hash=full_hash, values={"flow_amount": 125.0, "split_amount": 125.0})
        payload["presentation"]["metadata"]["authoritative_footer"] = {
            **footer, "content_hash": canonical_content_hash(footer)}
        envelope = _Envelope(replace(envelope.manifest, content_hash=_hash(payload)), payload)
    flow, _supplier, runtime = _cached_views(window, qapp, monkeypatch, protocol, envelope=envelope)
    retained = window._v2_flow_display_projection
    canonical = list(retained["base_rows"])
    retained["source_rows"] = canonical[:1]
    reads = list(runtime.scopes)
    if change in {"group", "both"}:
        window._v2_flow_group_by_cost_code = not window._v2_flow_group_by_cost_code
    if change in {"hide", "both"}:
        window._v2_hide_split_rows = not window._v2_hide_split_rows
    snapshot = window._v2_cloud_authority_state.current(flow)
    context = cloud_authority._capture_cloud_grid_context(window, ViewMode.FLOW, candidate_fallback=False)
    expected = cloud_authority._prepare_cloud_grid(context, snapshot)
    conversions = []
    original = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata

    def convert(owner, value, mode, **kwargs):
        if mode == ViewMode.FLOW:
            conversions.append(QThread.currentThread() is qapp.thread())
        return original(owner, value, mode, **kwargs)

    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", convert)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is snapshot
                       and window._v2_cloud_loading_scope is None)
    assert not conversions, conversions
    assert all(a is b for a, b in zip(window._v2_base_grid_rows, canonical, strict=True))
    actual_rows = window._v2_dyn_grid.grid_model().rows()
    assert [(r.row_id, dict(r.cells), dict(r.raw_cells)) for r in actual_rows] == [
        (r.row_id, dict(r.cells), dict(r.raw_cells)) for r in expected.display.rows]
    assert all(window._v2_cloud_row_metadata[r.row_id] == expected.display.metadata[r.row_id]
               for r in actual_rows if not r.is_group)
    headers = {r.row_id for r in actual_rows if r.is_group}
    assert headers.isdisjoint(window._v2_cloud_row_metadata)
    assert headers.isdisjoint(expected.display.metadata)
    if money:
        assert window._v2_cloud_financial_display.footer_raw_cells["flow_amount"] == 125
        assert window._v2_cloud_financial_display.footer_raw_cells["split_amount"] == 125
        for row in actual_rows:
            if row.is_group:
                assert row.raw_cells["flow_amount"] == 125
                assert row.raw_cells["split_amount"] == 125
                assert row.raw_cells["flow_count"] == 2
    assert runtime.scopes == reads
    # A later edit must still discard direct reuse of this display.
    leaf = next(row for row in actual_rows if not row.is_group)
    window._v2_dyn_grid.grid_model().patch_cells({leaf.row_id: {"flow_detail": "private draft"}})
    assert window._v2_flow_display_projection is None


@pytest.mark.parametrize("protocol", ["shipping", "root"])
@pytest.mark.parametrize("group,hide", [(True, True), (False, True), (False, False)])
def test_private_cell_change_rebuilds_affected_rows_from_verified_facts(
    loaded_window, qapp, monkeypatch, protocol, group, hide,
):
    from costflow.services.cloud_runtime import canonical_content_hash, canonical_flow_content_hash
    from costflow.views.grid import GridRow
    from tests.test_cloud_view_authority import _Envelope, _hash

    envelope = _envelope(_Scope("acct", "org", "project", "flow"), flow_row_count=3)
    payload = envelope.payload
    for row, (record, amount, split) in zip(payload["rows"], ((1, 100, 40), (1, 100, 60), (2, 25, 25)), strict=True):
        row["record_id"] = record
        row["values"].update(record_id=record, flow_amount=amount, split_amount=split, recognized_cost_code_key="A")
    content_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"].update(full_content_hash=content_hash, result_content_hash=content_hash)
    footer = dict(payload["presentation"]["metadata"]["authoritative_footer"])
    footer.pop("content_hash")
    footer.update(result_content_hash=content_hash, values={"flow_amount": 125.0, "split_amount": 125.0})
    payload["presentation"]["metadata"]["authoritative_footer"] = {**footer, "content_hash": canonical_content_hash(footer)}
    envelope = _Envelope(replace(envelope.manifest, content_hash=_hash(payload)), payload)
    window = loaded_window
    flow, supplier, runtime = _cached_views(window, qapp, monkeypatch, protocol, envelope=envelope)
    window._v2_flow_group_by_cost_code, window._v2_hide_split_rows = group, hide
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    before = window._v2_flow_display_projection
    leaves = [row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group]
    expected = [dict(row.cells) for row in leaves]
    dirty_id = str(leaves[0].raw_cells.get("_canonical_row_id") or leaves[0].row_id)
    reads = list(runtime.scopes)
    window._v2_dyn_grid.grid_model().patch_cells({leaves[0].row_id: {"flow_detail": "private draft", "flow_amount": "999"}})
    assert window._v2_flow_display_projection is None
    assert window._v2_flow_dirty_projection["dirty_row_ids"] == {dirty_id}
    calls, copies = [], []
    convert = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata
    copy_row = GridRow.__deepcopy__

    def convert_rows(owner, snapshot, mode, **kwargs):
        if mode == ViewMode.FLOW:
            calls.append(len(snapshot.rows))
        return convert(owner, snapshot, mode, **kwargs)

    def copy_child(row, memo):
        copies.append(row.row_id)
        return copy_row(row, memo)

    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", convert_rows)
    monkeypatch.setattr(GridRow, "__deepcopy__", copy_child)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.scope == supplier)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    actual = [row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group]
    assert [dict(row.cells) for row in actual] == expected
    assert calls == [1]
    if group:
        assert copies == [dirty_id]
        assert actual[0] is not leaves[0]
        assert actual[1:] == leaves[1:]
        assert all(row is old for row, old in zip(actual[1:], leaves[1:], strict=True))
        header = next(row for row in window._v2_dyn_grid.grid_model().rows() if row.is_group)
        assert header.raw_cells["flow_amount"] == 125
        assert header.raw_cells["split_amount"] == 125
        assert header.raw_cells["flow_count"] == 2
    assert window._v2_cloud_financial_display.footer_raw_cells["flow_amount"] == 125
    assert window._v2_cloud_financial_display.footer_raw_cells["split_amount"] == 125
    assert runtime.scopes == reads
    assert window._v2_flow_dirty_projection is None
    assert window._v2_flow_display_projection["base_rows"][0] is not before["base_rows"][0]


@pytest.mark.parametrize("change", ["reset", "header", "permission", "write_error"])
def test_dirty_projection_falls_back_when_the_change_is_not_safe_to_reuse(loaded_window, qapp, monkeypatch, change):
    window = loaded_window
    flow, supplier, _runtime = _cached_views(window, qapp, monkeypatch)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    model = window._v2_dyn_grid.grid_model()
    leaf = next(row for row in model.rows() if not row.is_group)
    model.patch_cells({leaf.row_id: {"flow_detail": "private draft"}})
    assert window._v2_flow_dirty_projection is not None
    if change == "reset":
        window._v2_invalidate_flow_display_projection()
    elif change == "header":
        header_index = next(index for index, row in enumerate(model.rows()) if row.is_group)
        model.dataChanged.emit(model.index(header_index, 0), model.index(header_index, 0))
    elif change == "permission":
        monkeypatch.setattr(window, "_v2_is_admin_user", lambda: True)
    else:
        window._v2_cloud_last_mutation_error = "Previous write remains unconfirmed"
    calls = []
    original = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata

    def convert(owner, snapshot, mode, **kwargs):
        if mode == ViewMode.FLOW:
            calls.append(len(snapshot.rows))
        return original(owner, snapshot, mode, **kwargs)

    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", convert)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.scope == supplier)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    assert calls == [3]
    assert all(row.cells.get("flow_detail") != "private draft" for row in window._v2_dyn_grid.grid_model().rows())


@pytest.mark.parametrize("field,value", [
    ("language", "alternate-language"), ("is_admin", True),
    ("hidden_keys", frozenset({"flow_detail"})),
])
def test_base_reuse_keeps_nonpresentation_context_identity(loaded_window, qapp, monkeypatch, field, value):
    window = loaded_window
    flow, _supplier, _runtime = _cached_views(window, qapp, monkeypatch)
    snapshot = window._v2_cloud_authority_state.current(flow)
    baseline = window._v2_flow_projection_reuse_key(snapshot, base_only=True)[:-1]
    context = cloud_authority._capture_cloud_grid_context(window, ViewMode.FLOW, candidate_fallback=False)
    assert getattr(context, field) != value
    monkeypatch.setattr(cloud_authority, "_capture_cloud_grid_context", lambda *a, **k: replace(context, **{field: value}))
    assert window._v2_flow_projection_reuse_key(snapshot, base_only=True)[:-1] != baseline


def test_dirty_projection_discards_large_accumulated_changes(loaded_window, qapp, monkeypatch):
    window = loaded_window
    envelope = _envelope(_Scope("acct", "org", "project", "flow"), flow_row_count=257)
    flow, _supplier, _runtime = _cached_views(window, qapp, monkeypatch, envelope=envelope)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == flow and window._v2_cloud_loading_scope is None)
    model = window._v2_dyn_grid.grid_model()
    leaves = [row for row in model.rows() if not row.is_group]
    model.patch_cells({row.row_id: {"flow_detail": "private draft"} for row in leaves[:256]})
    assert len(window._v2_flow_dirty_projection["dirty_row_ids"]) == 256
    model.patch_cells({leaves[256].row_id: {"flow_detail": "private draft"}})
    assert window._v2_flow_display_projection is None
    assert window._v2_flow_dirty_projection is None


@pytest.mark.parametrize("protocol", ["shipping", "root"])
def test_flow_conversion_defers_formatting_and_keeps_private_edits(loaded_window, qapp, monkeypatch, protocol):
    import copy

    from costflow.services.flow_column_values import FlowColumnValues, FlowDisplayCells

    window = loaded_window
    flow, _supplier, _runtime = _cached_views(window, qapp, monkeypatch, protocol)
    snapshot = window._v2_cloud_authority_state.current(flow)
    context = cloud_authority._capture_cloud_grid_context(window, ViewMode.FLOW, candidate_fallback=False)
    convert = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata
    reference, _flat, metadata = convert(None, snapshot, ViewMode.FLOW, prepared_context=context)
    expected = [dict(row.cells) for row in reference]
    calls = []
    original = cloud_authority._display_value

    def display(*args, **kwargs):
        calls.append(kwargs.get("field_key"))
        return original(*args, **kwargs)

    monkeypatch.setattr(cloud_authority, "_display_value", display)
    rows, _flat, actual_metadata = convert(None, snapshot, ViewMode.FLOW, prepared_context=context)
    assert not calls, calls
    assert all(isinstance(row.cells, FlowDisplayCells) for row in rows)
    assert [dict(row.cells) for row in rows] == expected
    assert actual_metadata == metadata
    private = copy.deepcopy(rows[0])
    private.cells["flow_detail"] = "private draft"
    assert rows[0].cells["flow_detail"] == "cloud"
    assert snapshot.rows[0]["values"]["flow_detail"] == "cloud"
    assert isinstance(rows[0].cells.source, FlowColumnValues)
    assert private.cells.source is rows[0].cells.source
    with pytest.raises(TypeError):
        private.cells.source["flow_detail"] = "must remain immutable"


@pytest.mark.gate_b
@pytest.mark.parametrize("language", ["zh", "en"])
def test_dict_lazy_cells_match_eager_contextual_formatting_and_nested_copy(language):
    import copy

    from costflow.services.flow_column_values import FlowDisplayCache, FlowDisplayCells

    source = {"flow_detail": "", "memo": "Aliased detail", "flow_amount": 125.5,
              "include_in_dynamic": False, "attachment": "", "attachment_count": 2,
              "split_row_type": "", "level": 2, "cc_code": "", "cost_code_key": "unknown",
              "csd_total": None, "lineage": {"notes": ["original"]}}
    keys = {"flow_detail", "flow_amount", "include_in_dynamic", "attachment",
            "split_row_type", "cc_code", "csd_total"}
    values = cloud_authority._cloud_display_values(source, visible_keys=keys,
        contract_aliases={"flow_detail": ["memo"]}, column_fields_only=True)

    def formatter(key, value, current_source):
        return cloud_authority._display_value(value, field_key=key, source_values=current_source,
            language=language, is_amount=key in {"flow_amount", "csd_total"})

    expected = {key: formatter(key, value, source) for key, value in values.items()}
    cells = FlowDisplayCells(source, values, FlowDisplayCache(formatter))
    assert dict(cells) == expected
    private = copy.deepcopy(cells)
    private.source["lineage"]["notes"].append("private")
    private["flow_detail"] = "edited"
    assert source["lineage"]["notes"] == ["original"]
    assert cells["flow_detail"] == expected["flow_detail"]
    assert dict(private)["flow_detail"] == "edited"


@pytest.mark.gate_b
def test_display_alias_resolution_does_not_scan_unaliased_columns(monkeypatch):
    calls = []
    original = cloud_authority._missing_presentation_value

    def missing(value):
        calls.append(True)
        return original(value)

    monkeypatch.setattr(cloud_authority, "_missing_presentation_value", missing)
    source = {"a": None, "b": 0, "c": False}
    assert cloud_authority._resolve_cloud_display_values(source, visible_keys=set(source),
        contract_aliases={}, column_fields_only=True, alias_plan={}) == (source, {})
    assert not calls
    assert cloud_authority._resolve_cloud_display_values(source, visible_keys=set(source),
        contract_aliases={"a": ["b"], "invisible": ["b"]}, column_fields_only=True,
        alias_plan={"a": ("b",)}) == ({"a": 0, "b": 0, "c": False}, {"a": 0})


@pytest.mark.gate_b
def test_pre_resolved_lazy_cell_aliases_do_not_repeat_source_lookups():
    from costflow.services.flow_column_values import FlowDisplayCache, FlowDisplayCells

    class Counted(dict):
        lookups = 0

        def __contains__(self, key):
            self.lookups += 1
            return super().__contains__(key)

        def __getitem__(self, key):
            self.lookups += 1
            return super().__getitem__(key)

        def get(self, key, default=None):
            self.lookups += 1
            return super().get(key, default)

    source = Counted(a=None, b=0, c=False, d="")
    values = {"a": None, "b": 0, "c": False, "d": "", "missing": "alias"}
    cells = FlowDisplayCells(source, values, FlowDisplayCache(lambda _key, value, _source: value),
                             aliases={"missing": "alias"})
    assert source.lookups == 0
    assert dict(cells.aliases) == {"missing": "alias"}
    assert dict(cells) == values


@pytest.mark.gate_b
def test_resolved_aliases_preserve_nonreflexive_source_values():
    nan = float("nan")
    source = {"nan": nan, "zero": 0, "flag": False}
    values, aliases = cloud_authority._resolve_cloud_display_values(source,
        visible_keys=set(source), contract_aliases={}, column_fields_only=True, alias_plan={})
    assert values["nan"] is nan
    assert set(aliases) == {"nan"}
    assert aliases["nan"] is nan


@pytest.mark.gate_b
def test_ordinary_display_resolution_does_not_add_value_comparisons():
    class Value:
        def __ne__(self, other):
            raise AssertionError("ordinary resolution must not compare this value")

    value = Value()
    result = cloud_authority._cloud_display_values({"field": value}, visible_keys={"field"},
        contract_aliases={}, column_fields_only=True)
    assert result["field"] is value


@pytest.mark.gate_b
def test_grid_copy_keeps_private_aliases_and_cycles():
    import copy

    from costflow.views.grid import GridRow

    shared = {"label": "original", "number": 0, "flag": False, "none": None}
    row = GridRow("r", 1, 0, cells=shared, tooltips=shared)
    original = copy.deepcopy
    private = original(row)
    assert private.cells is private.tooltips and private.cells is not shared
    private.cells["label"] = "private"
    assert shared["label"] == "original"
    nested = {"items": []}
    row.raw_cells = nested
    row.extra = nested
    row.self_reference = row
    private = original(row)
    assert private.raw_cells is private.extra and private.raw_cells is not nested
    assert private.self_reference is private
    private.raw_cells["items"].append("private")
    assert nested["items"] == []


@pytest.mark.gate_b
def test_alias_plan_binds_field_presence_without_caching_values():
    from costflow.services.flow_column_values import FlowCellOverlay, pack_flow_values

    layouts, profiles = {}, {}
    source = pack_flow_values({"target": "", "alternate": "first"}, layouts)
    visible = {"target"}
    aliases = {"target": ["target", "absent", "alternate", "injected"]}
    plan = cloud_authority._flow_display_alias_plan(source, visible, aliases, profiles)
    assert plan[1] == {"target": ("alternate",)}
    changed = pack_flow_values({"target": "current", "alternate": "second"}, layouts)
    assert cloud_authority._flow_display_alias_plan(changed, visible, aliases, profiles) is plan
    assert cloud_authority._resolve_cloud_display_values(changed, visible_keys=visible,
        contract_aliases=aliases, column_fields_only=True, alias_plan=plan) == ({"target": "current"}, {})
    overlay = FlowCellOverlay(source, {"injected": "override"})
    assert cloud_authority._flow_display_alias_plan(overlay, visible, aliases, profiles)[1] == {
        "target": ("alternate", "injected")}
    del overlay["alternate"]
    assert cloud_authority._flow_display_alias_plan(overlay, visible, aliases, profiles)[1] == {"target": ("injected",)}
    full = {index: object() for index in range(256)}
    assert cloud_authority._flow_display_alias_plan(source, visible, aliases, full) is None
    assert len(full) == 256


@pytest.mark.parametrize("overlay", [False, True])
def test_column_plan_reads_current_values_and_respects_layout_and_deletions(overlay):
    from costflow.services.flow_column_values import FlowCellOverlay, pack_flow_values

    layouts, profiles = {}, {}
    source = pack_flow_values({"target": "", "other": 0, "alternate": "first"}, layouts)
    visible = {"target", "other", "missing", "injected"}
    aliases = {"target": ["alternate", "injected"]}
    if overlay:
        source = FlowCellOverlay(source, {"other": False, "injected": "added"})
        del source["alternate"]
    plan = cloud_authority._flow_display_alias_plan(source, visible, aliases, profiles)
    for current in (source, pack_flow_values({"alternate": "second", "other": 5, "target": ""}, layouts)):
        current_plan = cloud_authority._flow_display_alias_plan(current, visible, aliases, profiles)
        actual = cloud_authority._resolve_cloud_display_values(current, visible_keys=visible,
            contract_aliases=aliases, column_fields_only=True, alias_plan=current_plan)
        reference = cloud_authority._resolve_cloud_display_values(current, visible_keys=visible,
            contract_aliases=aliases, column_fields_only=True)
        assert actual == reference
    if overlay:
        source["other"] = 25
        assert cloud_authority._flow_display_alias_plan(source, visible, aliases, profiles) is plan
        assert cloud_authority._resolve_cloud_display_values(source, visible_keys=visible,
            contract_aliases=aliases, column_fields_only=True, alias_plan=plan) == (
                {"target": "added", "other": 25, "injected": "added"}, {"target": "added"})


def test_column_plan_keeps_custom_mapping_behavior_on_the_ordinary_path():
    from costflow.services.flow_column_values import FlowColumnValues

    class CustomValues(FlowColumnValues):
        def __getitem__(self, key):
            return "custom"

    source = CustomValues({"target": 0}, ("stored",))
    assert cloud_authority._flow_display_alias_plan(source, {"target"}, {}, {}) is None
    assert cloud_authority._resolve_cloud_display_values(source, visible_keys={"target"},
        contract_aliases={}, column_fields_only=True) == ({"target": "custom"}, {})


@pytest.mark.parametrize("bounded", [False, True])
def test_flow_link_normalization_remains_exact_and_scoped_to_one_preparation(monkeypatch, bounded):
    from types import SimpleNamespace

    from costflow.views.grid_columns import visible_columns

    original = cloud_authority.normalize_authoritative_url
    links = ([f"https://example.test/{index}" for index in range(4097)]
             if bounded else [" HTTPS://Example.TEST:443/a?q=1#part ", "javascript:bad", "https://user:pass@example.test/x"])
    values = links + [links[0], links[-1]]
    snapshot = SimpleNamespace(rows=[{"row_key": str(index), "values": {"attachment": value}}
        for index, value in enumerate(values)], presentation={}, payload={}, revision="test:1")
    context = cloud_authority._CloudGridContext(ViewMode.FLOW, frozenset(),
        tuple(visible_columns(ViewMode.FLOW, set())), "zh", False, {})
    calls = []

    def normalize(value):
        calls.append(value)
        return original(value)

    monkeypatch.setattr(cloud_authority, "normalize_authoritative_url", normalize)
    for attempt in range(2):
        rows, _flat, _metadata = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
            None, snapshot, ViewMode.FLOW, prepared_context=context)
        assert [row.raw_cells.get("flow_url", "") for row in rows] == [original(value) for value in values]
        assert len(calls) == (attempt + 1) * (4098 if bounded else 3)


def test_retained_private_children_preserve_money_dedup_and_nested_isolation(monkeypatch):
    from decimal import Decimal

    from costflow.views.grid import GridRow

    rows = []
    for index, (record, flow, split) in enumerate(((1, 100, 40), (1, 100, 60), (2, 25, 25))):
        nested = {"choices": ["original"]}
        row = GridRow(str(index), record, 0, raw_cells={"recognized_cost_code_key": "A",
            "flow_amount": flow, "split_amount": split, "lineage": nested}, tooltips=nested)
        rows.append(row)
    metadata = {row.row_id: {"entity_id": row.row_id} for row in rows}
    full = cloud_authority._prepare_flow_display(rows, ViewMode.FLOW, True,
        complete=True, metadata=metadata, group_by_cost_code=True, hide_split_rows=True)
    children = {row.raw_cells["_canonical_row_id"]: row for row in full.rows if not row.is_group}
    copies = []
    original_copy = GridRow.__deepcopy__

    def copy_row(row, memo):
        copies.append(row.row_id)
        return original_copy(row, memo)

    monkeypatch.setattr(GridRow, "__deepcopy__", copy_row)
    for selected, split_total in (([rows[0], rows[2]], Decimal(65)), (rows, Decimal(125))):
        display = cloud_authority._prepare_flow_display(selected, ViewMode.FLOW, True,
            complete=True, metadata=metadata, group_by_cost_code=True, hide_split_rows=True,
            retained_children=children)
        assert not copies
        header = next(row for row in display.rows if row.is_group)
        assert header.raw_cells["flow_amount"] == Decimal(125)
        assert header.raw_cells["split_amount"] == split_total
        assert header.raw_cells["flow_count"] == 2
        leaves = [row for row in display.rows if not row.is_group]
        assert len(leaves) == len(selected)
        assert all(row is children[source.row_id] for row, source in zip(leaves, selected, strict=True))
        assert display.derived_ids == {row.row_id for row in leaves}
        assert set(display.metadata) == set(metadata) | display.derived_ids
        assert all(display.metadata[row.row_id] == metadata[source.row_id]
                   for row, source in zip(leaves, selected, strict=True))
    child = children[rows[0].row_id]
    assert child.raw_cells["lineage"] is child.tooltips
    assert child.tooltips is not rows[0].tooltips
    child.tooltips["choices"].append("private edit")
    assert rows[0].tooltips == {"choices": ["original"]}

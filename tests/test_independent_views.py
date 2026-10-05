"""Full window entry, independent filters, cloud edits and borrowed lifecycle."""

import pytest
from PyQt6.QtWidgets import QMessageBox

from costflow.services.cloud_runtime import MutationCommand
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import (
    _business_scopes,
    _editable_flow_envelope,
    _Runtime,
    _Scope,
    _wait_until,
)


class Runtime(_Runtime):
    def __init__(self, envelopes):
        super().__init__(envelopes)
        self.closed = 0
        self.boundaries = []

    def close(self):
        self.closed += 1

    def set_session_boundary_callback(self, callback):
        self.boundaries.append(callback)


def test_independent_window_preserves_edit_path_without_closing_login(loaded_window, qapp, monkeypatch):
    scope = _Scope("acct", "org", "project", "flow")
    runtime = Runtime({"flow": _editable_flow_envelope(scope)})
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args))
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    reads = len(_business_scopes(runtime))
    window._v2_top_toolbar.btn_open_independent.click()
    assert not errors
    child = window._v2_independent_views[0]
    assert child.isVisible() and child._v2_cloud_snapshot is window._v2_cloud_snapshot
    assert len(_business_scopes(runtime)) == reads  # Existing verified current scope is reused.
    assert len(runtime.boundaries) == 1
    assert child._v2_grid_header_filters is not window._v2_grid_header_filters
    child._v2_grid_header_filters["project_name"] = {"test": "independent"}
    assert "project_name" not in window._v2_grid_header_filters
    child._v2_grid_header_filters.clear()
    assert child._v2_submit_authoritative_cell_edit("flow-1", "project_name", "Old", "New")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    assert runtime.mutations[0].payload["new_value"] == "New"
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in child._v2_cloud_workers))
    child.close()
    assert _wait_until(qapp, lambda: not window._v2_independent_views)
    assert runtime.closed == 0 and not window.__dict__.get("_v2_cloud_session_loss_applied")
    window._v2_top_toolbar.btn_open_independent.click()
    assert not errors
    child = window._v2_independent_views[0]
    window._v2_on_cloud_session_lost("session_expired")
    assert child._v2_cloud_session_loss_applied and child._v2_cloud_snapshot is None
    window.close()
    assert _wait_until(qapp, lambda: not window._v2_independent_views)
    assert runtime.closed == 1


def test_independent_entry_opens_every_published_view(loaded_window, qapp, monkeypatch):
    from tests.test_cloud_view_authority import _envelope

    window = loaded_window
    scopes = [_Scope("acct", "org", "project", mode.value) for mode in ViewMode]
    runtime = Runtime({scope.view_key: _envelope(scope) for scope in scopes})
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args))
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    for mode in ViewMode:
        window._v2_on_view_mode_changed(mode)
        assert _wait_until(qapp, lambda mode=mode: window._v2_cloud_snapshot is not None
                           and window._v2_cloud_snapshot.scope.view_key == mode.value), mode
        window._v2_top_toolbar.btn_open_independent.click()
        assert not errors, (mode, errors)
        child = window._v2_independent_views[0]
        assert child.isVisible() and child._v2_view_mode == mode
        assert child._v2_cloud_snapshot.scope == window._v2_cloud_snapshot.scope
        assert child._v2_center_stack.currentIndex() == window._v2_center_stack.currentIndex()
        assert _wait_until(qapp, lambda child=child: not any(worker.isRunning() for worker in child._v2_cloud_workers))
        child.close()
        assert _wait_until(qapp, lambda: not window._v2_independent_views)
    assert runtime.closed == 0


def test_independent_windows_receive_changes_and_cancel_only_their_listener(loaded_window, qapp):
    from types import SimpleNamespace

    from costflow.services.cloud_runtime import canonical_content_hash
    from tests.test_cloud_view_authority import (
        _Envelope,
        _envelope,
        _hash,
        _Manifest,
        _StreamingRuntime,
    )

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _StreamingRuntime({"flow": _envelope(scope)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: len(runtime.subscriptions) == 1)
    window._v2_top_toolbar.btn_open_independent.click()
    child = window._v2_independent_views[0]
    assert _wait_until(qapp, lambda: len(runtime.subscriptions) == 2)
    fresh = _envelope(scope, marker="Updated on server")
    footer = fresh.payload["presentation"]["metadata"]["authoritative_footer"]
    footer["projection_revision"] = "flow:r2"
    footer["content_hash"] = canonical_content_hash({key: value for key, value in footer.items() if key != "content_hash"})
    runtime.envelopes["flow"] = _Envelope(_Manifest(scope, "flow:r2", _hash(fresh.payload), 8), fresh.payload)
    event = SimpleNamespace(scope=scope, sequence=8, event_type="row_changed", entity_type="source_transactions",
                            revision="event-r2", content_hash="event-hash",
                            entity_id="flow-1", actor_id="another-user", payload={})
    for subscription in runtime.subscriptions[:2]:
        subscription.events.put(event)
    assert _wait_until(qapp, lambda: all(surface._v2_cloud_snapshot is not None
        and any(row.raw_cells.get("marker") == "Updated on server" for row in surface._v2_dyn_grid.grid_model().rows())
        for surface in (window, child))), [(surface.lbl_table_hint.text(),
            [(row.row_id, row.raw_cells.get("marker")) for row in surface._v2_dyn_grid.grid_model().rows()])
            for surface in (window, child)]
    child.close()
    assert _wait_until(qapp, lambda: not window._v2_independent_views)
    assert runtime.subscriptions[1].stop_event.is_set()
    assert not runtime.subscriptions[0].stop_event.is_set()
    window.close()
    assert _wait_until(qapp, runtime.subscriptions[0].stop_event.is_set)


def test_child_close_waits_for_its_pending_request_without_closing_shared_transport(loaded_window, qapp):
    from tests.test_cloud_view_authority import _BlockingMutationRuntime

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingMutationRuntime({"flow": _editable_flow_envelope(scope)})
    closed = []
    runtime.close = lambda: closed.append(True)
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_top_toolbar.btn_open_independent.click()
    child = window._v2_independent_views[0]
    assert child._v2_submit_authoritative_cell_edit("flow-1", "project_name", "Old", "New")
    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    try:
        child.close()
        assert not closed
        assert child in window._v2_independent_views  # The running worker still owns this window.
    finally:
        runtime.release_first_mutation.set()
    assert _wait_until(qapp, lambda: not window._v2_independent_views)
    assert not closed and len(runtime.mutations) == 1


@pytest.mark.parametrize("session_ended", [False, True])
def test_owner_exit_closes_transport_before_waiting_for_detached_window(
        loaded_window, qapp, monkeypatch, session_ended):
    scope = _Scope("acct", "org", "project", "flow")
    runtime = Runtime({"flow": _editable_flow_envelope(scope)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    window.show()
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_top_toolbar.btn_open_independent.click()
    child = window._v2_independent_views[0]
    if session_ended:
        window._v2_on_cloud_session_lost("session_expired")
        assert child._v2_cloud_session_loss_applied and child._v2_cloud_snapshot is None
    finish_child = [False]
    stop_workers = child._v2_stop_running_qthreads_for_close

    def delayed_child_terminal(*, wait_ms=0):
        stopped = stop_workers(wait_ms=wait_ms)
        return stopped and finish_child[0]

    monkeypatch.setattr(child, "_v2_stop_running_qthreads_for_close", delayed_child_terminal)
    try:
        window.close()
        assert child in window._v2_independent_views
        assert not child.isVisible()
        assert runtime.closed == 1, "Owner exit must release transport while child cleanup is pending"
    finally:
        finish_child[0] = True
    assert _wait_until(qapp, lambda: not window._v2_independent_views and not window.isVisible())
    assert runtime.closed == 1


def test_declined_owner_exit_keeps_detached_window_and_shared_edit_path(
        loaded_window, qapp, monkeypatch):
    scope = _Scope("acct", "org", "project", "flow")
    runtime = Runtime({"flow": _editable_flow_envelope(scope)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    window.show()
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    snapshot = window._v2_cloud_snapshot
    window._v2_top_toolbar.btn_open_independent.click()
    child = window._v2_independent_views[0]
    with monkeypatch.context() as confirmation:
        confirmation.delenv("PYTEST_CURRENT_TEST", raising=False)
        confirmation.setattr(QMessageBox, "exec", lambda _box: QMessageBox.StandardButton.No)
        assert not window.close()
    assert runtime.closed == 0
    assert window.isVisible() and child.isVisible()
    assert window._v2_independent_views == [child]
    assert window._v2_cloud_snapshot is snapshot
    assert not window.__dict__.get("_v2_close_requested")
    assert child._v2_submit_authoritative_cell_edit("flow-1", "project_name", "Old", "New")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    assert runtime.mutations[0].payload["new_value"] == "New"
    window.close()
    assert _wait_until(qapp, lambda: not window._v2_independent_views and not window.isVisible())
    assert runtime.closed == 1

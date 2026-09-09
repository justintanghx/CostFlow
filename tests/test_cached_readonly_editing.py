"""A stale cached surface is read-only at the actual Qt editing boundary."""

from PyQt6.QtCore import Qt

from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _editable_flow_envelope, _Runtime, _Scope, _wait_until


def _stale_window(window, qapp):
    scope = _Scope("acct", "org", "project", "flow")
    envelope = _editable_flow_envelope(scope)
    runtime = _Runtime({"flow": envelope})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                      authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert _editable_index(window)[1]

    def unavailable(_scope):
        raise TimeoutError("temporary network interruption")

    runtime.load_authoritative_snapshot = unavailable
    window._v2_request_authoritative_view()
    assert not _editable_index(window)[1], "Refresh must fence the retained surface immediately"
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
    return runtime, envelope


def _editable_index(window):
    model = window._v2_dyn_grid.grid_model()
    col = next(index for index, value in enumerate(model.columns()) if value.key == "project_name")
    row = next(index for index, value in enumerate(model.rows()) if value.row_id.startswith("flow-1"))
    index = model.index(row, col)
    return index, bool(model.flags(index) & Qt.ItemFlag.ItemIsEditable)


def test_stale_grid_cannot_edit_or_set_data_and_fresh_read_restores_metadata(loaded_window, qapp):
    window = loaded_window
    runtime, envelope = _stale_window(window, qapp)
    index, editable = _editable_index(window)
    assert not editable
    model = window._v2_dyn_grid.grid_model()
    before = model.data(index, Qt.ItemDataRole.EditRole)
    assert not model.setData(index, "Unsaved change", Qt.ItemDataRole.EditRole)
    window._v2_dyn_grid.setCurrentIndex(index)
    qapp.clipboard().setText("Pasted change")
    window._v2_dyn_grid.paste_clipboard()
    assert model.data(index, Qt.ItemDataRole.EditRole) == before
    assert not runtime.mutations
    assert envelope.payload["rows"][0]["values"]["project_name"] == "Old"
    runtime.load_authoritative_snapshot = lambda _scope: envelope
    window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: not window._v2_cloud_showing_last_known and window._v2_cloud_loading_scope is None)
    assert _editable_index(window)[1]


def test_local_repaint_preserves_stale_warning_and_edit_block(loaded_window, qapp):
    window = loaded_window
    _stale_window(window, qapp)
    snapshot = window._v2_cloud_snapshot
    assert window._v2_cloud_page_unavailable_reason
    assert window._v2_repaint_current_authoritative_view()
    assert window._v2_cloud_showing_last_known
    assert window._v2_cloud_page_unavailable_reason
    assert window._v2_cloud_publication_error
    assert window._v2_cloud_snapshot is snapshot
    assert not _editable_index(window)[1]


def test_independent_window_keeps_last_known_out_of_fresh_authority(loaded_window, qapp):
    owner = loaded_window
    runtime, _envelope = _stale_window(owner, qapp)
    owner.show()
    owner._v2_top_toolbar.btn_open_independent.click()
    child = owner._v2_independent_views[0]
    try:
        assert child._v2_cloud_snapshot is not None
        assert child._v2_cloud_showing_last_known
        scope = child._v2_cloud_snapshot.scope
        assert child._v2_cloud_authority_state.current(scope) is None
        assert not _editable_index(child)[1]
        assert _wait_until(qapp, lambda: child._v2_cloud_loading_scope is None)
        assert not runtime.mutations
        # Only the child has a successful response. Making the shared transport
        # healthy would also let the owner's real recovery timer validate it.
        child._v2_cloud_runtime.load_authoritative_snapshot = lambda _scope: _envelope
        child._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: not child._v2_cloud_showing_last_known)
        assert child._v2_cloud_authority_state.current(scope) is child._v2_cloud_snapshot
        assert _editable_index(child)[1]
        owner_state = owner._v2_cloud_authority_state
        owner_generation = owner_state.current_generation(scope)
        owner._v2_cloud_read_recovery_timer.start(0)
        assert _wait_until(qapp, lambda: owner_state.current_generation(scope) > owner_generation
                           and owner._v2_cloud_loading_scope is None)
        assert owner._v2_cloud_showing_last_known  # Each window has its own validation state.
        assert not _editable_index(owner)[1]
    finally:
        child.close()
        assert _wait_until(qapp, lambda: not owner._v2_independent_views)


def test_readonly_business_rows_keep_local_download_checkboxes(qapp):
    from costflow.views.grid import Grid
    from tests.test_download_selection import _grid_row

    grid = Grid()
    grid.set_view_mode(ViewMode.FLOW)
    grid.set_rows([_grid_row(0), _grid_row(1)])
    grid.set_download_scope(("project", "revision"), complete=True)
    grid.set_download_mode(True)
    model = grid.grid_model()
    model.set_business_read_only(True)
    index = model.index(0, model.columnCount() - 1)
    try:
        assert model.flags(index) & Qt.ItemFlag.ItemIsUserCheckable
        assert model.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
        assert [row.row_id for row in grid.checked_download_rows()] == ["leaf-1"]
        assert model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        assert len(grid.checked_download_rows()) == 2
    finally:
        grid.close()

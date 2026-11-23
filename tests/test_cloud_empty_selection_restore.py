"""An empty selection must not inspect every business row during publication."""

import pytest
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QLineEdit

from costflow.app.controllers import cloud_authority
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until


def test_initial_cloud_publication_does_not_scan_rows_for_empty_selection(
    loaded_window, qapp, monkeypatch,
):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, flow_row_count=31)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_flow_group_by_cost_code = False
    grid = window._v2_dyn_grid
    grid.clearSelection()
    assert not cloud_authority._capture_cloud_grid_repaint_state(grid)["identity_candidates"]
    scans = []
    resets = []
    original = cloud_authority._cloud_grid_row_identity_candidates

    def observe(row):
        scans.append(row.row_id)
        return original(row)

    monkeypatch.setattr(cloud_authority, "_cloud_grid_row_identity_candidates", observe)
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    grid.grid_model().modelReset.connect(lambda: resets.append(True))
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window._v2_cloud_workers))
    assert len(window._v2_cloud_snapshot.rows) == 31
    assert grid.grid_model().rowCount() == 31
    assert grid.selectionModel().selectedIndexes() == []
    assert grid.verticalScrollBar().value() == 0
    assert resets, "The test must exercise actual authoritative model publication"
    assert scans == [], "An empty selection cannot match any row; do not scan the full table"


def test_existing_restore_preserves_business_alias_scroll_and_model(qapp):
    grid = Grid()
    grid.resize(800, 300)
    try:
        grid.show()
        rows = [GridRow(row_id=f"display-{index}", record_id=index + 1, level=0,
                        raw_cells={"entity_id": f"business-{index}"}) for index in range(80)]
        grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, flat_layout=True)
        qapp.processEvents()
        model = grid.grid_model()
        grid.selectionModel().select(model.index(40, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect)
        grid.verticalScrollBar().setValue(300)
        captured = cloud_authority._capture_cloud_grid_repaint_state(grid)
        assert captured["scroll"] == 300
        replacement = [GridRow(row_id=f"new-display-{index}", record_id=index + 1000, level=0,
                               raw_cells={"entity_id": f"business-{index}"}) for index in range(80)]
        grid.apply_authoritative_rows(rows=replacement, mode=ViewMode.FLOW, flat_layout=True)
        grid.clearSelection()
        grid.verticalScrollBar().setValue(0)
        current = grid.currentIndex()
        resets = []
        model.modelReset.connect(lambda: resets.append(True))
        cloud_authority._restore_cloud_grid_repaint_state(grid, captured)
        assert [index.row() for index in grid.selectionModel().selectedIndexes()] == [40]
        assert grid.verticalScrollBar().value() == 300
        assert grid.currentIndex() == current
        assert not resets
    finally:
        grid.close()
        grid.deleteLater()


@pytest.mark.parametrize("selected", [False, True])
def test_restore_keeps_focused_uncommitted_editor(qapp, selected):
    grid = Grid()
    grid.resize(1000, 300)
    try:
        grid.show()
        grid.activateWindow()
        row = GridRow(row_id="leaf", record_id=1, level=0, cells={"remark": "saved"},
                      raw_cells={"remark": "saved"}, editable_override={"remark"})
        grid.apply_authoritative_rows(rows=[row], mode=ViewMode.FLOW, flat_layout=True)
        model = grid.grid_model()
        column = next(i for i, item in enumerate(model.columns()) if item.key == "remark")
        index = model.index(0, column)
        grid.setCurrentIndex(index)
        grid.openPersistentEditor(index)
        qapp.processEvents()
        editor = grid.indexWidget(index)
        assert isinstance(editor, QLineEdit)
        editor.setText("uncommitted draft")
        editor.setFocus()
        qapp.processEvents()
        assert editor.hasFocus()
        edits = []
        grid.cellEdited.connect(lambda *args: edits.append(args))
        cloud_authority._restore_cloud_grid_repaint_state(grid, {
            "identity_candidates": ("row_id:leaf",) if selected else (), "scroll": 0,
        })
        assert grid.indexWidget(index) is editor
        assert editor.hasFocus()
        assert editor.text() == "uncommitted draft"
        assert model.data(index) == "saved"
        assert grid.currentIndex() == index
        assert not edits
    finally:
        grid.close()
        grid.deleteLater()

def test_restore_large_contiguous_selection_emits_once(qapp):
    from PyQt6.QtCore import QItemSelection, QItemSelectionModel

    grid = Grid()
    try:
        rows = [GridRow(row_id=f"row-{i}", record_id=i + 1, level=0) for i in range(1250)]
        grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, flat_layout=True)
        model = grid.grid_model()
        selected = grid.selectionModel()
        selected.select(QItemSelection(model.index(20, 0), model.index(1220, 1)),
                        QItemSelectionModel.SelectionFlag.ClearAndSelect)
        captured = cloud_authority._capture_cloud_grid_repaint_state(grid)
        selected.clearSelection()
        signals = []
        selected.selectionChanged.connect(lambda *args: signals.append(True))
        cloud_authority._restore_cloud_grid_repaint_state(grid, captured)
        assert len(signals) == 1
        assert [(r.top(), r.bottom(), r.left(), r.right()) for r in selected.selection()] == [(20, 1220, 0, 0)]
    finally:
        grid.close()
        grid.deleteLater()


def test_local_selection_transition_binds_source_target_order_and_selection(qtbot):
    grid = Grid()
    qtbot.addWidget(grid)
    rows = [GridRow(f"r{i}", i + 1, 0) for i in range(10)]
    target = rows[1::2]
    transitions = []
    model = grid.grid_model()
    selection = grid.selectionModel()

    def install(source):
        grid.apply_authoritative_rows(rows=source, mode=ViewMode.FLOW, flat_layout=True)

    def capture(index, destination):
        selection.select(model.index(index, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect)
        return cloud_authority._capture_cloud_grid_repaint_state(grid, target_rows=destination, transitions=transitions)

    install(rows)
    original = capture(3, target)
    install(target)
    cloud_authority._restore_cloud_grid_repaint_state(grid, original)
    assert [item.row() for item in selection.selectedIndexes()] == [1]
    install(rows)
    hit = capture(3, target)
    assert hit["restored_ranges"] == ((1, 1),)
    assert "restored_ranges" not in capture(5, target)
    assert "restored_ranges" not in capture(3, list(reversed(target)))
    install(target)
    cloud_authority._restore_cloud_grid_repaint_state(grid, hit)
    assert [item.row() for item in selection.selectedIndexes()] == [1]

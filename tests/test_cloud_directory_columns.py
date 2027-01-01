"""Verified directory metadata exposes fields without granting write permission."""
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from costflow.views.cloud_directory_columns import directory_columns
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode


@pytest.mark.parametrize("mode", [ViewMode.PROJECT_INFO, ViewMode.COST_SUMMARY])
def test_custom_columns_keep_value_and_only_declared_edit_capability(qtbot, mode):
    snapshot = SimpleNamespace(presentation={"metadata": {"custom_columns": [
        {"column_key": "custom_note", "label": "Synthetic note", "is_deleted": 0}]}})
    columns = directory_columns(snapshot, mode)
    grid = Grid()
    qtbot.addWidget(grid)
    row = GridRow("project-1", 1, level=0, cells={"custom_note": "Original"}, editable_override=set())
    grid.apply_authoritative_rows(rows=[row], mode=mode, columns=columns, flat_layout=True)
    model = grid.grid_model()
    index = model.index(0, next(i for i, column in enumerate(model.columns()) if column.key == "custom_note"))
    assert model.data(index) == "Original" and model._mode == mode and not model.matrix_mode()
    assert not model.flags(index) & Qt.ItemFlag.ItemIsEditable
    row.editable_override = {"custom_note"}
    grid.apply_authoritative_rows(rows=[row], mode=mode, columns=columns, flat_layout=True)
    assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert grid._footer_model.columns() == model.columns()
    hidden = directory_columns(snapshot, mode, {"custom_note"})
    grid.apply_authoritative_rows(rows=[row], mode=mode, columns=hidden, flat_layout=True)
    assert "custom_note" not in {column.key for column in model.columns()}

# Showing the editor schedules native header paints that need an isolated Qt event loop.
@pytest.mark.gate_b
@pytest.mark.parametrize("edited,writable", [(True, True), (False, True), (True, False)])
def test_project_cell_text_during_authoritative_row_update(qtbot, edited, writable):
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QLineEdit

    grid = Grid()
    qtbot.addWidget(grid)
    grid.show()
    field = "summary_area_type"

    def row(value, editable):
        return GridRow("project-1", 1, level=0, cells={field: value},
                       editable_override={field} if editable else set())

    grid.apply_authoritative_rows(rows=[row("living_area", True)], mode=ViewMode.COST_SUMMARY,
                                  flat_layout=True, frozen_count=0)
    model = grid.grid_model()
    index = model.index(0, next(i for i, col in enumerate(model.columns()) if col.key == field))
    grid.setCurrentIndex(index)
    grid.edit(index)
    editor = grid.indexWidget(index)
    assert isinstance(editor, QLineEdit)
    commits = []
    grid.cellEdited.connect(lambda *args: commits.append(args))
    if edited:
        editor.selectAll()
        QTest.keyClicks(editor, "building_area")
    grid.patch_authoritative_rows(rows=[row("updated_area", writable)])
    if edited and writable:
        assert editor.text() == "building_area"
        QTest.keyClick(editor, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bool(commits))
        assert commits == [("project-1", field, "updated_area", "building_area")]
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "building_area"
    else:
        assert editor.text() == "updated_area"
        assert not commits



@pytest.mark.gate_b
@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
@pytest.mark.parametrize("readonly_first", [False, True])
def test_text_submission_respects_edit_permission_at_enter(qtbot, key, readonly_first):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QLineEdit

    grid = Grid()
    qtbot.addWidget(grid)
    grid.show()
    field = "summary_area_type"
    row = GridRow("project-1", 1, level=0, cells={field: "living_area"}, editable_override={field})
    grid.apply_authoritative_rows(rows=[row], mode=ViewMode.COST_SUMMARY, flat_layout=True, frozen_count=0)
    model = grid.grid_model()
    index = model.index(0, next(i for i, col in enumerate(model.columns()) if col.key == field))
    grid.setCurrentIndex(index)
    grid.edit(index)
    editor = grid.indexWidget(index)
    assert isinstance(editor, QLineEdit)
    commits = []
    grid.cellEdited.connect(lambda *args: commits.append(args))
    editor.selectAll()
    QTest.keyClicks(editor, "building_area")
    if readonly_first:
        model.set_business_read_only(True)
    else:
        # A previous HTTP acknowledgement is queued while the user types.
        QTimer.singleShot(0, lambda: model.set_business_read_only(True))
    QTest.keyClick(editor, key)
    qtbot.waitUntil(lambda: not (model.flags(index) & Qt.ItemFlag.ItemIsEditable))
    qtbot.waitUntil(lambda: grid.indexWidget(index) is None)
    if readonly_first:
        assert not commits
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "living_area"
    else:
        assert commits == [("project-1", field, "living_area", "building_area")]
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "building_area"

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

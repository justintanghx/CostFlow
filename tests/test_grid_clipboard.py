from __future__ import annotations

import pytest
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QApplication

from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode


def _select(grid: Grid, cells: list[tuple[int, int]]) -> None:
    selection = grid.selectionModel()
    selection.clearSelection()
    for row, column in cells:
        selection.select(
            grid.grid_model().index(row, column),
            QItemSelectionModel.SelectionFlag.Select,
        )


@pytest.mark.parametrize("mode", [ViewMode.FLOW, ViewMode.COST_CODE])
def test_code_paste_uses_visible_rows_and_one_cloud_batch(qapp, mode, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.grid_columns import GridColumn

    grid = Grid()
    grid.set_view_mode(mode)
    grid.set_matrix_columns([GridColumn("recognized_cost_code", "Code", "flow", editable=True)])
    grid.set_rows([GridRow(f"row-{index}", index, 0, cells={"recognized_cost_code": "01-01-0010"},
        editable_override={"recognized_cost_code"}, raw_cells={"__cloud_authoritative": True}) for index in range(3)])
    grid.setRowHidden(1, True)
    grid.setCurrentIndex(grid.grid_model().index(0, 0))
    batches = []
    grid.cellsEdited.connect(batches.append)
    QApplication.clipboard().setText("０６－１１－００１０\n06–12–0010")
    grid.paste_clipboard()
    assert batches == [(("row-0", "recognized_cost_code", "01-01-0010", "06-11-0010"),
                        ("row-2", "recognized_cost_code", "01-01-0010", "06-12-0010"))]
    assert all(row.cells["recognized_cost_code"] == "01-01-0010" for row in grid.grid_model().rows())
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    QApplication.clipboard().setText("01-01-0010\n01-01-0010\n01-01-0010")
    grid.paste_clipboard()
    assert len(warnings) == 1 and len(batches) == 1
    grid.close()


def test_copy_selection_serializes_visual_merge_once_in_html_and_text(qapp) -> None:
    grid = Grid()
    grid.set_view_mode(ViewMode.COST_CODE)
    columns = {column.key: index for index, column in enumerate(grid.grid_model().columns())}
    code_col = columns["cc_code"]
    detail_col = columns["flow_detail"]
    rows = [
        GridRow(
            row_id=f"r{index}",
            record_id=index,
            level=1,
            cells={"cc_code": "04-42-0010 中文", "flow_detail": f"详情 {index + 1}"},
            merge_group="cc-a",
            shared_columns={"cc_code"},
        )
        for index in range(4)
    ]
    grid.set_rows(rows)
    grid._apply_spans()
    _select(grid, [(row, col) for row in range(4) for col in (code_col, detail_col)])

    grid.copy_selection()

    mime = QApplication.clipboard().mimeData()
    lines = mime.text().splitlines()
    assert lines[0] == "04-42-0010 中文\t详情 1"
    assert lines[1:] == ["\t详情 2", "\t详情 3", "\t详情 4"]
    assert mime.hasHtml()
    assert mime.html().count("04-42-0010 中文") == 1
    assert all(f"详情 {index}" in mime.html() for index in range(1, 5))


def test_copy_selection_handles_multiple_merge_groups_and_partial_cross_column_selection(
    qapp,
) -> None:
    grid = Grid()
    grid.set_view_mode(ViewMode.COST_CODE)
    columns = {column.key: index for index, column in enumerate(grid.grid_model().columns())}
    code_col = columns["cc_code"]
    detail_col = columns["flow_detail"]
    rows = []
    for index, (group, code) in enumerate(
        (("a", "A 中文"), ("a", "A 中文"), ("b", "B"), ("b", "B"))
    ):
        rows.append(
            GridRow(
                row_id=f"r{index}",
                record_id=index,
                level=1,
                cells={"cc_code": code, "flow_detail": f"D{index}"},
                merge_group=group,
                shared_columns={"cc_code"},
            )
        )
    grid.set_rows(rows)
    grid._apply_spans()
    _select(grid, [(row, col) for row in range(4) for col in (code_col, detail_col)])

    grid.copy_selection()

    assert QApplication.clipboard().text().splitlines() == [
        "A 中文\tD0",
        "\tD1",
        "B\tD2",
        "\tD3",
    ]

    _select(grid, [(1, code_col), (1, detail_col), (2, code_col), (2, detail_col)])
    grid.copy_selection()

    assert QApplication.clipboard().text().splitlines() == ["\tD1", "B\tD2"]
    assert QApplication.clipboard().mimeData().html().count("B") == 1

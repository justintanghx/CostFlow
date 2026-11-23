"""Selection sums use displayed numeric cells, independent of business rollups."""

import unittest

import pytest
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QLabel

# These are real widget/event-loop checks, including deferred widget deletion.
# Use the existing isolated Qt lane and let pytest-qt own QApplication.
pytestmark = [pytest.mark.gate_b, pytest.mark.usefixtures("qapp")]


def _model(row_values):
    m = QStandardItemModel(1, len(row_values))
    for c, v in enumerate(row_values):
        m.setItem(0, c, QStandardItem(str(v)))
    return m


class SelectionAmountValuesTest(unittest.TestCase):
    def test_selected_amount_columns_add_literally(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        columns = [GridColumn(key, key, "g", is_amount=True)
                   for key in ("flow_amount", "split_amount")]
        grid = Grid()
        grid.apply_state(rows=[GridRow(row_id="leaf", record_id=1, level=3,
                                      cells={"flow_amount": "6000", "split_amount": "4000"})],
                         matrix_columns=columns, mode=ViewMode.FLOW)
        model = grid.grid_model()
        values = MainWindow._selection_amount_values(model, [model.index(0, c) for c in range(2)], columns, grid)
        self.assertEqual(sum(values), 10000)

    def test_widget_model_sums_any_numeric(self):
        # cols=None(widget 视图: 付款/项目预算/指标) → 任何能解析的数字都计, 文本/破折号跳过。
        from costflow.app.main_window import MainWindow

        m = _model(["100.00", "abc", "1,234.56", "—", "$50", "12%"])
        idxs = [m.index(0, c) for c in range(6)]
        vals = MainWindow._selection_amount_values(m, idxs, None)
        self.assertEqual(sorted(vals), [12.0, 50.0, 100.0, 1234.56])  # abc/— 跳过; $ , % 去符号

    def test_main_grid_sums_selected_numeric_columns(self):
        # cols 非 None(主网格 GridModel) → 按显示数值累加，包括非金额数值列。
        from costflow.app.main_window import MainWindow
        from costflow.views.grid_columns import GridColumn

        m = _model(["100", "200", "300"])
        idxs = [m.index(0, c) for c in range(3)]
        cols = [
            GridColumn("a", "A", "g", is_amount=True),
            GridColumn("b", "B", "g", is_amount=False),  # 非金额数值列也计入
            GridColumn("c", "C", "g", is_amount=True),
        ]
        vals = MainWindow._selection_amount_values(m, idxs, cols)
        self.assertEqual(sorted(vals), [100.0, 200.0, 300.0])  # 包含 b=200

    def test_empty_selection(self):
        from costflow.app.main_window import MainWindow

        self.assertEqual(MainWindow._selection_amount_values(_model(["1"]), [], None), [])

    def test_grid_selection_skips_hidden_rows_and_dedupes_spans(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid_columns import GridColumn

        m = QStandardItemModel(3, 1)
        for r, v in enumerate(["100", "200", "300"]):
            m.setItem(r, 0, QStandardItem(v))

        class _Grid:
            def isRowHidden(self, row):
                return row == 1

            def isColumnHidden(self, _col):
                return False

            def span_origin_map(self):
                return {(2, 0): (0, 0)}

        idxs = [m.index(0, 0), m.index(1, 0), m.index(2, 0)]
        cols = [GridColumn("amount", "Amount", "g", is_amount=True)]

        vals = MainWindow._selection_amount_values(m, idxs, cols, _Grid())

        self.assertEqual(vals, [100.0])

    def test_grid_selection_covered_visible_cell_counts_origin_once(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid_columns import GridColumn

        m = QStandardItemModel(3, 1)
        for r, v in enumerate(["100", "200", "300"]):
            m.setItem(r, 0, QStandardItem(v))

        class _Grid:
            def isRowHidden(self, _row):
                return False

            def isColumnHidden(self, _col):
                return False

            def span_origin_map(self):
                return {(2, 0): (0, 0)}

        cols = [GridColumn("amount", "Amount", "g", is_amount=True)]

        vals = MainWindow._selection_amount_values(m, [m.index(2, 0)], cols, _Grid())

        self.assertEqual(vals, [100.0])

    def test_selected_parent_and_children_each_contribute(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        amount = GridColumn("split_amount", "Split amount", "g", is_amount=True)
        group = GridRow(
            row_id="code-01",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"split_amount": "100.00"},
            raw_cells={"split_amount": 100.0, "row_kind": "header"},
        )
        leaves = [
            GridRow(
                row_id="leaf-a",
                record_id=1,
                level=3,
                cells={"split_amount": "40.00"},
                raw_cells={"split_amount": 40.0, "row_kind": "detail"},
                parent_row_key="code-01",
            ),
            GridRow(
                row_id="leaf-b",
                record_id=2,
                level=3,
                cells={"split_amount": "60.00"},
                raw_cells={"split_amount": 60.0, "row_kind": "detail"},
                parent_row_key="code-01",
            ),
        ]
        grid = Grid()
        grid.apply_state(
            rows=[group, *leaves],
            matrix_columns=[amount],
            mode=ViewMode.COST_CODE,
        )
        indexes = [grid.grid_model().index(row, 0) for row in range(3)]

        values = MainWindow._selection_amount_values(
            grid.grid_model(), indexes, [amount], grid
        )

        self.assertEqual(values, [100.0, 40.0, 60.0])

    def test_selected_hierarchy_and_visible_total_cells_all_contribute(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        dynamic = GridColumn(
            "subject_dynamic_cost",
            "Dynamic cost",
            "g",
            is_amount=True,
        )
        rows = [
            GridRow(
                row_id="cc-01-00-0000",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"subject_dynamic_cost": "2,000.00"},
                raw_cells={
                    "cc_code": "01-00-0000",
                    "subject_dynamic_cost": 2000.0,
                    "row_kind": "header",
                },
                cost_code_level=1,
            ),
            GridRow(
                row_id="cc-01-10-0000",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"subject_dynamic_cost": "2,000.00"},
                raw_cells={
                    "cc_code": "01-10-0000",
                    "subject_dynamic_cost": 2000.0,
                    "row_kind": "header",
                },
                cost_code_level=2,
            ),
            GridRow(
                row_id="__totals__",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"subject_dynamic_cost": "2,000.00"},
                raw_cells={"subject_dynamic_cost": 2000.0},
            ),
        ]
        grid = Grid()
        grid.apply_state(
            rows=rows,
            matrix_columns=[dynamic],
            mode=ViewMode.COST_CODE,
        )
        grid.grid_model()._mode = ViewMode.COST_CODE

        selected_all = [grid.grid_model().index(row, 0) for row in range(3)]
        all_values = MainWindow._selection_amount_values(
            grid.grid_model(), selected_all, [dynamic], grid
        )
        l2_only = MainWindow._selection_amount_values(
            grid.grid_model(), [grid.grid_model().index(1, 0)], [dynamic], grid
        )

        self.assertEqual(all_values, [2000.0, 2000.0, 2000.0])
        self.assertEqual(l2_only, [2000.0])

    def test_selected_filtered_context_values_are_literal(self):
        from costflow.app.main_window import MainWindow
        from costflow.services.grid_filter_sort import CostCodeFilterScope
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        dynamic = GridColumn(
            "subject_dynamic_cost", "Dynamic cost", "g", is_amount=True
        )
        rows = [
            GridRow(
                row_id="cc-06-00-0000",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"subject_dynamic_cost": "2,000.00"},
                raw_cells={"cc_code": "06-00-0000", "row_kind": "header"},
                cost_code_level=1,
            ),
            GridRow(
                row_id="cc-06-11-0000",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"subject_dynamic_cost": "1,000.00"},
                raw_cells={"cc_code": "06-11-0000", "row_kind": "header"},
                cost_code_level=2,
            ),
            GridRow(
                row_id="cc-06-11-0010",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"subject_dynamic_cost": "1,000.00"},
                raw_cells={"cc_code": "06-11-0010", "row_kind": "header"},
                cost_code_level=3,
            ),
        ]
        grid = Grid()
        grid.apply_state(rows=rows, matrix_columns=[dynamic], mode=ViewMode.COST_CODE)
        model = grid.grid_model()
        model._mode = ViewMode.COST_CODE
        model._costflow_filter_scope = CostCodeFilterScope(
            kind="cost_code_subset",
            selected_root_ids=("cc-06-11-0000",),
            owner_row_ids=("cc-06-11-0000", "cc-06-11-0010"),
        )

        values = MainWindow._selection_amount_values(
            model,
            [model.index(row, 0) for row in range(model.rowCount())],
            [dynamic],
            grid,
        )

        self.assertEqual(values, [2000.0, 1000.0, 1000.0])

    def test_payment_widget_selection_includes_all_selected_measures(self):
        from PyQt6.QtWidgets import QTableView

        from costflow.app.main_window import MainWindow
        from costflow.services.payment_timeline import MonthlyPaymentTimeline
        from costflow.views.payment_widget import PaymentViewWidget

        timeline = MonthlyPaymentTimeline(
            project_id="P1",
            months=["24M4"],
            by_code={"A": {"24M4": 40.0}, "B": {"24M4": 60.0}},
            code_total={"A": 40.0, "B": 60.0},
        )
        widget = PaymentViewWidget()
        self.addCleanup(widget.deleteLater)
        widget.load({"P1": timeline})
        table = widget._tabs.widget(0).findChild(QTableView)
        model = table.model()
        indexes = [
            model.index(row, column)
            for row in range(model.rowCount())
            for column in range(model.columnCount())
        ]

        values = MainWindow._selection_amount_values(model, indexes, None, table)

        self.assertEqual(sorted(values), [40.0, 40.0, 60.0, 60.0, 100.0, 100.0])

    def test_unmerged_sibling_cells_count_independently(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        amount = GridColumn("flow_amount", "Flow amount", "g", is_amount=True)
        rows = [
            GridRow(
                row_id="leaf-a",
                record_id=7,
                level=3,
                cells={"flow_amount": "100.00"},
                raw_cells={
                    "flow_amount": 100.0,
                    "row_kind": "detail",
                    "source_key": "speed_lark",
                    "record_key": "record-7",
                },
                source_key="speed_lark",
                record_key="record-7",
            ),
            GridRow(
                row_id="leaf-b",
                record_id=7,
                level=3,
                cells={"flow_amount": "100.00"},
                raw_cells={
                    "flow_amount": 100.0,
                    "row_kind": "detail",
                    "source_key": "speed_lark",
                    "record_key": "record-7",
                },
                source_key="speed_lark",
                record_key="record-7",
            ),
        ]
        grid = Grid()
        grid.apply_state(rows=rows, matrix_columns=[amount], mode=ViewMode.FLOW)
        indexes = [grid.grid_model().index(row, 0) for row in range(2)]

        values = MainWindow._selection_amount_values(
            grid.grid_model(), indexes, [amount], grid
        )

        self.assertEqual(values, [100.0, 100.0])

    def test_flow_selection_adds_both_amount_columns(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        columns = [
            GridColumn("flow_amount", "Flow amount", "g", is_amount=True),
            GridColumn("split_amount", "Split amount", "g", is_amount=True),
        ]
        rows = [
            GridRow(
                row_id="leaf-a",
                record_id=7,
                level=3,
                cells={"flow_amount": "100.00", "split_amount": "40.00"},
                raw_cells={
                    "flow_amount": 100.0,
                    "split_amount": 40.0,
                    "source_key": "speed_lark",
                    "record_key": "record-7",
                },
                source_key="speed_lark",
                record_key="record-7",
            ),
            GridRow(
                row_id="leaf-b",
                record_id=7,
                level=3,
                cells={"flow_amount": "100.00", "split_amount": "60.00"},
                raw_cells={
                    "flow_amount": 100.0,
                    "split_amount": 60.0,
                    "source_key": "speed_lark",
                    "record_key": "record-7",
                },
                source_key="speed_lark",
                record_key="record-7",
            ),
        ]
        grid = Grid()
        grid.apply_state(rows=rows, matrix_columns=columns, mode=ViewMode.FLOW)
        grid.grid_model()._mode = ViewMode.FLOW
        indexes = [
            grid.grid_model().index(row, column)
            for row in range(2)
            for column in range(2)
        ]

        values = MainWindow._selection_amount_values(
            grid.grid_model(), indexes, columns, grid
        )

        self.assertEqual(values, [100.0, 40.0, 100.0, 60.0])

    def test_flow_selection_ignores_blank_cells(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        columns = [
            GridColumn("flow_amount", "Flow amount", "g", is_amount=True),
            GridColumn("split_amount", "Split amount", "g", is_amount=True),
        ]
        rows = [
            GridRow(
                row_id=f"leaf-{suffix}",
                record_id=7,
                level=3,
                cells={"flow_amount": "100.00", "split_amount": ""},
                raw_cells={
                    "flow_amount": 100.0,
                    "split_amount": "",
                    "source_key": "speed_lark",
                    "record_key": "record-7",
                },
                source_key="speed_lark",
                record_key="record-7",
            )
            for suffix in ("a", "b")
        ]
        grid = Grid()
        grid.apply_state(rows=rows, matrix_columns=columns, mode=ViewMode.FLOW)
        grid.grid_model()._mode = ViewMode.FLOW
        indexes = [
            grid.grid_model().index(row, column)
            for row in range(2)
            for column in range(2)
        ]

        values = MainWindow._selection_amount_values(
            grid.grid_model(), indexes, columns, grid
        )

        self.assertEqual(values, [100.0, 100.0])

    def test_fee_category_selection_includes_each_selected_numeric_cell(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn, ViewMode

        columns = [
            GridColumn("fee_budget_amount", "Budget", "g", is_amount=True),
            GridColumn(
                "fee_incurred_dynamic_cost", "Incurred", "g", is_amount=True
            ),
            GridColumn("fee_dynamic_cost", "Dynamic", "g", is_amount=True),
        ]
        group = GridRow(
            row_id="fee-labor",
            record_id=-1,
            level=0,
            is_group=True,
            cells={
                "fee_budget_amount": "40.00",
                "fee_incurred_dynamic_cost": "25.00",
                "fee_dynamic_cost": "",
            },
        )
        rows = [
            group,
            GridRow(
                row_id="fee-labor-01-00-0010",
                record_id=-1,
                level=1,
                parent_row_key=group.row_id,
                cells={
                    "fee_budget_amount": "15.00",
                    "fee_incurred_dynamic_cost": "10.00",
                    "fee_dynamic_cost": "",
                },
            ),
            GridRow(
                row_id="fee-labor-01-00-0020",
                record_id=-1,
                level=1,
                parent_row_key=group.row_id,
                cells={
                    "fee_budget_amount": "25.00",
                    "fee_incurred_dynamic_cost": "15.00",
                    "fee_dynamic_cost": "",
                },
            ),
        ]
        grid = Grid()
        grid.apply_state(rows=rows, matrix_columns=columns, mode=ViewMode.FEE_CATEGORY)
        grid.grid_model()._mode = ViewMode.FEE_CATEGORY
        indexes = [
            grid.grid_model().index(row, column)
            for row in range(len(rows))
            for column in range(3)
        ]

        values = MainWindow._selection_amount_values(
            grid.grid_model(), indexes, columns, grid
        )

        self.assertEqual(values, [40.0, 25.0, 15.0, 10.0, 25.0, 15.0])
        self.assertEqual(sum(values), 130.0)

    def test_v2_stats_entry_uses_visible_grid_cells_only(self):
        from costflow.app.main_window import MainWindow
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import GridColumn

        grid = Grid()
        cols = [GridColumn("amount", "Amount", "g", is_amount=True)]
        rows = []
        for r, v in enumerate(["100", "200", "300"]):
            row = GridRow(row_id=f"r{r}", record_id=r, level=0)
            row.cells["amount"] = v
            rows.append(row)
        grid.apply_state(rows=rows, matrix_columns=cols)
        grid.setSpan(0, 0, 3, 1)
        grid.setRowHidden(1, True)

        sm = grid.selectionModel()
        for r in range(3):
            sm.select(grid.grid_model().index(r, 0), QItemSelectionModel.SelectionFlag.Select)

        window = MainWindow.__new__(MainWindow)
        window.lbl_selection_stats = QLabel()

        MainWindow._v2_update_selection_stats(window, grid)

        text = window.lbl_selection_stats.text()
        self.assertIn("100.00", text)
        self.assertNotIn("600.00", text)




def test_disjoint_large_column_stats_match_visible_cells(qapp):
    from PyQt6.QtCore import QItemSelection

    from costflow.app.main_window import MainWindow
    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import GridColumn

    grid = Grid()
    try:
        rows = [GridRow(row_id=str(i), record_id=i, level=0, cells={"value": str(i)}) for i in range(1200)]
        grid.apply_state(rows=rows, matrix_columns=[GridColumn("value", "Value", "g")])
        grid.setRowHidden(2, True)
        model = grid.grid_model()
        selection = QItemSelection()
        for start, end in ((0, 550), (650, 1199)):
            selection.select(model.index(start, 0), model.index(end, 0))
        result = MainWindow._grid_selection_numbers(grid, model, selection)
        assert result == [float(i) for i in range(1200) if (i <= 550 or i >= 650) and i != 2]
    finally:
        grid.close()
        grid.deleteLater()

if __name__ == "__main__":
    unittest.main()


def test_large_header_selection_keeps_all_cells_and_native_resize(qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import GridColumn, ViewMode

    grid = Grid()
    qtbot.addWidget(grid)
    columns = [GridColumn(key, key, "g") for key in ("one", "two")]
    rows = [GridRow(str(i), i, 0) for i in range(512)]
    grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, columns=columns, flat_layout=True)
    grid.resize(640, 480)
    grid.show()
    header = grid.horizontalHeader()
    menu_keys = []
    grid.headerMenuRequested.connect(lambda key, pos: menu_keys.append(key))
    y = header.viewport().height() // 2
    x = header.sectionViewportPosition(1) + header.sectionSize(1) // 2
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, y))
    assert menu_keys == ["two"]
    assert {(ix.row(), ix.column()) for ix in grid.selectionModel().selectedIndexes()} == {
        (i, 1) for i in range(len(rows))
    }
    width = header.sectionSize(0)
    edge = QPoint(header.sectionViewportPosition(0) + width - 1, y)
    QTest.mousePress(header.viewport(), Qt.MouseButton.LeftButton, pos=edge)
    QTest.mouseMove(header.viewport(), edge + QPoint(18, 0))
    QTest.mouseRelease(header.viewport(), Qt.MouseButton.LeftButton, pos=edge + QPoint(18, 0))
    assert header.sectionSize(0) > width
    assert menu_keys == ["two"]

"""大改造III B1b-i: 主网格 GridModel 按各行 cost_code_level 计算 Excel 式折叠分组。

这一步只加"数据层"折叠计算(inert): 视图未设层级时分组为空、不折叠, 纵向表头退化为纯行号,
对既有视图零影响。视觉接线(OutlineHeader + 行隐藏)在 B1b-ii。
"""

import unittest

from PyQt6.QtCore import QPersistentModelIndex
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication

from costflow.views.grid import GridModel, GridRow

_app = QApplication.instance() or QApplication([])


def _row(rid: str, level: int) -> GridRow:
    return GridRow(row_id=rid, record_id=0, level=0, cost_code_level=level)


class GridOutlineModelTest(unittest.TestCase):
    def test_flat_delta_rejects_entire_invalid_batch_before_any_row_write(self):
        from dataclasses import replace

        model = GridModel()
        first, second = _row("first", 0), _row("second", 0)
        model.set_rows([first, second])
        changed = replace(first, cells={"remark": "new"})
        signals = QSignalSpy(model.dataChanged)
        for invalid in (_row("missing", 0), changed):
            with self.assertRaises(ValueError):
                model.replace_flat_rows_by_id([changed, invalid])
            self.assertIs(model.rows()[0], first)
            self.assertIs(model.rows()[1], second)
            self.assertEqual(len(signals), 0)

    def test_flat_delta_does_not_iterate_unchanged_rows(self):
        from dataclasses import replace

        model = GridModel()
        source = [_row(str(i), 0) for i in range(40000)]
        model.set_rows(source)
        class NoIteration(list):
            def __iter__(self):
                raise AssertionError("single-row delta scanned the complete model")
        model._rows = NoIteration(model._rows)
        changed = replace(source[20000], cells={"remark": "changed"})
        model.replace_flat_rows_by_id([changed])
        self.assertEqual(model.row_for_id("20000"), 20000)
        self.assertIsNone(model.row_for_id("missing"))
        self.assertIs(model._rows[20000], changed)
        self.assertIs(model._rows[39999], source[39999])

    def test_flat_delta_index_tracks_all_structural_publication_entries(self):
        from dataclasses import replace

        from costflow.views.grid_columns import ViewMode

        model = GridModel()
        a, b, c, d = [_row(identity, 0) for identity in "abcd"]
        model.set_state(rows=[a, b], mode=ViewMode.FLOW)
        model.append_flat_rows([c])
        changed_c = replace(c, cells={"remark": "appended"})
        model.replace_flat_rows_by_id([changed_c])
        self.assertIs(model.rows()[2], changed_c)
        model.reconcile_authoritative_rows([changed_c, a])
        changed_a = replace(a, cells={"remark": "moved"})
        model.replace_flat_rows_by_id([changed_a])
        self.assertIs(model.rows()[1], changed_a)
        with self.assertRaises(ValueError):
            model.replace_flat_rows_by_id([b])
        model.replace_flat_rows([b, d])
        changed_d = replace(d, cells={"remark": "replaced"})
        model.replace_flat_rows_by_id([changed_d])
        self.assertIs(model.rows()[1], changed_d)
        model.set_rows([a, a])
        with self.assertRaises(ValueError):
            model.replace_flat_rows_by_id([changed_a])
        model.set_state(rows=[d], mode=ViewMode.FLOW)
        model.replace_flat_rows_by_id([changed_d])
        self.assertIs(model.rows()[0], changed_d)
        model.append_flat_rows([d])
        with self.assertRaises(ValueError):
            model.replace_flat_rows_by_id([changed_d])

    def test_grid_reconciliation_retains_selected_identity_without_reset(self):
        from costflow.views.grid import Grid
        from costflow.views.grid_columns import ViewMode

        grid = Grid()
        try:
            a, x, b, y = _row("a", 1), _row("x", 2), _row("b", 1), _row("y", 2)
            grid.apply_authoritative_rows(rows=[a, x, b, y], mode=ViewMode.COST_CODE)
            model = grid.grid_model()
            grid.setCurrentIndex(model.index(1, 0))
            resets = QSignalSpy(model.modelReset)
            grid.reconcile_authoritative_rows(rows=[a, b, y, x])
            self.assertEqual(model.rows()[grid.currentIndex().row()].row_id, "x")
            self.assertEqual(grid.currentIndex().row(), 3)
            self.assertEqual(len(resets), 0)
        finally:
            grid.close()
            grid.deleteLater()

    def test_verified_reconciliation_preserves_indexes_outline_and_role_updates(self):
        from dataclasses import replace

        m = GridModel()
        a, x, b, y = _row("a", 1), _row("x", 2), _row("b", 1), _row("y", 2)
        m.set_rows([a, x, b, y])
        m.toggle_group(2)
        persistent = QPersistentModelIndex(m.index(1, 0))
        resets, moves, changes = QSignalSpy(m.modelReset), QSignalSpy(m.rowsMoved), QSignalSpy(m.dataChanged)
        edited = replace(x, cells={"recognized_cost_code": "02 Concrete"},
                         cell_backgrounds={"recognized_cost_code": "#c0ffc0"})
        m.reconcile_authoritative_rows([a, b, y, edited])
        self.assertEqual([row.row_id for row in m.rows()], ["a", "b", "y", "x"])
        self.assertTrue(persistent.isValid())
        self.assertEqual(persistent.row(), 3)
        self.assertEqual(m.rows()[persistent.row()].cells["recognized_cost_code"], "02 Concrete")
        self.assertIn(1, m._collapsed)
        self.assertEqual(len(resets), 0)
        self.assertEqual(len(moves), 1)
        self.assertEqual(changes[-1][2], [])
        removed = QPersistentModelIndex(m.index(2, 0))
        m.reconcile_authoritative_rows([a, b, _row("z", 2), edited])
        self.assertFalse(removed.isValid())
        self.assertTrue(persistent.isValid())
        self.assertEqual(persistent.row(), 3)
        before = m.rows()
        with self.assertRaises(ValueError):
            m.reconcile_authoritative_rows([a, b, b])
        self.assertEqual(m.rows(), before)
        self.assertEqual(len(resets), 0)

    def test_groups_from_levels(self):
        m = GridModel()
        # 层级: L1 / L2 / L3 / L1 → L1(行0) 收 1..2, L2(行1) 收 2..2。
        m.set_rows([_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)])
        self.assertEqual(m.outline_groups(), {0: (1, 2), 1: (2, 2)})
        self.assertEqual(m._levels, [1, 2, 3, 1])

    def test_toggle_only_switch_rows(self):
        m = GridModel()
        m.set_rows([_row("a", 1), _row("b", 2)])
        self.assertEqual(m.outline_groups(), {0: (1, 1)})
        self.assertTrue(m.toggle_group(0))  # 折叠
        self.assertIn(0, m._collapsed)
        self.assertFalse(m.toggle_group(0))  # 再切 → 展开
        self.assertNotIn(0, m._collapsed)
        self.assertFalse(m.toggle_group(1))  # 非开关行不动

    def test_no_levels_means_no_folding(self):
        m = GridModel()
        m.set_rows([_row("a", 0), _row("b", 0)])
        self.assertEqual(m.outline_groups(), {})
        # 同一行集刷新时保留本地折叠状态，避免用户刚折叠就自动展开。
        m.set_rows([_row("a", 1), _row("b", 2)])
        m.toggle_group(0)
        self.assertIn(0, m._collapsed)
        m.set_rows([_row("a", 1), _row("b", 2)])
        self.assertEqual(m._collapsed, {0})
        # 行身份真正变化时才清理不再有效的折叠状态。
        m.set_rows([_row("c", 1), _row("d", 2)])
        self.assertEqual(m._collapsed, set())


if __name__ == "__main__":
    unittest.main()

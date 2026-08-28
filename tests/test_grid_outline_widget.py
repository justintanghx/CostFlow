"""大改造III B1b-ii: 主网格 Excel 式 +/- 行折叠的控件级冒烟。

点纵向表头的折叠开关行 → 隐藏其子行, 主视图与冻结列视图同步; 无层级行的视图退化为纯行号、
不折叠、不崩。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import Grid, GridRow
from costflow.views.outline_header import OutlineHeader

_app = QApplication.instance() or QApplication([])


def _row(rid: str, level: int) -> GridRow:
    return GridRow(row_id=rid, record_id=0, level=0, cost_code_level=level)


class GridOutlineWidgetTest(unittest.TestCase):
    def test_vertical_header_is_outline(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        self.assertIsInstance(g.verticalHeader(), OutlineHeader)

    def test_toggle_hides_children_on_main_view(self):
        # 修#10 (2026-06-24): _frozen_view 自 2026-06-20 单控件 refactor 后永久隐藏, 折叠只需主视图
        # 生效即可 (冻结列由 paintEvent 原地画, 不读 _frozen_view 的 isRowHidden)。原断言
        # g._frozen_view.isRowHidden(1) 是在 pin 死视角的镜像行为, 已删 (默认 flag ON 跳过镜像)。
        g = Grid()
        self.addCleanup(g.deleteLater)
        g.set_rows([_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)])
        self.assertEqual(g._model.outline_groups(), {0: (1, 2), 1: (2, 2)})
        for r in range(4):
            self.assertFalse(g.isRowHidden(r))
        # 折叠 L1(行0) → 子行 1,2 在主视图隐藏
        g._on_outline_toggle(0)
        self.assertTrue(g.isRowHidden(1))
        self.assertTrue(g.isRowHidden(2))
        self.assertFalse(g.isRowHidden(3))  # 同级 L1 不受影响
        # 展开 → 恢复
        g._on_outline_toggle(0)
        self.assertFalse(g.isRowHidden(1))

    def test_toggle_mirrors_frozen_view_when_flag_off(self):
        # 修#10 回退验证: COSTFLOW_DROP_FROZEN_VIEW_MIRROR=0 时老镜像行为完整保留
        import importlib
        import os

        import costflow.views.grid as grid_mod

        os.environ["COSTFLOW_DROP_FROZEN_VIEW_MIRROR"] = "0"
        try:
            importlib.reload(grid_mod)
            g = grid_mod.Grid()
            self.addCleanup(g.deleteLater)
            g.set_rows(
                [
                    grid_mod.GridRow(row_id="a", record_id=0, level=0, cost_code_level=1),
                    grid_mod.GridRow(row_id="b", record_id=0, level=0, cost_code_level=2),
                    grid_mod.GridRow(row_id="c", record_id=0, level=0, cost_code_level=3),
                    grid_mod.GridRow(row_id="d", record_id=0, level=0, cost_code_level=1),
                ]
            )
            g._on_outline_toggle(0)
            # flag OFF → 镜像应生效
            self.assertTrue(g._frozen_view.isRowHidden(1))
        finally:
            os.environ.pop("COSTFLOW_DROP_FROZEN_VIEW_MIRROR", None)
            importlib.reload(grid_mod)

    def test_nested_collapse_independent(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        g.set_rows([_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)])
        # 先折叠 L2(行1) 收起行2, 再折叠 L1(行0) 收起行1-2, 展开 L1 后行2 仍因 L2 折叠而隐藏。
        g._on_outline_toggle(1)
        self.assertTrue(g.isRowHidden(2))
        g._on_outline_toggle(0)
        self.assertTrue(g.isRowHidden(1))
        self.assertTrue(g.isRowHidden(2))
        g._on_outline_toggle(0)  # 展开 L1
        self.assertFalse(g.isRowHidden(1))
        self.assertTrue(g.isRowHidden(2))  # L2 仍折叠 → 行2 仍隐藏

    def test_collapsed_row_survives_authoritative_repaint_by_stable_identity(self):
        from costflow.views.grid_columns import ViewMode

        g = Grid()
        self.addCleanup(g.deleteLater)
        rows = [_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)]
        g.apply_authoritative_rows(rows=rows, mode=ViewMode.COST_CODE)
        g._on_outline_toggle(0)
        self.assertTrue(g.isRowHidden(1))

        replacement = [_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)]
        g.apply_authoritative_rows(rows=replacement, mode=ViewMode.COST_CODE)

        self.assertIn(0, g._model._collapsed)
        self.assertTrue(g.isRowHidden(1))

    def test_collapsed_row_survives_loading_empty_then_authoritative_repaint(self):
        from costflow.views.grid_columns import ViewMode

        g = Grid()
        self.addCleanup(g.deleteLater)
        rows = [_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)]
        g.apply_authoritative_rows(rows=rows, mode=ViewMode.COST_CODE)
        g._on_outline_toggle(0)
        self.assertTrue(g.isRowHidden(1))

        # Cloud loading/error surfaces intentionally publish no business rows.
        # That transient state must not reset the user's local outline choice.
        g.apply_authoritative_rows(rows=[], mode=ViewMode.COST_CODE)
        g.apply_authoritative_rows(rows=list(rows), mode=ViewMode.COST_CODE)

        self.assertIn(0, g._model._collapsed)
        self.assertTrue(g.isRowHidden(1))

    def test_expanded_default_collapsed_row_survives_local_repaint(self):
        from costflow.views.grid_columns import ViewMode

        g = Grid()
        self.addCleanup(g.deleteLater)
        rows = [
            GridRow(
                row_id="a",
                record_id=0,
                level=0,
                cost_code_level=1,
                default_collapsed=True,
            ),
            _row("b", 2),
            _row("c", 1),
        ]
        g.set_view_mode(ViewMode.COST_CODE)
        g.set_rows(rows)
        self.assertTrue(g.isRowHidden(1))

        # The first click is an explicit local expansion.  Repainting the same
        # verified rows must not reapply the default and close it again.
        g._on_outline_toggle(0)
        self.assertFalse(g.isRowHidden(1))
        g.set_rows(list(rows))

        self.assertNotIn(0, g._model._collapsed)
        self.assertFalse(g.isRowHidden(1))

    def test_collapse_to_level(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        g.set_rows([_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)])
        g.collapse_to_level(2)  # 显示 L1/L2, 隐藏 L3
        self.assertFalse(g.isRowHidden(0))
        self.assertFalse(g.isRowHidden(1))
        self.assertTrue(g.isRowHidden(2))
        self.assertFalse(g.isRowHidden(3))
        g.collapse_to_level(1)  # 仅 L1
        self.assertTrue(g.isRowHidden(1))
        self.assertTrue(g.isRowHidden(2))
        self.assertFalse(g.isRowHidden(0))
        g.collapse_to_level(3)  # 全展开
        for r in range(4):
            self.assertFalse(g.isRowHidden(r))

    def test_collapse_to_level_noop_without_levels(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        g.set_rows([_row("a", 0), _row("b", 0)])
        g.collapse_to_level(1)  # 无层级 → 安全空操作
        self.assertFalse(g.isRowHidden(0))
        self.assertFalse(g.isRowHidden(1))

    def test_no_levels_no_folding_no_crash(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        g.set_rows([_row("a", 0), _row("b", 0)])
        self.assertEqual(g._model.outline_groups(), {})
        for r in range(2):
            self.assertFalse(g.isRowHidden(r))
        # 非开关行点纵向表头不动。
        g._on_outline_toggle(0)
        self.assertFalse(g.isRowHidden(0))


if __name__ == "__main__":
    unittest.main()

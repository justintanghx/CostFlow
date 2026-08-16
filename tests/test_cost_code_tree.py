"""科目视角重做 Step B 骨架: Cost Code 缩进树 (cost_code_level + 左侧折叠 + 显示缩进)。

每个码的小计行打 L1/L2/L3 层级, 明细/流程行更深(4) → compute_outline_groups 出嵌套可折叠组
(主 Grid 左侧 +/- 折叠, 默认全展开)。Cost Code 列只在显示态按层级缩进(编辑/裸值不变)。
"""

import unittest

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services.outline import compute_outline_groups
from costflow.split_engine import SplitEngine
from costflow.views.grid import Grid, GridModel
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context

_app = QApplication.instance() or QApplication([])


def _cc_index():
    return CostCodeIndex(
        [
            CostCodeEntry("06-00-0000", "Wood", desc_zh="木作", level=1),
            CostCodeEntry("06-11-0000", "Rough Carpentry", desc_zh="粗木", level=2),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry("06-11-0020", "Framing Material", desc_zh="框架材料", level=3),
        ]
    )


def _proj():
    return ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])


def _rec(rid, amount, code):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
        "sw_cost_code": code,
    }
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


class CostCodeTreeTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        self.recs = [_rec(70, "200", "06-11-0010"), _rec(71, "100", "06-11-0000")]
        for r in self.recs:
            self.eng.auto_split(r)

    def _rows(self):
        return build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
        )

    def test_header_levels(self):
        by_id = {r.row_id: r for r in self._rows()}
        self.assertEqual(by_id["cc-06-00-0000"].cost_code_level, 1)
        self.assertEqual(by_id["cc-06-11-0000"].cost_code_level, 2)
        self.assertEqual(by_id["cc-06-11-0010"].cost_code_level, 3)

    def test_detail_rows_deeper(self):
        # 流程行(level 4)比叶子(3)更深 → 折叠该码时一并收起。
        rows = self._rows()
        flow_levels = [r.cost_code_level for r in rows if not r.is_group and r.record_id >= 0]
        self.assertTrue(flow_levels)
        self.assertTrue(all(lv == 4 for lv in flow_levels), flow_levels)

    def test_outline_groups_nested(self):
        rows = self._rows()
        levels = [int(getattr(r, "cost_code_level", 0) or 0) for r in rows]
        groups = compute_outline_groups(levels)
        idx = {r.row_id: i for i, r in enumerate(rows)}
        # L1/L2/L3 小计行都是可折叠开关(下面有更深行)。
        self.assertIn(idx["cc-06-00-0000"], groups)
        self.assertIn(idx["cc-06-11-0000"], groups)
        self.assertIn(idx["cc-06-11-0010"], groups)
        # 折叠 L1 应覆盖到整段(含 L2/L3 及其明细)。
        s, e = groups[idx["cc-06-00-0000"]]
        self.assertLessEqual(s, idx["cc-06-11-0010"])
        self.assertGreaterEqual(e, idx["cc-06-11-0010"])

    def test_unclassified_summary_visible_when_collapsed_to_level_two(self):
        recs = [_rec(90, "50", "")]
        eng = SplitEngine(_proj(), self.idx)
        for rec in recs:
            eng.auto_split(rec)
        rows = build_rows(
            recs,
            eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
        )
        unclassified_idx = next(
            i
            for i, row in enumerate(rows)
            if row.raw_cells.get("cc_code")
            == "__costflow_bucket__:cost_code:uncategorized"
        )
        unclassified = rows[unclassified_idx]
        self.assertTrue(unclassified.is_group)
        self.assertEqual(unclassified.cost_code_level, 1)
        self.assertEqual(unclassified.cells.get("flow_amount"), "50.00")
        self.assertEqual(unclassified.cells.get("split_amount"), "50.00")

        grid = Grid()
        grid.set_view_mode(ViewMode.COST_CODE)
        grid.set_rows(rows)
        grid.collapse_to_level(2)

        self.assertFalse(grid.isRowHidden(unclassified_idx))
        detail_rows = [
            i
            for i, row in enumerate(rows)
            if row.record_id >= 0
            and row.raw_cells.get("cc_code")
            == "__costflow_bucket__:cost_code:uncategorized"
        ]
        self.assertTrue(detail_rows)
        self.assertTrue(all(grid.isRowHidden(i) for i in detail_rows))

    def test_display_indentation(self):
        model = GridModel()
        model.set_state(rows=self._rows(), mode=ViewMode.COST_CODE)
        cols = model.columns()
        cc = next(i for i, c in enumerate(cols) if c.key == "cc_code")
        rows = model.rows()
        l1 = next(i for i, r in enumerate(rows) if r.row_id == "cc-06-00-0000")
        l3 = next(i for i, r in enumerate(rows) if r.row_id == "cc-06-11-0010")
        disp = Qt.ItemDataRole.DisplayRole
        edit = Qt.ItemDataRole.EditRole
        l1_disp = str(model.data(model.index(l1, cc), disp))
        l3_disp = str(model.data(model.index(l3, cc), disp))
        self.assertFalse(l1_disp.startswith("　"))  # L1 不缩进
        self.assertTrue(l3_disp.startswith("　"))  # L3 缩进
        self.assertIn("06-11-0010", l3_disp)
        # 编辑态/裸值不带缩进(不影响筛选/编辑/导出)。
        self.assertFalse(str(model.data(model.index(l3, cc), edit)).startswith("　"))

    def test_level_backgrounds_clean_palette(self):
        # Step 2 配色(owner 2026-06-13: 商务蓝灰色阶, 一/二/三级一眼可分; L1 中蓝→叶子近白)。
        by_id = {r.row_id: r for r in self._rows()}
        self.assertEqual(by_id["cc-06-00-0000"].background, "#BFD2EA")  # L1 中蓝
        self.assertEqual(by_id["cc-06-11-0000"].background, "#DBE7F3")  # L2 浅蓝
        self.assertEqual(by_id["cc-06-11-0010"].background, "#F1F6FB")  # L3 极浅


if __name__ == "__main__":
    unittest.main()

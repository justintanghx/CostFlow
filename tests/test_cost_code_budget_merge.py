"""科目视角重做 Step B: 预算/动态合并单元格 + 预算明细默认收起可展开。

owner: 预算/动态是该码一个值, 纵向合并跨该码的多行流程显示。多条预算明细(1F/2F)放流程行之后,
做成「预算明细」子节默认收起、可点开对比。合计行不受新行污染(仍按小计行 own 求和)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid import GridModel
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import build_footer_row, build_rows, set_contract_match_context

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


def _amt(cell):
    return float((cell or "0").replace(",", ""))


class BudgetMergeTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 06-11-0010 两条流程 + 两条预算明细(1F 40000 / 2F 80000); 06-11-0020 单条预算。
        self.recs = [_rec(80, "200", "06-11-0010"), _rec(81, "150", "06-11-0010")]
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {
            "06-11-0010": [
                {"item": "1F", "budget": "40000"},
                {"item": "2F", "budget": "80000"},
            ],
            "06-11-0020": [{"item": "Mat", "budget": "50000"}],
        }

    def _rows(self):
        return build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=self.pbc,
        )

    def test_budget_merged_across_header_and_flow(self):
        by_id = {r.row_id: r for r in self._rows()}
        hdr = by_id["cc-06-11-0010"]
        self.assertEqual(hdr.span_overrides.get("bg_amount"), "bgcc-06-11-0010")
        flows = [
            r
            for r in self._rows()
            if r.record_id >= 0 and r.raw_cells.get("cc_code") == "06-11-0010"
        ]
        self.assertTrue(flows)
        for f in flows:
            self.assertEqual(f.span_overrides.get("bg_amount"), "bgcc-06-11-0010")

    def test_budget_detail_is_default_collapsed_subsection(self):
        rows = self._rows()
        by_id = {r.row_id: r for r in rows}
        tog = by_id.get("cc-06-11-0010-bgtoggle")
        self.assertIsNotNone(tog)  # 多条预算 → 有「预算明细」开关
        self.assertTrue(tog.default_collapsed)
        self.assertEqual(tog.cost_code_level, 4)
        self.assertEqual(by_id["cc-06-11-0010-bg-0"].cost_code_level, 5)  # 明细更深
        # GridModel: 该子节默认收起。
        m = GridModel()
        m.set_state(rows=rows, mode=ViewMode.COST_CODE)
        r2 = m.rows()
        ti = next(i for i, r in enumerate(r2) if r.row_id == "cc-06-11-0010-bgtoggle")
        self.assertIn(ti, m._collapsed)

    def test_flow_rows_before_budget_detail(self):
        rows = self._rows()
        ids = [r.row_id for r in rows]
        last_flow = max(i for i, r in enumerate(rows) if r.record_id >= 0)
        self.assertLess(last_flow, ids.index("cc-06-11-0010-bgtoggle"))

    def test_single_budget_no_toggle(self):
        # 单条预算 → 不出「预算明细」开关(小计行已完整显示)。
        ids = {r.row_id for r in self._rows()}
        self.assertNotIn("cc-06-11-0020-bgtoggle", ids)

    def test_parent_budget_toggle_group_isolated_from_children(self):
        # 自检边角: L2 父级自己有多条预算 + 自己的流程; 其「预算明细」开关组只含自己的明细行,
        # 不能把下面的 L3 子码块也吞进去折叠。
        from costflow.services.outline import compute_outline_groups

        idx = _cc_index()
        eng = SplitEngine(_proj(), idx)
        recs = [_rec(90, "300", "06-11-0000"), _rec(91, "200", "06-11-0010")]  # L2 流程 + L3 流程
        for r in recs:
            eng.auto_split(r)
        pbc = {"06-11-0000": [{"item": "a", "budget": "100"}, {"item": "b", "budget": "200"}]}
        rows = build_rows(
            recs,
            eng,
            idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=pbc,
        )
        ids = [r.row_id for r in rows]
        groups = compute_outline_groups([int(getattr(r, "cost_code_level", 0) or 0) for r in rows])
        tog = ids.index("cc-06-11-0000-bgtoggle")
        self.assertIn(tog, groups)
        s, e = groups[tog]
        for i in range(s, e + 1):  # 组内只有该 L2 的预算明细行
            self.assertTrue(ids[i].startswith("cc-06-11-0000-bg-"), ids[i])
        l3 = ids.index("cc-06-11-0010")  # L3 子块在 L2 预算明细组之外
        self.assertTrue(l3 < s or l3 > e)

    def test_footer_not_polluted_by_detail_rows(self):
        # 合计仍按小计行 own 预算去重求和: 06-11-0010=120000 + 06-11-0020=50000 = 170000,
        # 不把预算明细逐行(40000/80000)再加。
        rows = self._rows()
        footer = build_footer_row(rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE)
        self.assertEqual(_amt(footer.cells["bg_amount"]), 170000.0)


if __name__ == "__main__":
    unittest.main()

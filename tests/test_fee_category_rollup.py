"""Fee categories consume non-overlapping own facts, not source scope displays."""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context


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


class FeeCategoryRollupTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.eng = SplitEngine(_proj(), _cc_index())
        # 一条挂在二级父级 06-11-0000($100), 一条挂在三级叶子 06-11-0010($200)。
        self.r_parent = _rec(40, "100", "06-11-0000")
        self.r_leaf = _rec(41, "200", "06-11-0010")
        for r in (self.r_parent, self.r_leaf):
            self.eng.auto_split(r)
        # 预算: 二级段小计 600 + 三级明细 400 (二级是小计 → 去重只算三级 400)。
        self.pbc = {
            "06-11-0000": [{"budget": "600"}],
            "06-11-0010": [{"budget": "400"}],
        }

    def _fee_rows(self):
        rows = build_rows(
            [self.r_parent, self.r_leaf],
            self.eng,
            _cc_index(),
            view_mode=ViewMode.FEE_CATEGORY,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=self.pbc,
        )
        return {r.raw_cells.get("fee_cc_code"): r for r in rows if r.raw_cells.get("fee_cc_code")}

    def test_parent_code_with_data_now_shown_and_counted(self):
        by_code = self._fee_rows()
        self.assertIn("06-11-0000", by_code)  # bug②修复: 父级有数据 → 现在显示
        self.assertEqual(_amt(by_code["06-11-0000"].cells["fee_incurred_dynamic_cost"]), 100.0)

    def test_leaf_code_still_counted(self):
        by_code = self._fee_rows()
        self.assertIn("06-11-0010", by_code)
        self.assertEqual(_amt(by_code["06-11-0010"].cells["fee_incurred_dynamic_cost"]), 200.0)

    def test_budget_contributions_use_nearest_entered_scope_without_double_count(self):
        by_code = self._fee_rows()
        # Entered parent 600 owns this category envelope; child source 400 remains
        # in the input, but cannot add another overlapping 400 to its contribution.
        total_budget = sum(_amt(by_code[c].cells.get("fee_budget_amount"))
                           for c in by_code if c.startswith("06-11"))
        self.assertEqual(total_budget, 600.0)
        self.assertEqual(_amt(by_code["06-11-0000"].cells.get("fee_budget_amount")), 600.0)
        self.assertEqual(_amt(by_code["06-11-0010"].cells.get("fee_budget_amount")), 0.0)
        self.assertEqual(self.pbc, {"06-11-0000": [{"budget": "600"}],
                                    "06-11-0010": [{"budget": "400"}]})

    def test_dollar_prefixed_budget_parses_not_zero(self):
        """条18/19 原始根因(owner 提 3 次): owner 预算 Excel 金额带 $ + 千分位(如
        "$40,141.50"), 旧 _to_float 只去 "," 不去 "$" → 解析成 0 → 预算列恒空。锁死该修复:
        $/千分位/会计负括号 都能正确解析进 fee_budget_amount。"""
        self.pbc = {"06-11-0010": [{"budget": "$40,141.50"}]}
        by_code = self._fee_rows()
        self.assertAlmostEqual(_amt(by_code["06-11-0010"].cells.get("fee_budget_amount")), 40141.50)


if __name__ == "__main__":
    unittest.main()

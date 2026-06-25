"""SUMFIX 补完(owner 2026-06-12 复核发现 BUG-1): 科目视角 父级小计行 待发生/动态 也按层级求和。

旧 bug: 父级行 待发生 = max(0, 父级 own 预算[≈0] − 已发生) = 0 → 父级 动态成本 = Σ已发生(漏下级待发生)。
owner 口径: 待发生/动态 是「一级=Σ二级=Σ三级」的成本列(各列独立汇总)→ 父级 待发生 = Σ下级 待发生、
父级 动态 = Σ下级动态。叶子行(响应已发生手改)与合计行(按 own 求和, 不双计)不受影响。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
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


class ParentUnincurredRollupTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())  # 无合同 → 已发生 = 无合同叶子拆分
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 两叶子: 06-11-0010 流程 100 / 预算 1000; 06-11-0020 流程 50 / 预算 500。预算挂叶子, 父级无 own 预算。
        self.recs = [_rec(80, "100", "06-11-0010"), _rec(81, "50", "06-11-0020")]
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {
            "06-11-0010": [{"item": "L", "budget": "1000"}],
            "06-11-0020": [{"item": "M", "budget": "500"}],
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

    def _headers(self):
        return {r.raw_cells.get("cc_code"): r for r in self._rows() if r.is_group}

    def test_leaf_values_unchanged(self):
        by = self._headers()
        # 叶子: 已发生=流程, 待发生=预算−已发生, 动态=预算(现行 own 逻辑, 不变)。
        self.assertEqual(_amt(by["06-11-0010"].cells["subject_incurred_dynamic_cost"]), 100.0)
        self.assertEqual(_amt(by["06-11-0010"].cells["subject_unincurred_dynamic_cost"]), 900.0)
        self.assertEqual(_amt(by["06-11-0010"].cells["subject_dynamic_cost"]), 1000.0)
        self.assertEqual(_amt(by["06-11-0020"].cells["subject_unincurred_dynamic_cost"]), 450.0)
        self.assertEqual(_amt(by["06-11-0020"].cells["subject_dynamic_cost"]), 500.0)

    def test_l2_parent_rolls_unincurred_and_dynamic(self):
        # L2 父级 06-11-0000: 已发生=150, 待发生=900+450=1350(修复前=0), 动态=1500(修复前=150)。
        l2 = self._headers()["06-11-0000"]
        self.assertEqual(_amt(l2.cells["subject_incurred_dynamic_cost"]), 150.0)
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 1350.0)
        self.assertEqual(_amt(l2.cells["subject_dynamic_cost"]), 1500.0)

    def test_l1_parent_equals_sum_of_l2(self):
        # L1 父级 06-00-0000(仅一条 L2): 一级=Σ二级。
        l1 = self._headers()["06-00-0000"]
        self.assertEqual(_amt(l1.cells["subject_unincurred_dynamic_cost"]), 1350.0)
        self.assertEqual(_amt(l1.cells["subject_dynamic_cost"]), 1500.0)

    def test_footer_still_sums_own_no_double_count(self):
        # 合计行仍按各码 own 求和(=Σ叶子), 不因父级 rolled 显示而把 L1/L2/L3 重复相加。
        footer = build_footer_row(
            self._rows(), visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE
        )
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 150.0)
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 1350.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 1500.0)


class ParentBudgetChildIncurredTest(unittest.TestCase):
    """owner 2026-06-24 大改造: 旧条6方案①(父级 待发生 = max(0, 父预算 − 子已发生)) 已**退役**。
    新铁律: 「父级行 = 叶子行的待发生金额求和」。本测试场景: 预算挂父级 L2 (1000), 子级 L3 仅有花费 300。
    新行为: 子级无 own 预算 → 子级 待发生 = 空白; 父级 = Σ 子级 = 空白 (0)。
    owner 已明确接受此副作用 (合计可能 > 预算总额, 因预算挂错位是真实 Excel 数据形态)。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = CostCodeIndex(
            [
                CostCodeEntry("07-00-0000", "Thermal & Moisture", desc_zh="保温防潮", level=1),
                CostCodeEntry("07-24-0000", "EIFS", desc_zh="外墙抹灰系统", level=2),
                CostCodeEntry("07-24-0010", "EIFS Labor", desc_zh="抹灰人工", level=3),
            ]
        )
        self.eng = SplitEngine(_proj(), self.idx)
        self.recs = [_rec(90, "300", "07-24-0010")]  # 花费记在子级 L3
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {"07-24-0000": [{"item": "EIFS", "budget": "1000"}]}  # 预算挂父级 L2

    def _headers(self):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=self.pbc,
        )
        return {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}

    def test_child_leaf_no_unincurred_when_no_own_budget(self):
        # 子级叶子: 无 own 预算 → 待发生=空白(严格 > 不成立)。
        leaf = self._headers()["07-24-0010"]
        self.assertEqual(_amt(leaf.cells["subject_incurred_dynamic_cost"]), 300.0)
        self.assertEqual(_amt(leaf.cells["subject_unincurred_dynamic_cost"]), 0.0)

    def test_parent_unincurred_is_blank_no_leaves_have_budget(self):
        # owner 2026-06-24 新规则: 父级 = Σ 叶子。叶子无 own 预算 → 父级 待发生 = 空白 (0)。
        # 父级 own 预算 1000 不再像旧条6方案①那样被父级独占显示, 因 owner 已退役净额口径。
        l2 = self._headers()["07-24-0000"]
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 0.0)
        self.assertEqual(_amt(l2.cells["subject_incurred_dynamic_cost"]), 300.0)

    def test_l1_unincurred_blank_from_strict_leaf_sum(self):
        # L1 = Σ 后代叶子 = 0 (无叶子有预算)
        l1 = self._headers()["07-00-0000"]
        self.assertEqual(_amt(l1.cells["subject_unincurred_dynamic_cost"]), 0.0)


if __name__ == "__main__":
    unittest.main()

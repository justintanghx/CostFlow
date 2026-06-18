"""费用类别视角 合计行去重 (owner 2026-06-17 报障): footer 只加「明细码」叶子行, 不把类别小计行
(人工费/材料费/分包商/其他)再相加。

修前: build_footer_row 无 FEE_CATEGORY 分支 → 类别小计行(is_group, =Σ其明细)与明细行都被加进合计
→ 翻倍。修后: FEE_CATEGORY 跳过 is_group 类别行, Σ 明细 = 权威总额。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import build_footer_row, build_rows, set_contract_match_context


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


class FeeCategoryFooterTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 三个码: 0010=200(人工), 0020=150(材料), 0000=100(父级 own)。叶子合计 = 450。
        self.recs = [
            _rec(60, "200", "06-11-0010"),
            _rec(61, "150", "06-11-0020"),
            _rec(62, "100", "06-11-0000"),
        ]
        for r in self.recs:
            self.eng.auto_split(r)

    def _rows_and_footer(self, pbc=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.FEE_CATEGORY,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=pbc or {},
        )
        footer = build_footer_row(
            rows, visible_columns(ViewMode.FEE_CATEGORY), ViewMode.FEE_CATEGORY
        )
        return rows, footer

    def test_has_category_subtotal_and_leaf_rows(self):
        # 前置: 确实存在类别小计行(is_group)+ 明细叶子行, 否则测不到去重。
        rows, _ = self._rows_and_footer()
        self.assertTrue(any(r.is_group for r in rows))  # 类别小计行
        self.assertTrue(any(not r.is_group for r in rows))  # 明细叶子行

    def test_incurred_footer_not_doubled(self):
        _rows, footer = self._rows_and_footer()
        # 已发生合计 = Σ 明细 = 200+150+100 = 450(不是含类别小计的翻倍 900)。
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 450.0)

    def test_dynamic_footer_not_doubled(self):
        _rows, footer = self._rows_and_footer()
        # 无预算 → 待发生 0 → 动态 = 已发生 = 450(非 900)。
        self.assertEqual(_amt(footer.cells["fee_dynamic_cost"]), 450.0)

    def test_footer_equals_sum_of_leaf_rows(self):
        # 通用守护: 合计 == Σ 明细叶子行(类别小计行不计)。
        rows, footer = self._rows_and_footer()
        leaf_sum = sum(
            _amt(r.cells.get("fee_incurred_dynamic_cost"))
            for r in rows
            if not r.is_group and r.row_id != "__totals__"
        )
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), leaf_sum)

    def test_budget_footer_deduped_and_not_doubled(self):
        # 段小计预算 600(下有明细 400+200)→ 明细去重后叶子预算 = 400+200+0 = 600;
        # 合计取明细 600, 不再加类别小计(否则 1200)。
        pbc = {
            "06-11-0000": [{"budget": "600"}],
            "06-11-0010": [{"budget": "400"}],
            "06-11-0020": [{"budget": "200"}],
        }
        _rows, footer = self._rows_and_footer(pbc)
        self.assertEqual(_amt(footer.cells["fee_budget_amount"]), 600.0)


class FeeCategoryFooterReconcileTest(unittest.TestCase):
    """G3(owner 2026-06-18, 560/S0042 报障): 费用类别合计 待发生/动态 不再 Σ各码 own 致虚高,
    改与科目视角同口径对账(待发生=max(0,预算总额−已发生), 动态=已发生+待发生), 两视角合计逐项一致。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        # 已发生落**父级** 06-11-0000(100); 预算挂**叶子** 06-11-0010(400)。
        # 旧逻辑: 叶子待发生 own=400(那笔 100 没抵减)→ Σown=400 虚高。
        self.recs = [_rec(70, "100", "06-11-0000")]
        self.eng = SplitEngine(_proj(), self.idx)
        for r in self.recs:
            self.eng.auto_split(r)

    def _footer(self, budget_grand_total=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.FEE_CATEGORY,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code={"06-11-0010": [{"budget": "400"}]},
        )
        return build_footer_row(
            rows,
            visible_columns(ViewMode.FEE_CATEGORY),
            ViewMode.FEE_CATEGORY,
            budget_grand_total=budget_grand_total,
        )

    def test_unincurred_reconciled_not_sum_of_own(self):
        footer = self._footer()
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 100.0)
        self.assertEqual(_amt(footer.cells["fee_budget_amount"]), 400.0)
        # max(0, 400 − 100) = 300, 不是 Σown 待发生 400(叶子拿不到父级已发生抵减时的虚高)。
        self.assertEqual(_amt(footer.cells["fee_unincurred_dynamic_cost"]), 300.0)
        self.assertEqual(_amt(footer.cells["fee_dynamic_cost"]), 400.0)
        # G2: 预算超支 = 动态400 − 预算400 = 0(未超支)。
        self.assertEqual(_amt(footer.cells["fee_budget_overrun"]), 0.0)

    def test_budget_anchored_to_grand_total_matches_subject(self):
        # 传 budget_grand_total(Excel 权威合计)→ 费用类别预算合计锚定它(与科目同一源), 待发生据它对账。
        footer = self._footer(budget_grand_total=1000.0)
        self.assertEqual(_amt(footer.cells["fee_budget_amount"]), 1000.0)
        self.assertEqual(_amt(footer.cells["fee_unincurred_dynamic_cost"]), 900.0)
        self.assertEqual(_amt(footer.cells["fee_dynamic_cost"]), 1000.0)


if __name__ == "__main__":
    unittest.main()

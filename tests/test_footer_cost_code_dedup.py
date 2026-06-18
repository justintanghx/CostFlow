"""科目视角 合计行去重 (owner 2026-06-12): footer 按各码 own 求和, 不把 L1/L2/L3 小计行重复相加。

修前: build_footer_row 对 subject_*/bg_amount 把所有 is_group 小计行(一级+二级+三级)直接相加
→ 翻倍(L1 整 division + L2 整段 + L3 各自, 层层重复)。修后: 用每个 header 存的 __footer_own
(该码 own、预算去重)求和 → Σ own = 权威总额。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid import GridRow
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


class FooterCostCodeDedupTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 三级 0010=200, 三级 0020=150, 二级父级 0000=100(own)。总 own = 450。
        self.recs = [
            _rec(60, "200", "06-11-0010"),
            _rec(61, "150", "06-11-0020"),
            _rec(62, "100", "06-11-0000"),
        ]
        for r in self.recs:
            self.eng.auto_split(r)

    def _footer(self, pbc=None, overrides=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=pbc or {},
            analysis_overrides=overrides or {},
        )
        # 前置确认 L1/L2/L3 小计行都渲染了(否则测不到去重)。
        group_codes = {r.raw_cells.get("cc_code") for r in rows if r.is_group}
        assert {"06-00-0000", "06-11-0000", "06-11-0010", "06-11-0020"} <= group_codes, group_codes
        return build_footer_row(rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE)

    def test_incurred_footer_is_sum_of_own(self):
        footer = self._footer()
        # Σ own 已发生 = 200+150+100 = 450, 不是 L1(450)+L2(450)+L3(200)+L3(150)=1250。
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 450.0)

    def test_dynamic_footer_is_sum_of_own(self):
        footer = self._footer()
        # 无预算 → 待发生 0 → 动态 = 已发生 = 450。
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 450.0)

    def test_split_amount_footer_unchanged_correct(self):
        footer = self._footer()
        # 识别拆分金额合计本就按叶子数据行求和(非小计行)→ 450, 不受本次改动影响。
        self.assertEqual(_amt(footer.cells["split_amount"]), 450.0)

    def test_parent_override_not_double_counted(self):
        # 自检: 给二级父级 06-11-0000 的已发生设手改覆盖(9999), footer 不能把它当 own 又与
        # 子码 own 相加(否则 9999+200+150 双计)。父级覆盖只影响其 rolled 小计显示, 不进合计;
        # 合计仍 = 各码 raw own = 100(父级own)+200+150 = 450。
        footer = self._footer(
            overrides={"cc-06-11-0000": {"subject_incurred_dynamic_cost": "9999"}}
        )
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 450.0)

    def test_leaf_override_reflected_in_footer(self):
        # 对照: 叶子码覆盖应进合计(叶子 own=rolled)。0010 改 500 → 500+150+100 = 750。
        footer = self._footer(overrides={"cc-06-11-0010": {"subject_incurred_dynamic_cost": "500"}})
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 750.0)

    def test_budget_footer_deduped(self):
        # 二级段小计预算 600(下有三级明细 400+200)→ 合计取明细 600, 不把段小计再加(否则 1200)。
        pbc = {
            "06-11-0000": [{"budget": "600"}],
            "06-11-0010": [{"budget": "400"}],
            "06-11-0020": [{"budget": "200"}],
        }
        footer = self._footer(pbc)
        self.assertEqual(_amt(footer.cells["bg_amount"]), 600.0)


class FooterUnincurredReconcileTest(unittest.TestCase):
    """#10(owner 2026-06-18, 899 报障: 待发生 53.3万 > 预算 28.46万 = 不可能): 合计行待发生应
    = max(0, 预算总额 − 已发生总额), 而非 Σ各码 own 待发生(预算挂叶子、已发生按识别落父级时,
    叶子的「预算−已发生」抵不到那笔父级已发生 → Σown 虚高甚至超预算总额)。"""

    def _mkrow(self, rid, inc, uninc, bg):
        r = GridRow(row_id=rid, record_id=-1, level=0, is_group=True)
        r.raw_cells["__footer_own"] = {
            "subject_incurred_dynamic_cost": inc,
            "subject_unincurred_dynamic_cost": uninc,
            "bg_amount": bg,
        }
        r.cells["subject_incurred_dynamic_cost"] = f"{inc:.2f}"
        r.cells["subject_unincurred_dynamic_cost"] = f"{uninc:.2f}"
        r.cells["bg_amount"] = f"{bg:.2f}"
        return r

    def test_footer_unincurred_is_budget_minus_incurred(self):
        # 父级 06-11-0000 已发生 100(识别落父级); 叶子 06-11-0010 预算 400、自身无已发生 → own待发生 400。
        # 旧逻辑 footer 待发生 = Σown = 0+400 = 400(那笔 100 已发生没抵减叶子预算 → 虚高)。
        # 修复后 = max(0, 预算总额 400 − 已发生 100) = 300; 动态 = 100 + 300 = 400。
        rows = [
            self._mkrow("cc-06-11-0000", 100.0, 0.0, 0.0),
            self._mkrow("cc-06-11-0010", 0.0, 400.0, 400.0),
        ]
        footer = build_footer_row(rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE)
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 100.0)
        self.assertEqual(_amt(footer.cells["bg_amount"]), 400.0)
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 300.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 400.0)
        # G2: 预算超支 = 合计动态 − 合计预算 = 400 − 400 = 0(未超支)。
        self.assertEqual(_amt(footer.cells["subject_budget_overrun"]), 0.0)

    def test_footer_unincurred_anchored_to_budget_grand_total(self):
        # 无表头筛选时控制器传 budget_grand_total(Excel 权威合计)→ 待发生按它对账。
        # 复刻 899: 预算 284606 / 已发生 174052 → 待发生 110554(owner 期望 ~11万), 动态 = 284606。
        rows = [self._mkrow("cc-A", 174052.0, 0.0, 0.0)]
        footer = build_footer_row(
            rows,
            visible_columns(ViewMode.COST_CODE),
            ViewMode.COST_CODE,
            budget_grand_total=284606.0,
        )
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 110554.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 284606.0)

    def test_footer_overbudget_clamps_unincurred_to_zero(self):
        # 已发生 > 预算 → 待发生 0(不为负), 动态 = 已发生(不凭空缩到预算)。
        rows = [self._mkrow("cc-A", 500.0, 0.0, 300.0)]
        footer = build_footer_row(rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE)
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 0.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 500.0)
        # G2: 已发生500 > 预算300 → 预算超支 = 500 − 300 = 200。
        self.assertEqual(_amt(footer.cells["subject_budget_overrun"]), 200.0)


if __name__ == "__main__":
    unittest.main()

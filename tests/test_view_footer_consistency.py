"""P1 财务唯一口径(owner 2026-06-20): 各视角合计行 == 「当前展示」状态栏(承诺口径)。

真实库(S0042 / 560 Madrone)曾出现「费用类别合计 已发生 534,257.35 ≠ 状态栏 555,961.37」,
差 21,704.02 = 费用类别逐码路径**整桶丢掉了未识别码/空码叶子**(只迭代 cost_codes.ordered, 不迭代
extras), 而科目视角/状态栏迭代 ordered+extras 全包含。本测试守护两层修复:

- **A4 覆盖**: 费用类别 / subject_amounts_by_code 改按 iter_order(ordered+extras)迭代 → 未识别/空码
  叶子不再消失(归入「其他费用」)。空台账场景下 费用类别合计 == 科目合计 == Σ 全部叶子。
- **A2 锚定**: build_footer_row 接 incurred_grand_total(范围级承诺口径, 与状态栏同源) → 合计行已发生
  直接 == 它, 不靠逐码相加(逐码会漏叶子 / 合同跨码取大虚高)。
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


class FeeCategoryIncludesUnmatchedTest(unittest.TestCase):
    """A4: 未识别码(不在字典) + 空码 叶子不再从费用类别消失 → 与科目合计 / Σ叶子 一致。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        self.recs = [
            _rec(1, "200", "06-11-0010"),  # 字典码(人工)
            _rec(2, "150", "06-11-0020"),  # 字典码(材料)
            _rec(3, "90", "99-9999"),  # 未识别码(不在字典) → 旧版被费用类别丢
            _rec(4, "60", ""),  # 空 Cost Code → 旧版被费用类别丢
        ]
        for r in self.recs:
            self.eng.auto_split(r)

    def _footer(self, mode):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=mode,
            project_resolver=ProjectResolver(_proj()),
        )
        return rows, build_footer_row(rows, visible_columns(mode), mode)

    def test_fee_category_includes_unmatched_and_blank(self):
        _rows, footer = self._footer(ViewMode.FEE_CATEGORY)
        # Σ 全部叶子 = 200+150+90+60 = 500(含未识别 90 + 空码 60, 旧版整桶丢这 150)。
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 500.0)

    def test_fee_category_matches_cost_code_footer(self):
        # 通用守护(owner 报障核心): 费用类别合计已发生 == 科目视角合计已发生(同口径, 不丢叶子)。
        _r1, fee = self._footer(ViewMode.FEE_CATEGORY)
        _r2, cc = self._footer(ViewMode.COST_CODE)
        self.assertEqual(
            _amt(fee.cells["fee_incurred_dynamic_cost"]),
            _amt(cc.cells["subject_incurred_dynamic_cost"]),
        )

    def test_unmatched_row_visible_in_fee_category(self):
        # 未识别/空码归入「其他费用」类别, 明细行可见(不再静默丢钱)。
        rows, _footer = self._footer(ViewMode.FEE_CATEGORY)
        other_detail = sum(
            _amt(r.cells.get("fee_incurred_dynamic_cost"))
            for r in rows
            if not r.is_group and r.cells.get("fee_category") == "其他费用"
        )
        self.assertEqual(other_detail, 150.0)  # 90 + 60


class IncurredAnchorTest(unittest.TestCase):
    """A2: 传 incurred_grand_total → 合计行已发生直接锚定它(与状态栏 by construction)。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        self.recs = [_rec(1, "200", "06-11-0010"), _rec(2, "150", "06-11-0020")]
        for r in self.recs:
            self.eng.auto_split(r)

    def _footer(self, mode, **kw):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=mode,
            project_resolver=ProjectResolver(_proj()),
        )
        return build_footer_row(rows, visible_columns(mode), mode, **kw)

    def test_cost_code_incurred_anchored(self):
        # 逐码 Σ = 350; 锚 = 555,961.37(模拟整项目桶承诺口径)→ 合计直接显示锚值, 不是 350。
        footer = self._footer(ViewMode.COST_CODE, incurred_grand_total=555961.37)
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 555961.37)

    def test_fee_category_incurred_anchored(self):
        footer = self._footer(ViewMode.FEE_CATEGORY, incurred_grand_total=555961.37)
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 555961.37)

    def test_no_anchor_falls_back_to_sum(self):
        # 无锚(如有表头筛选)→ 退回逐码可见子集求和(零回归)。
        footer = self._footer(ViewMode.COST_CODE)
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 350.0)

    def test_anchored_unincurred_reconciles_to_budget(self):
        # 待发生 = max(0, 预算总额 − 已发生锚); 动态 = 已发生 + 待发生。
        footer = self._footer(
            ViewMode.COST_CODE, budget_grand_total=1000.0, incurred_grand_total=600.0
        )
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 600.0)
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 400.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 1000.0)


if __name__ == "__main__":
    unittest.main()

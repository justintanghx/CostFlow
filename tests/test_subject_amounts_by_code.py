"""大改造III C2 地基: subject_amounts_by_code(科目口径逐码预算/动态, 付款+指标共用)。

只验证封装行为(只含叶子码 / 结构 / 委托 subject_amounts_for_code); 金额计算本身由科目/费用类别
视角的既有测试覆盖。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.views.presenter import subject_amounts_by_code


class SubjectAmountsByCodeTest(unittest.TestCase):
    def test_leaf_codes_zero_when_no_data(self):
        idx = CostCodeIndex(
            [CostCodeEntry("01-11-0010", "钢筋"), CostCodeEntry("02-22-0020", "混凝土")]
        )
        out = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertEqual(set(out), {"01-11-0010", "02-22-0020"})
        row = out["01-11-0010"]
        self.assertEqual(row["budget"], 0)
        self.assertEqual(row["dynamic"], 0)
        self.assertFalse(row["has_budget"])
        self.assertEqual(row["desc"], "钢筋")

    def test_parent_code_excluded(self):
        # 一级码 01-00-0000 因存在三级子 01-11-0010 → 父码, 不出现(叶子去重)。
        idx = CostCodeIndex(
            [CostCodeEntry("01-00-0000", "总则"), CostCodeEntry("01-11-0010", "钢筋")]
        )
        out = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertNotIn("01-00-0000", out)
        self.assertIn("01-11-0010", out)

    def test_fee_category_attached(self):
        # 复核修: 每码挂费用类别(供成本报告饼图冻结)。无合同 → 按码: 0010+labor=人工。
        idx = CostCodeIndex([CostCodeEntry("01-11-0010", "Framing Labor")])
        out = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertEqual(out["01-11-0010"]["fee_category"], "人工费")


if __name__ == "__main__":
    unittest.main()

"""Cost Code 层级汇总引擎 (owner 2026-06-12 报严重求和 bug 后的统一修法)。

规则(owner 拍板): 一级=Σ二级, 二级=Σ三级, 三级=自己的取数行(拆分行+无需拆分行);
直接挂在父级(一/二级)的数据也算进该父级; 各成本列独立纯求和; 预算不参与(不传进来)。
"""

import unittest

from costflow.cost_rollup import budget_leaf_codes, code_ancestors, hierarchy_rollup


class CodeAncestorsTest(unittest.TestCase):
    def test_l3_has_l2_and_l1(self):
        self.assertEqual(code_ancestors("09-02-0010"), ["09-02-0000", "09-00-0000"])

    def test_l2_has_l1_only(self):
        self.assertEqual(code_ancestors("09-02-0000"), ["09-00-0000"])

    def test_l1_has_none(self):
        self.assertEqual(code_ancestors("09-00-0000"), [])

    def test_nonstandard_code_standalone(self):
        self.assertEqual(code_ancestors("(未分类)"), [])
        self.assertEqual(code_ancestors(""), [])
        self.assertEqual(code_ancestors("MISC"), [])


class HierarchyRollupTest(unittest.TestCase):
    def test_three_levels_sum(self):
        # 三级=自己; 二级=Σ三级+自己; 一级=Σ二级+自己。
        own = {
            "09-02-0010": {"incurred": 10.0},
            "09-02-0020": {"incurred": 5.0},
            "09-02-0000": {"incurred": 3.0},  # 直接挂在二级
            "09-00-0000": {"incurred": 1.0},  # 直接挂在一级
        }
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["09-02-0010"]["incurred"], 10.0)  # 三级=自己
        self.assertEqual(rolled["09-02-0020"]["incurred"], 5.0)
        self.assertEqual(rolled["09-02-0000"]["incurred"], 18.0)  # 3 + 10 + 5
        self.assertEqual(rolled["09-00-0000"]["incurred"], 19.0)  # 1 + 18

    def test_parent_attached_data_counted(self):
        # 只有挂在父级的数据, 没有任何三级 → 父级仍要算上自己的(bug2: 以前被丢)。
        own = {"06-11-0000": {"x": 1818737.42}, "06-00-0000": {"x": 100.0}}
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["06-11-0000"]["x"], 1818737.42)
        self.assertEqual(rolled["06-00-0000"]["x"], 1818837.42)  # 100 + 1818737.42

    def test_columns_independent(self):
        own = {
            "09-02-0010": {"incurred": 10.0, "split_amount": 7.0},
            "09-02-0020": {"incurred": 5.0, "split_amount": 0.0},
        }
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["09-02-0000"]["incurred"], 15.0)
        self.assertEqual(rolled["09-02-0000"]["split_amount"], 7.0)  # 各列独立

    def test_l3_not_overcounted_into_siblings(self):
        # bug1 回归: 三级只等于自己, 绝不卷入同段兄弟。
        own = {
            "01-54-0031": {"a": 100.0},
            "01-54-0032": {"a": 200.0},
            "01-54-0033": {"a": 300.0},
        }
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["01-54-0031"]["a"], 100.0)  # 不是 600
        self.assertEqual(rolled["01-54-0032"]["a"], 200.0)
        self.assertEqual(rolled["01-54-0000"]["a"], 600.0)  # 二级才是整段

    def test_cross_division_isolated(self):
        own = {"09-02-0010": {"a": 10.0}, "22-02-0010": {"a": 99.0}}
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["09-00-0000"]["a"], 10.0)
        self.assertEqual(rolled["22-00-0000"]["a"], 99.0)

    def test_target_codes_adds_zero_parent_rows(self):
        # 字典里有父码但本期无数据 → 仍出现在结果(科目视角要显示其层级小计行, 值=Σ子)。
        own = {"09-02-0010": {"a": 10.0}}
        rolled = hierarchy_rollup(own, target_codes=["09-00-0000", "09-02-0000", "09-09-0000"])
        self.assertEqual(rolled["09-02-0000"]["a"], 10.0)
        self.assertEqual(rolled["09-00-0000"]["a"], 10.0)
        self.assertEqual(rolled["09-09-0000"]["a"], 0.0)  # 别段父码, 无数据 → 0

    def test_grand_total_equals_sum_of_own(self):
        # 不变量: Σ own(所有码) == Σ rolled(各一级) (每行只计一次, 无重复)。
        own = {
            "09-02-0010": {"a": 10.0},
            "09-02-0000": {"a": 3.0},
            "09-00-0000": {"a": 1.0},
            "22-05-0007": {"a": 50.0},
        }
        rolled = hierarchy_rollup(own)
        total_own = sum(v["a"] for v in own.values())
        total_l1 = rolled["09-00-0000"]["a"] + rolled["22-00-0000"]["a"]
        self.assertEqual(round(total_l1, 2), round(total_own, 2))

    def test_rounding(self):
        own = {"09-02-0010": {"a": 0.1}, "09-02-0020": {"a": 0.2}}
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["09-02-0000"]["a"], 0.3)  # 不是 0.30000000000000004

    def test_nonstandard_code_not_rolled(self):
        own = {"(未分类)": {"a": 5.0}, "09-02-0010": {"a": 10.0}}
        rolled = hierarchy_rollup(own)
        self.assertEqual(rolled["(未分类)"]["a"], 5.0)  # 自成一档
        self.assertNotIn("(未分类)", code_ancestors("09-02-0010"))


class BudgetLeafCodesTest(unittest.TestCase):
    def test_section_subtotal_excluded(self):
        # 二级预算是小计(三级也有明细) → 只算三级。
        b = {"06-11-0000": 600.0, "06-11-0010": 400.0, "06-11-0020": 200.0}
        self.assertEqual(budget_leaf_codes(b), {"06-11-0010", "06-11-0020"})

    def test_standalone_section_kept(self):
        # 二级预算无三级明细 → 算二级本身。
        self.assertEqual(budget_leaf_codes({"06-22-0000": 300.0}), {"06-22-0000"})

    def test_l1_only_kept(self):
        self.assertEqual(budget_leaf_codes({"06-00-0000": 500.0}), {"06-00-0000"})

    def test_l1_subtotal_with_l3_detail(self):
        # 预算挂一级 + 三级(无二级预算) → 一级是小计 → 只算三级。
        b = {"06-00-0000": 500.0, "06-11-0010": 400.0}
        self.assertEqual(budget_leaf_codes(b), {"06-11-0010"})

    def test_zero_budget_excluded(self):
        b = {"06-11-0010": 0.0, "06-11-0020": 200.0}
        self.assertEqual(budget_leaf_codes(b), {"06-11-0020"})


if __name__ == "__main__":
    unittest.main()

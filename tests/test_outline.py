"""大改造III B1a: services/outline 纯函数(科目层级 + 可折叠分组)。

这两个函数从 budget_sheet 抽出, 供项目预算表与主网格各视角共用同一折叠口径。
"""

import unittest

from costflow.services.outline import classify_cost_code_level, compute_outline_groups


class ClassifyLevelTest(unittest.TestCase):
    def test_standard_levels(self):
        self.assertEqual(classify_cost_code_level("01-00-0000"), 1)
        self.assertEqual(classify_cost_code_level("01-21-0000"), 2)
        self.assertEqual(classify_cost_code_level("01-21-0010"), 3)

    def test_non_code_is_zero(self):
        self.assertEqual(classify_cost_code_level(""), 0)
        self.assertEqual(classify_cost_code_level("General"), 0)
        self.assertEqual(classify_cost_code_level(None), 0)


class OutlineGroupsTest(unittest.TestCase):
    def test_nested_groups(self):
        # 表头(0) / L1(1) / L2(2) / L3(3) / L1(1) —— 与 budget bug4 测试同结构。
        levels = [0, 1, 2, 3, 1]
        groups = compute_outline_groups(levels)
        self.assertEqual(groups.get(0), (1, 4))  # 表头之下全是更深行
        self.assertEqual(groups.get(1), (2, 3))  # L1 折叠 → 收起 L2/L3
        self.assertEqual(groups.get(2), (3, 3))  # L2 折叠 → 收起 L3
        self.assertNotIn(3, groups)  # L3 叶子不是开关
        self.assertNotIn(4, groups)

    def test_no_groups_when_flat(self):
        self.assertEqual(compute_outline_groups([]), {})
        self.assertEqual(compute_outline_groups([1, 1, 1]), {})
        self.assertEqual(compute_outline_groups([3, 2, 1]), {})  # 只变浅, 无开关


if __name__ == "__main__":
    unittest.main()

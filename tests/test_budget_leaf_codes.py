"""预算去重: 每条预算只在最细层级算一次(owner 2026-06-12: 各项目预算编制标准不一,
预算可能挂叶子/父级独立/父级小计, 汇总时须自动判定避免小计与明细翻倍)。"""

import unittest

from costflow.cost_rollup import budget_leaf_codes


class BudgetLeafCodesTest(unittest.TestCase):
    def test_leaf_only(self):
        b = {"09-02-0010": 100.0, "09-02-0020": 50.0}
        self.assertEqual(budget_leaf_codes(b), {"09-02-0010", "09-02-0020"})

    def test_parent_subtotal_skipped(self):
        # 父级有预算 + 下级也有预算 → 父级当小计跳过, 只算下级(防翻倍)。
        b = {"09-02-0000": 150.0, "09-02-0010": 100.0, "09-02-0020": 50.0}
        self.assertEqual(budget_leaf_codes(b), {"09-02-0010", "09-02-0020"})

    def test_parent_standalone_kept(self):
        # 父级有预算但无下级预算 → 独立一笔, 计入。
        b = {"09-05-0000": 150.0}
        self.assertEqual(budget_leaf_codes(b), {"09-05-0000"})

    def test_l1_subtotal_skipped(self):
        # 一级是整段小计 + 二级标准段小计 + 三级明细 + 另一独立二级。
        b = {
            "09-00-0000": 300.0,  # L1 小计
            "09-02-0000": 150.0,  # L2 小计
            "09-02-0010": 100.0,
            "09-02-0020": 50.0,
            "09-05-0000": 150.0,  # L2 独立(无三级)
        }
        self.assertEqual(
            budget_leaf_codes(b),
            {"09-02-0010", "09-02-0020", "09-05-0000"},
        )

    def test_zero_budget_ignored(self):
        b = {"09-02-0010": 0.0, "09-02-0020": 50.0, "09-02-0000": 50.0}
        # 09-02-0010 预算 0 不算下级 → 09-02-0000 有下级(0020) → 跳过; 留 0020。
        self.assertEqual(budget_leaf_codes(b), {"09-02-0020"})

    def test_declared_zero_detail_replaces_stale_parent(self):
        b = {"01-10-0000": 1000.0, "01-10-0010": 0.0}

        self.assertEqual(
            budget_leaf_codes(b, declared_codes=b.keys()),
            {"01-10-0010"},
        )
        self.assertEqual(
            budget_leaf_codes(b, declared_codes={"01-10-0000"}),
            {"01-10-0000"},
        )

    def test_total_no_double_count(self):
        # 不变量: 按 budget_leaf_codes 求和 == 各最细明细之和(权威总额), 不含小计行。
        b = {
            "06-00-0000": 1000.0,
            "06-11-0000": 600.0,
            "06-11-0010": 400.0,
            "06-11-0020": 200.0,
            "06-22-0000": 400.0,  # L2 独立(无三级)
        }
        leaves = budget_leaf_codes(b)
        total = round(sum(b[c] for c in leaves), 2)
        self.assertEqual(total, 1000.0)  # 400+200+400, 不含 06-00/06-11 小计
        self.assertEqual(leaves, {"06-11-0010", "06-11-0020", "06-22-0000"})

    def test_empty(self):
        self.assertEqual(budget_leaf_codes({}), set())


if __name__ == "__main__":
    unittest.main()

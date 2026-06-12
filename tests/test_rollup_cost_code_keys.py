"""科目视角 小计行求和范围 _rollup_cost_code_keys (owner 2026-06-12 bug① 修复)。

一级=整个 aa- 段; 二级=整个 aa-bb- 段; **三级=只它自己**(叶子, 不卷入同段兄弟)。
旧版三级返回整个 aa-bb- 段 → 每个三级显示其二级整段合计(过算)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.views.presenter import _rollup_cost_code_keys


def _idx():
    rows = [
        ("09-00-0000", 1),
        ("09-02-0000", 2),
        ("09-02-0010", 3),
        ("09-02-0020", 3),
        ("09-05-0000", 2),
        ("09-05-0011", 3),
        ("22-00-0000", 1),
        ("22-10-0000", 2),
        ("22-10-0005", 3),
    ]
    return CostCodeIndex([CostCodeEntry(code=c, level=lv) for c, lv in rows])


class RollupKeysTest(unittest.TestCase):
    def setUp(self):
        self.idx = _idx()

    def test_l3_returns_self_only(self):
        self.assertEqual(_rollup_cost_code_keys("09-02-0010", self.idx), ["09-02-0010"])

    def test_l3_sibling_isolated(self):
        # bug①: 三级绝不返回同段兄弟。
        self.assertEqual(_rollup_cost_code_keys("09-02-0020", self.idx), ["09-02-0020"])

    def test_l2_returns_its_section(self):
        keys = set(_rollup_cost_code_keys("09-02-0000", self.idx))
        self.assertEqual(keys, {"09-02-0000", "09-02-0010", "09-02-0020"})
        self.assertNotIn("09-05-0011", keys)  # 别段不算

    def test_l1_returns_whole_division(self):
        keys = set(_rollup_cost_code_keys("09-00-0000", self.idx))
        self.assertEqual(
            keys,
            {"09-00-0000", "09-02-0000", "09-02-0010", "09-02-0020", "09-05-0000", "09-05-0011"},
        )
        self.assertNotIn("22-10-0005", keys)  # 别 division 不算

    def test_unknown_code_self(self):
        self.assertEqual(_rollup_cost_code_keys("ZZ-99-9999", self.idx), ["ZZ-99-9999"])

    def test_no_cost_code_label(self):
        self.assertEqual(_rollup_cost_code_keys("(未分类)", self.idx), ["(未分类)"])


if __name__ == "__main__":
    unittest.main()

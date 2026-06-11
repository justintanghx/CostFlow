"""大改造III owner验收③: 合同范围识别两道护栏(词汇重叠 + 成本类型叶子升级 section)。

owner 报错配: Plastering→Planting(纯字形相近)、Mechanical/HVAC→Mechanical Labor(合同含人工+材料
却落到人工费叶子)。护栏只作用于 recognize_contract_scope(合同), 不碰流程/预算识别。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_contract_scope


def _index():
    return CostCodeIndex(
        [
            CostCodeEntry("32-90-0000", "Planting", desc_zh="绿化种植"),
            CostCodeEntry("07-24-0000", "Plastering and Stucco", desc_zh="抹灰工程"),
            CostCodeEntry("23-08-0010", "Mechanical Labor", desc_zh="机械施工人工"),
            CostCodeEntry("23-08-0000", "Mechanical", desc_zh="机械工程"),
            CostCodeEntry("23-00-0000", "HVAC", desc_zh="暖通工程"),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架 人工"),
            CostCodeEntry("06-11-0000", "Framing", desc_zh="框架工程"),
            CostCodeEntry("09-90-0030", "Painting Subcontractor", desc_zh="油漆分包商"),
        ]
    )


class ContractScopeGuardsTest(unittest.TestCase):
    def setUp(self):
        self.idx = _index()

    def _codes(self, scope):
        return [c for c, _ in recognize_contract_scope(scope, self.idx)]

    def test_plastering_not_planting(self):
        # 护栏①: "Plastering" 与 "Planting" 无 ≥4 字母实词重叠 → 不配 Planting; 落到抹灰工程。
        codes = self._codes("Plastering / Stucco")
        self.assertNotIn("32-90-0000", codes)
        self.assertIn("07-24-0000", codes)

    def test_hvac_not_mechanical_labor(self):
        # 护栏②: "Mechanical" 段没提 labor → 成本类型叶子 23-08-0010 升级到 section 23-08-0000;
        # "HVAC" 段配 23-00-0000。结果不含人工费叶子。
        codes = self._codes("Mechanical / HVAC")
        self.assertNotIn("23-08-0010", codes)
        self.assertTrue(("23-00-0000" in codes) or ("23-08-0000" in codes))

    def test_explicit_labor_keeps_leaf(self):
        # 段里明说 Labor → 允许配人工费叶子(不升级)。
        self.assertIn("06-11-0010", self._codes("Framing Labor"))

    def test_leaf_kept_when_no_section(self):
        # 成本类型叶子但字典无 section 父码 → 保留叶子(总比留空好, 不过度留白)。
        self.assertEqual(self._codes("Painting"), ["09-90-0030"])

    def test_no_overlap_blanks(self):
        # 完全无词汇重叠 → 留空(宁缺毋滥)。
        self.assertEqual(recognize_contract_scope("Zzzz Nonexistent Trade", self.idx), [])


if __name__ == "__main__":
    unittest.main()

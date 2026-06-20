"""合同口径 S1(owner 2026-06-20): 合同 → 识别末端叶子码 + 承包方式鲁棒分类器。

范围定一二级, 承包方式定三级(0010人工/0020材料/0030分包商)。承包方式是自由文本(英/中/同义/否定),
分类器须鲁棒。二级无叶子码(Stucco 07-24)→ 停二级。识别不出 → ("","") 列清单不瞎猜。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import (
    classify_contracting_method,
    recognize_contract_leaf_code,
)


def _idx():
    return CostCodeIndex(
        [
            CostCodeEntry("06-11-0000", "Framing", desc_zh="框架", level=2),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry("06-11-0020", "Framing Material", desc_zh="框架材料", level=3),
            CostCodeEntry("06-11-0030", "Framing Subcontractor", desc_zh="框架分包商", level=3),
            CostCodeEntry("07-21-0000", "Insulation", desc_zh="保温", level=2),
            CostCodeEntry("07-21-0010", "Insulation Labor", desc_zh="保温人工", level=3),
            CostCodeEntry("07-21-0020", "Insulation Materials", desc_zh="保温材料", level=3),
            CostCodeEntry("07-21-0030", "Insulation Subcontractors", desc_zh="保温分包商", level=3),
            CostCodeEntry("07-24-0000", "Stucco", desc_zh="拉毛粉刷", level=2),  # 无叶子码
        ]
    )


class ClassifyContractingMethodTest(unittest.TestCase):
    def test_english_standard(self):
        self.assertEqual(classify_contracting_method("Labor and Materials"), "0030")
        self.assertEqual(classify_contracting_method("Labor Only"), "0010")
        self.assertEqual(classify_contracting_method("Materials Only"), "0020")

    def test_free_text_negation(self):
        # "only labor Not included materials" → 材料被否定 → 只人工 → 0010
        self.assertEqual(classify_contracting_method("only labor Not included materials"), "0010")

    def test_synonyms_and_chinese(self):
        self.assertEqual(classify_contracting_method("subcontractors"), "0030")
        self.assertEqual(classify_contracting_method("包工包料"), "0030")
        self.assertEqual(classify_contracting_method("清包工"), "0010")
        self.assertEqual(classify_contracting_method("只供材料"), "0020")

    def test_default_subcontractor(self):
        # 空 / Consultant / Rental / 识别不出 → 0030(owner 确认默认)
        self.assertEqual(classify_contracting_method(""), "0030")
        self.assertEqual(classify_contracting_method("Consultant"), "0030")
        self.assertEqual(classify_contracting_method("Rental"), "0030")
        self.assertEqual(classify_contracting_method(None), "0030")


class RecognizeContractLeafCodeTest(unittest.TestCase):
    def setUp(self):
        self.idx = _idx()

    def test_insulation_labor_and_materials_to_0030(self):
        # owner 例: Insulation + Labor and Materials → 07-21-0030
        code, _desc = recognize_contract_leaf_code(
            "07-21-0000", "Labor and Materials", "Insulation", self.idx
        )
        self.assertEqual(code, "07-21-0030")

    def test_stucco_stays_at_section_no_leaf(self):
        # owner 例: Stucco 无叶子码 → 停二级 07-24-0000(不论承包方式)
        code, _desc = recognize_contract_leaf_code(
            "07-24-0000", "Labor and Materials", "Stucco", self.idx
        )
        self.assertEqual(code, "07-24-0000")

    def test_framing_method_drives_leaf(self):
        self.assertEqual(
            recognize_contract_leaf_code("06-11-0000", "Labor Only", "Framing", self.idx)[0],
            "06-11-0010",
        )
        self.assertEqual(
            recognize_contract_leaf_code("06-11-0000", "Materials Only", "Framing", self.idx)[0],
            "06-11-0020",
        )

    def test_empty_code_recognized_by_name(self):
        # 空 scope_cost_code → 合同名 "Insulation" 模糊取一二级 07-21 → + L&M → 07-21-0030
        code, _desc = recognize_contract_leaf_code(
            "", "Labor and Materials", "Insulation", self.idx
        )
        self.assertEqual(code, "07-21-0030")

    def test_unrecognizable_returns_blank(self):
        # 前缀字典里没有 → ("","")(识别不出, 列清单)
        self.assertEqual(
            recognize_contract_leaf_code("99-99-0000", "Labor", "Nonsense", self.idx), ("", "")
        )
        self.assertEqual(recognize_contract_leaf_code("", "Labor", "", self.idx), ("", ""))


if __name__ == "__main__":
    unittest.main()

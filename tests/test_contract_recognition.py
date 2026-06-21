"""合同识别归属码(owner 2026-06-21「显性所算」): 合同算在台账**登记码本身**, **不按承包方式换码**。

登记码归一后在字典 → 原样返回(段码/明确末端码都不挪不降级); 不在字典 → 退二级段 aa-bb-0000;
scope 空靠合同名取二级 → 退段码; 都查不到 → ("","") 列清单不瞎猜。classify_contracting_method
仍单测(它只供「材料流程归材料合同」的供应侧规则, **不再参与归属码识别**)。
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
            CostCodeEntry("01-56-0000", "Fire Protection", desc_zh="消防", level=2),
            # 具体叶子但无 0030 分包叶子(真实库 Fire Protection 01-56-0039 / SWPPP 01-21-0019 同型):
            CostCodeEntry("01-56-0039", "Fire Protection System", desc_zh="消防系统", level=3),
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

    def test_section_entered_kept_as_section(self):
        # owner 2026-06-21「显性所算」: 登记段码 07-21-0000 → 原样 07-21-0000(不再按承包方式挪到 -0030)。
        code, _desc = recognize_contract_leaf_code(
            "07-21-0000", "Labor and Materials", "Insulation", self.idx
        )
        self.assertEqual(code, "07-21-0000")

    def test_stucco_stays_at_section_no_leaf(self):
        # owner 例: Stucco 无叶子码 → 停二级 07-24-0000(不论承包方式)
        code, _desc = recognize_contract_leaf_code(
            "07-24-0000", "Labor and Materials", "Stucco", self.idx
        )
        self.assertEqual(code, "07-24-0000")

    def test_method_no_longer_drives_leaf(self):
        # 登记段码 06-11-0000 → 原样, 不论承包方式(承包方式不再参与归属码识别)。
        self.assertEqual(
            recognize_contract_leaf_code("06-11-0000", "Labor Only", "Framing", self.idx)[0],
            "06-11-0000",
        )
        self.assertEqual(
            recognize_contract_leaf_code("06-11-0000", "Materials Only", "Framing", self.idx)[0],
            "06-11-0000",
        )

    def test_empty_code_recognized_by_name_to_section(self):
        # 空 scope_cost_code → 合同名 "Insulation" 模糊取二级 07-21 → 退段码 07-21-0000(不按承包方式挪)。
        code, _desc = recognize_contract_leaf_code(
            "", "Labor and Materials", "Insulation", self.idx
        )
        self.assertEqual(code, "07-21-0000")

    def test_keeps_specific_leaf_when_no_method_leaf(self):
        # 真实库实测: Fire Protection 01-56-0039 + L&M → 候选 01-56-0030 不存在 →
        # 保留具体叶子 01-56-0039(绝不降级成裸 section 01-56-0000 丢精度)。
        code, _desc = recognize_contract_leaf_code(
            "01-56-0039", "Labor and Materials", "Fire Protection System", self.idx
        )
        self.assertEqual(code, "01-56-0039")

    def test_entered_specific_leaf_preserved(self):
        # owner 2026-06-21「显性所算」: 明确登记末端码 06-11-0020(材料)→ 原样保留, 即使承包方式是
        # Labor Only 也绝不被改写成 06-11-0010(登记码本身说了算)。
        code, _desc = recognize_contract_leaf_code("06-11-0020", "Labor Only", "Framing", self.idx)
        self.assertEqual(code, "06-11-0020")

    def test_unrecognizable_returns_blank(self):
        # 前缀字典里没有 → ("","")(识别不出, 列清单)
        self.assertEqual(
            recognize_contract_leaf_code("99-99-0000", "Labor", "Nonsense", self.idx), ("", "")
        )
        self.assertEqual(recognize_contract_leaf_code("", "Labor", "", self.idx), ("", ""))


if __name__ == "__main__":
    unittest.main()

"""预算识别根治·第三验收批 (owner 2026-06-13, Q1): 「先具体、后笼统」+ 跨分部护栏。

owner 报障: 61 项目 ``01-57-0000 SWPPP and Temp Erosion Controls`` (字典外码, 名字在描述列)
被识别成笼统的 ``01-00-0000 General Requirements``, 而不是具体的 ``01-21-0019 SWPPP and Erosion
Control``。根因: 旧算法「归并到字典上级码」(③) 在「专业名词模糊」(④) **之前** 跑, 而 01-57-0000
唯一的字典上级就是一级分部 01-00-0000 → 笼统码抢在具体匹配前命中。

修法 (零字典改动):
  * ③ 只归并到**二级**上级码 (L3→L2 强关系, Curb 32-17-0010→32-17-0000), 跳过一级分部;
  * 一级分部归并降为 ⑥ 兜底 (在模糊之后);
  * ④⑤ 模糊两段式: 先「同分部」(SWPPP 01-57→01-21), 再「跨分部·名称包含护栏」(Stucco 09-24→
    07-24 放行, Block Walls 只撞 "walls" → 拒);
  * ② 名称完全相等同时看「项目名」与「描述」列 (S0054 名字在描述列)。

合成字典 ~20 条 (分词独特、含释义), 让 IDF 阈值能正常触发; 行为已在真实 277 条字典 + 真实库
S0042/S0054/S0198 验证 (S0042/S0198 零变化, S0054 SWPPP/Stucco/Temp Fencing 全部归位)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import (
    _costtype_to_section,
    _explanation_matcher,
    recognize_budget_row,
)


def _idx() -> CostCodeIndex:
    E = CostCodeEntry
    return CostCodeIndex(
        [
            E("01-00-0000", "General Requirements", desc_zh="一般要求", level=1),
            E(
                "01-21-0019",
                "SWPPP and Erosion Control",
                desc_zh="雨水污染防治及侵蚀控制",
                scope_en="stormwater pollution prevention plan swppp silt fence erosion sediment",
                level=3,
            ),
            E(
                "01-45-0020",
                "Soils Testing",
                desc_zh="土壤检测",
                scope_en="geotechnical soils testing compaction reports",
                level=3,
            ),
            E(
                "01-56-0011",
                "Temp Fencing Materials",
                desc_zh="临时围栏材料",
                scope_en="temporary construction fencing materials panels",
                level=3,
            ),
            E(
                "02-40-0000",
                "Demolition",
                desc_zh="拆除",
                scope_en="selective demolition removal of existing structures",
                level=2,
            ),
            E("04-00-0000", "Masonry", desc_zh="砌体", level=1),
            E(
                "05-50-0010",
                "Metal Fabrications Labor",
                desc_zh="金属制品人工",
                scope_en="labor installation metal fabrications railings",
                level=3,
            ),
            E(
                "05-50-0020",
                "Metal Fabrications Material",
                desc_zh="金属制品材料",
                scope_en="material metal fabrications steel railings",
                level=3,
            ),
            E(
                "06-11-0000",
                "Framing",
                desc_zh="框架",
                scope_en="structural framing assembly",
                level=2,
            ),
            E(
                "06-11-0010",
                "Framing Labor",
                desc_zh="框架人工",
                scope_en="labor framing walls floor joists studs rafters",
                level=3,
            ),
            E(
                "07-24-0000",
                "Stucco",
                desc_zh="抹灰",
                scope_en="cement stucco plaster three coat exterior",
                level=2,
            ),
            E(
                "08-40-0000",
                "Entrances Storefronts and Curtain Walls",
                desc_zh="入口及幕墙",
                scope_en="aluminum entrances storefronts curtain walls glazing",
                level=2,
            ),
            E(
                "21-00-0000",
                "Fire Suppression",
                desc_zh="消防",
                scope_en="fire suppression sprinkler regulatory requirements code",
                level=1,
            ),
            E(
                "31-22-0000",
                "Grading",
                desc_zh="土方平整",
                scope_en="cut fill grading rough site",
                level=2,
            ),
            E(
                "31-25-0000",
                "Erosion Control",
                desc_zh="侵蚀控制",
                scope_en="erosion control temporary measures sediment",
                level=2,
            ),
            E(
                "09-29-0000",
                "Gypsum Board",
                desc_zh="石膏板",
                scope_en="drywall gypsum board sheetrock taping",
                level=2,
            ),
            E(
                "09-60-0000",
                "Flooring",
                desc_zh="地板",
                scope_en="hardwood tile carpet flooring underlayment",
                level=2,
            ),
            E(
                "22-00-0000",
                "Plumbing",
                desc_zh="管道",
                scope_en="plumbing fixtures piping water sewer",
                level=1,
            ),
            E(
                "26-00-0000",
                "Electrical",
                desc_zh="电气",
                scope_en="electrical wiring panels outlets lighting",
                level=1,
            ),
            E(
                "23-00-0000",
                "HVAC",
                desc_zh="暖通",
                scope_en="heating ventilation air conditioning ductwork",
                level=1,
            ),
        ]
    )


class SwpppSameDivisionTest(unittest.TestCase):
    """owner Q1: SWPPP 字典外码 + 名字在描述列 → 同分部具体码, 不再笼统归一级。"""

    def test_swppp_goes_to_specific_not_generic_l1(self):
        idx = _idx()
        # 名字在「描述」列 (name_cell 空, description_cell 有), 01-57-0000 不在字典。
        code, _ = recognize_budget_row("01-57-0000", "", "SWPPP and Temp Erosion Controls", idx)
        self.assertEqual(code, "01-21-0019")  # 不是 01-00-0000

    def test_swppp_children_follow_same_target(self):
        idx = _idx()
        for suffix, lbl in (("0010", "Labor"), ("0020", "Materials"), ("0030", "Subcontractor")):
            code, _ = recognize_budget_row(
                f"01-57-{suffix}", "", f"SWPPP and Temp Erosion Controls {lbl}", idx
            )
            self.assertEqual(code, "01-21-0019", f"child {suffix}")

    def test_name_in_item_column_also_works(self):
        # 名字在「项目名 item」列 (name_cell) 一样命中。
        idx = _idx()
        code, _ = recognize_budget_row("01-57-0000", "SWPPP and Temp Erosion Controls", "", idx)
        self.assertEqual(code, "01-21-0019")


class CrossDivisionContainmentTest(unittest.TestCase):
    """跨分部只在「字典名被预算名包含」时放行: Stucco 放行, Block Walls/Soils 拒。"""

    def test_stucco_family_crosses_to_07(self):
        idx = _idx()
        # 父 + 子(成本类型)整族都跨到 07-24-0000(字典只有 section, 无成本类型叶子)。
        self.assertEqual(recognize_budget_row("09-24-0000", "", "Stucco", idx)[0], "07-24-0000")
        self.assertEqual(
            recognize_budget_row("09-24-0010", "", "Stucco Labor", idx)[0], "07-24-0000"
        )
        self.assertEqual(
            recognize_budget_row("09-24-0020", "", "Stucco Materials", idx)[0], "07-24-0000"
        )

    def test_block_walls_does_not_jump_to_curtain_walls(self):
        idx = _idx()
        # "Block Walls" 只与 08-40 撞 "walls", 但 08-40 名字还有 entrances/storefronts/curtain
        # 未被包含 → 拒跨分部 → 兜底归本分部一级 04-00-0000。
        code, _ = recognize_budget_row("04-22-0000", "", "Block Walls", idx)
        self.assertEqual(code, "04-00-0000")

    def test_regulatory_requirements_does_not_jump_to_fire(self):
        idx = _idx()
        # "Regulatory Requirements" 经释义撞 21-00-0000 Fire Suppression, 但名称(Fire Suppression)
        # 未被包含 → 拒 → 归本分部一级 01-00-0000(绝不跨到消防)。
        code, _ = recognize_budget_row("01-41-0000", "", "Regulatory Requirements", idx)
        self.assertEqual(code, "01-00-0000")
        self.assertNotEqual(code, "21-00-0000")

    def test_soils_stays_in_own_division(self):
        idx = _idx()
        # "Soils" 撞 01-45-0020 Soils Testing(跨分部 31→01), 但 "Testing" 未被预算名包含 → 拒 →
        # 归本分部一级 31-00-0000... 但 31-00-0000 不在字典 → 该分部无一级码 → 留空(不乱配)。
        code, _ = recognize_budget_row("31-11-0000", "", "Soils", idx)
        self.assertNotEqual(code, "01-45-0020")  # 关键: 不跨到 01-45


class CostTypeLeafUpgradeTest(unittest.TestCase):
    """模糊命中成本类型叶子但预算名没提该成本类型 → 升级到 section(同工种)。"""

    def test_floor_joists_upgrades_to_framing_section(self):
        idx = _idx()
        # "Floor Joists" 经释义命中 06-11-0010 Framing Labor, 但没说 "Labor" → 升级 06-11-0000。
        code, _ = recognize_budget_row("06-15-0000", "", "Floor Joists", idx)
        self.assertEqual(code, "06-11-0000")

    def test_metal_fab_labor_keeps_labor_leaf(self):
        idx = _idx()
        # 预算名明说 "Labor" → 不算错配 → 保留人工叶子 05-50-0010(精确同名命中)。
        code, _ = recognize_budget_row("05-51-0010", "", "Metal Fabrications Labor", idx)
        self.assertEqual(code, "05-50-0010")

    def test_costtype_to_section_unit(self):
        idx = _idx()
        self.assertEqual(_costtype_to_section("06-11-0010", "Floor Joists", idx), "06-11-0000")
        # 名说 labor → 保留叶子
        self.assertEqual(_costtype_to_section("06-11-0010", "Framing Labor", idx), "06-11-0010")
        # 非成本类型叶子 → 原样
        self.assertEqual(_costtype_to_section("07-24-0000", "Stucco", idx), "07-24-0000")


class MatcherDivisionAndContainmentTest(unittest.TestCase):
    """直接测匹配器的 division 过滤 + cross_containment 护栏 (流程识别默认参数行为不变)。"""

    def test_division_filter_restricts_candidates(self):
        m = _explanation_matcher(_idx())
        # "erosion control" 在 01-21-0019(div01) 与 31-25-0000(div31) 都强匹配。
        in01 = m.match("erosion control sediment", division="01")
        self.assertIsNotNone(in01)
        self.assertTrue(in01.code.startswith("01-"))
        in31 = m.match("erosion control sediment", division="31")
        self.assertIsNotNone(in31)
        self.assertTrue(in31.code.startswith("31-"))

    def test_cross_containment_rejects_partial_name(self):
        m = _explanation_matcher(_idx())
        # 跨分部(home=04) 匹配到 08-40(curtain walls), 名称未被 "block walls" 包含 → None。
        got = m.match(
            "block walls", allow_specific_single=True, division="04", cross_containment=True
        )
        self.assertIsNone(got)

    def test_default_params_unchanged_for_flow(self):
        m = _idx()
        mm = _explanation_matcher(m)
        # 默认(无 division / 无 containment): 行为同流程识别, 有强匹配就返回。
        self.assertIsNotNone(
            mm.match("stormwater pollution prevention erosion", allow_specific_single=True)
        )


if __name__ == "__main__":
    unittest.main()

"""动态成本大改造 II — M11: 筛选框中文搜 matches() + 用户同义词注入 (R14)。"""

import unittest

from costflow.services.filter_synonyms import (
    expand_query,
    matches,
    set_dict_synonyms,
    set_user_synonyms,
)


class FilterMatchesTest(unittest.TestCase):
    def setUp(self):
        set_user_synonyms({})  # 重置用户/字典同义词(模块级)
        set_dict_synonyms([])
        self.addCleanup(lambda: (set_user_synonyms({}), set_dict_synonyms([])))

    def test_chinese_input_matches_english_option(self):
        # 输中文「钢筋」→ 命中英文选项(经 SEED rebar/reinforcement…)
        self.assertTrue(matches("Rebar Detailing", "钢筋"))
        self.assertTrue(matches("钢筋工程", "钢筋"))
        self.assertFalse(matches("Plumbing Rough-in", "钢筋"))

    def test_expanded_construction_vocab(self):
        # owner 报障#3 的词现在都能搜到(SEED 已大幅扩充)。
        self.assertTrue(matches("Plastering Labor", "抹灰"))
        self.assertTrue(matches("Stucco Finish", "灰泥"))
        self.assertTrue(matches("Interior Door", "门"))
        self.assertTrue(matches("Window Installation", "窗"))
        self.assertTrue(matches("Tile Setting", "贴砖"))
        self.assertTrue(matches("Fire Sprinkler", "消防"))

    def test_dict_synonyms_from_cost_code_dictionary(self):
        # owner 建议借鉴科目释义: 字典中文描述→英文描述 → 输中文命中含英文描述的选项。
        set_dict_synonyms([("钢楼梯", "Steel Stairs"), ("防火门", "Fire Rated Door")])
        self.assertTrue(matches("11-13-0010 Steel Stairs", "钢楼梯"))
        self.assertTrue(matches("Fire Rated Door Assembly", "防火门"))

    def test_bidirectional_substring_match(self):
        # 双向: 输短词「楼梯」(字典词「钢楼梯」的子串)也能找到 Steel Stairs(避免搜索为空)。
        set_dict_synonyms([("钢楼梯", "Steel Stairs")])
        self.assertTrue(matches("Steel Stairs", "楼梯"))

    def test_english_input_matches_english_only(self):
        self.assertTrue(matches("Rebar Detailing", "rebar"))
        # 中文「电」→ electrical…, 不在 Rebar 选项
        self.assertFalse(matches("Rebar Detailing", "电"))

    def test_empty_query_matches_all(self):
        self.assertTrue(matches("anything", ""))
        self.assertTrue(matches("anything", "   "))

    def test_user_synonym_extends_active_table(self):
        set_user_synonyms({"特殊词": ["specialwidget"]})
        self.assertIn("specialwidget", expand_query("特殊词"))
        self.assertTrue(matches("A SpecialWidget B", "特殊词"))
        # SEED 仍生效(用户增量只叠加)
        self.assertTrue(matches("Framing Carpenter", "木工"))


if __name__ == "__main__":
    unittest.main()

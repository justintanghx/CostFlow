"""动态成本大改造 II — M11: 筛选框中文搜 matches() + 用户同义词注入 (R14)。"""

import unittest

from costflow.services.filter_synonyms import (
    expand_query,
    matches,
    set_user_synonyms,
)


class FilterMatchesTest(unittest.TestCase):
    def setUp(self):
        set_user_synonyms({})  # 重置用户同义词(模块级)
        self.addCleanup(lambda: set_user_synonyms({}))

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

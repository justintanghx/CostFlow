"""动态成本大改造 II — M7: Excel 列组折叠/展开纯逻辑 (R5)。

重点: 展开只恢复「本次折叠隐藏」的列, 不动用户手动隐藏的列。
"""

import unittest

from costflow.views.grid_columns import apply_group_toggle


class GroupToggleTest(unittest.TestCase):
    def test_collapse_hides_all_but_first(self):
        h, c, m = apply_group_toggle("G", ["a", "b", "c"], set(), set(), {})
        self.assertEqual(h, {"b", "c"})  # 首列 a 保留
        self.assertEqual(c, {"G"})
        self.assertEqual(m, {"G": {"b", "c"}})

    def test_expand_restores_only_collapse_hidden(self):
        h, c, m = apply_group_toggle("G", ["a", "b", "c"], set(), set(), {})
        h2, c2, m2 = apply_group_toggle("G", ["a", "b", "c"], h, c, m)
        self.assertEqual(h2, set())
        self.assertEqual(c2, set())
        self.assertEqual(m2, {})

    def test_collapse_respects_manual_hidden_and_expand_keeps_it(self):
        manual = {"b"}  # b 之前被用户手动隐藏
        h, c, m = apply_group_toggle("G", ["a", "b", "c"], manual, set(), {})
        self.assertEqual(h, {"b", "c"})
        self.assertEqual(m, {"G": {"c"}})  # 仅 c 是本次折叠新隐藏
        # 展开: 只恢复 c, b 仍保持手动隐藏(不被展开吃掉)
        h2, c2, m2 = apply_group_toggle("G", ["a", "b", "c"], h, c, m)
        self.assertEqual(h2, {"b"})
        self.assertEqual(c2, set())
        self.assertEqual(m2, {})

    def test_empty_keys_noop(self):
        h, c, m = apply_group_toggle("G", [], {"x"}, set(), {})
        self.assertEqual(h, {"x"})
        self.assertEqual(c, set())

    def test_persisted_collapse_hidden_roundtrip_then_expand(self):
        # R15: 折叠 → 持久化(set→list) → 重启恢复(list→set) → 展开仍精确恢复(不动手动隐藏)。
        manual = {"b"}
        h, c, m = apply_group_toggle("G", ["a", "b", "c"], manual, set(), {})
        persisted = {g: sorted(s) for g, s in m.items()}  # 写盘形态
        restored = {g: set(s) for g, s in persisted.items()}  # 重启恢复
        h2, c2, _m2 = apply_group_toggle("G", ["a", "b", "c"], h, c, restored)
        self.assertEqual(h2, {"b"})  # 只恢复折叠隐藏的 c, 手动隐藏的 b 保留
        self.assertEqual(c2, set())

    def test_does_not_mutate_inputs(self):
        hidden, collapsed, cmap = set(), set(), {}
        apply_group_toggle("G", ["a", "b"], hidden, collapsed, cmap)
        self.assertEqual(hidden, set())
        self.assertEqual(collapsed, set())
        self.assertEqual(cmap, {})


if __name__ == "__main__":
    unittest.main()

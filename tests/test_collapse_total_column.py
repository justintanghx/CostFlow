"""大改造III item4: 科目视角「横向折叠收成一个合计列」(owner 拍板 2026-06-12)。

折叠某金额类别时, 不再「只留首列」, 而是只留该组的「代表金额列」(collapse_total_key,
=该科目该类别的合计口径) 并把它的列名改显「合计」, 其余列隐藏; 展开即恢复。
代表列须是语义总额列, 避免单价/已发生/待发生等子项相加双计(财务铁律)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import GroupedHeader
from costflow.views.grid_columns import (
    GROUP_BY_ID,
    ViewMode,
    apply_group_toggle,
    collapsed_total_label,
    visible_columns,
)

_app = QApplication.instance() or QApplication([])


class CollapseTotalKeyConfigTest(unittest.TestCase):
    def test_amount_groups_have_headline_total_key(self):
        # 各金额类别的代表列 = 其语义总额列(不是首列, 不是子项)。
        self.assertEqual(GROUP_BY_ID["budget_band"].collapse_total_key, "bg_amount")
        self.assertEqual(
            GROUP_BY_ID["subject_dynamic_band"].collapse_total_key, "subject_dynamic_cost"
        )
        self.assertEqual(GROUP_BY_ID["payment_band"].collapse_total_key, "split_amount")
        # 注: pay_ratio_band(旧合约视角「付款比例」)owner 2026-06-24 删合约视角时已退役;
        # remain_band 在 GROUP_BY_ID 里不存在(预算结余列并入了别的 band, 非独立分组)→ 两断言移除。

    def test_text_only_groups_have_no_total_key(self):
        # 纯文本组(科目代码/识别码)无合计 → 折叠退回「保留首列」旧行为。
        self.assertIsNone(GROUP_BY_ID["cost_code_band"].collapse_total_key)
        self.assertIsNone(GROUP_BY_ID["dyn_code_band"].collapse_total_key)


class CollapseKeepsHeadlineTest(unittest.TestCase):
    def test_collapse_budget_keeps_bg_amount_not_first(self):
        # 预算栏代表列 bg_amount 不是首列(bg_item 才是) → 折叠保留 bg_amount, 隐藏其余。
        keys = ["bg_item", "bg_desc", "bg_qty", "bg_amount", "bg_remark"]
        hidden, collapsed, cmap = apply_group_toggle("budget_band", keys, set(), set(), {})
        self.assertNotIn("bg_amount", hidden)  # 代表列保留
        self.assertEqual(hidden, {"bg_item", "bg_desc", "bg_qty", "bg_remark"})
        self.assertEqual(collapsed, {"budget_band"})
        self.assertEqual(cmap, {"budget_band": {"bg_item", "bg_desc", "bg_qty", "bg_remark"}})

    def test_expand_restores_all(self):
        keys = ["bg_item", "bg_desc", "bg_amount"]
        h, c, m = apply_group_toggle("budget_band", keys, set(), set(), {})
        h2, c2, m2 = apply_group_toggle("budget_band", keys, h, c, m)
        self.assertEqual(h2, set())
        self.assertEqual(c2, set())
        self.assertEqual(m2, {})

    def test_headline_manually_hidden_falls_back_to_first_visible(self):
        # 代表列被用户手动隐藏 → 退回首个未隐藏列, +/- 图标仍有列可点。
        keys = ["bg_item", "bg_desc", "bg_amount"]
        manual = {"bg_amount"}
        hidden, _c, cmap = apply_group_toggle("budget_band", keys, manual, set(), {})
        self.assertIn("bg_amount", hidden)  # 仍保持手动隐藏
        self.assertNotIn("bg_item", hidden)  # 退回保留首个未隐藏列
        self.assertEqual(cmap["budget_band"], {"bg_desc"})

    def test_unknown_group_keeps_first_like_before(self):
        # 未注册组(无 collapse_total_key) → 保留首列, 与旧行为一致(守 test_group_toggle 回归)。
        hidden, _c, _m = apply_group_toggle("G", ["a", "b", "c"], set(), set(), {})
        self.assertEqual(hidden, {"b", "c"})


class CollapsedTotalLabelTest(unittest.TestCase):
    def test_headline_shows_total_when_collapsed(self):
        from costflow.services.i18n import current_language, set_language

        self.addCleanup(set_language, current_language())
        set_language("zh")

        self.assertEqual(
            collapsed_total_label("budget_band", "bg_amount", {"budget_band"}, "预算金额"), "合计"
        )

    def test_headline_unchanged_when_not_collapsed(self):
        self.assertEqual(
            collapsed_total_label("budget_band", "bg_amount", set(), "预算金额"), "预算金额"
        )

    def test_non_headline_column_unchanged_even_if_collapsed(self):
        self.assertEqual(
            collapsed_total_label("budget_band", "bg_item", {"budget_band"}, "预算清单项"),
            "预算清单项",
        )


class GroupedHeaderLeafLabelTest(unittest.TestCase):
    def test_header_relabels_supergroup_headline_to_total(self):
        # 科目视角重做 A: COST_CODE 列已 remap 到 5 大类; 折叠「动态成本」大类 → 代表列
        # subject_dynamic_cost 第二行改显「合计」(横向折叠收成合计列), 其余列/别大类不变。
        from costflow.services.i18n import current_language, set_language

        self.addCleanup(set_language, current_language())
        set_language("zh")

        cols = visible_columns(ViewMode.COST_CODE)
        hdr = GroupedHeader(cols)
        self.addCleanup(hdr.deleteLater)
        by_key = {c.key: c for c in cols}
        self.assertEqual(hdr._leaf_label_for(by_key["subject_dynamic_cost"]), "动态成本")
        hdr.set_collapsed_groups({"cc_dynamic_band"})
        self.assertEqual(hdr._leaf_label_for(by_key["subject_dynamic_cost"]), "合计")
        self.assertEqual(hdr._leaf_label_for(by_key["bg_amount"]), "预算金额")  # 别大类不变
        self.assertEqual(hdr._leaf_label_for(by_key["cc_code"]), "Cost Code")  # 别大类不受影响


if __name__ == "__main__":
    unittest.main()

"""科目视角整体重做 · Step A: 顶部 5 大类合并表头。

owner 2026-06-12 第二轮拍板的 5 分类:
- 成本科目: Cost Code / 科目中文描述
- 预算: 预算清单项…预算备注(7 列)
- 动态成本: 动态成本/已发生/待发生/待发生备注 + 合同范围/合同金额
- 付款信息: 累计已付款/比例 + 剩余未付款/比例 + 是否超付
- 流程信息: 归属合同/识别码 + 流程明细各列 + 下载

本测覆盖: 列重排 + remap 到 5 个 super-group(顺序/归属 = COST_CODE_LAYOUT);
不丢列不加列; **其它视角(FLOW 等)列与分组完全不变**(remap 只限 COST_CODE);
每个 super-group 折叠收成合计列(代表列 = 各大类语义总额列)。
"""

import unittest

from costflow.views.grid_columns import (
    COLUMNS,
    COST_CODE_LAYOUT,
    GROUP_BY_ID,
    ViewMode,
    apply_group_toggle,
    group_member_keys,
    visible_columns,
)

G_CC_SUBJECT = "cc_subject_band"
G_CC_BUDGET = "cc_budget_band"
G_CC_DYNAMIC = "cc_dynamic_band"
G_CC_PAYMENT = "cc_payment_band"
G_CC_FLOW = "cc_flow_band"
BANDS = [G_CC_SUBJECT, G_CC_BUDGET, G_CC_DYNAMIC, G_CC_PAYMENT, G_CC_FLOW]


class FiveSuperGroupsTest(unittest.TestCase):
    def test_five_bands_in_order(self):
        cols = visible_columns(ViewMode.COST_CODE)
        seen = []
        for c in cols:
            if c.group_id not in seen:
                seen.append(c.group_id)
        self.assertEqual(seen, BANDS)

    def test_subject_first_two_columns(self):
        cols = visible_columns(ViewMode.COST_CODE)
        self.assertEqual([cols[0].key, cols[1].key], ["cc_code", "cc_desc_zh"])
        self.assertEqual(cols[0].group_id, G_CC_SUBJECT)

    def test_budget_seven_columns(self):
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in ("bg_item", "bg_desc", "bg_qty", "bg_unit", "bg_price", "bg_amount", "bg_remark"):
            self.assertEqual(by_key[k].group_id, G_CC_BUDGET, k)

    def test_dynamic_includes_contract_columns(self):
        # owner: 合同范围/合同金额 归「动态成本」大类(不再单独「合同」类)。
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in (
            "subject_dynamic_cost",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_dynamic_cost",
            "subject_unincurred_remark",
            "subject_contract_names",
            "subject_contract_amount",
        ):
            self.assertEqual(by_key[k].group_id, G_CC_DYNAMIC, k)

    def test_payment_info_group(self):
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in ("paid_total", "paid_ratio", "remain_amount", "remain_ratio", "over_paid"):
            self.assertEqual(by_key[k].group_id, G_CC_PAYMENT, k)

    def test_flow_info_group(self):
        # 归属合同/识别码 + 流程明细 + 下载 → 流程信息(剩余)。
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in (
            "attributed_contract",
            "sw_cost_code",
            "recognized_cost_code",
            "flow_detail",
            "split_amount",
            "download_info",
        ):
            self.assertEqual(by_key[k].group_id, G_CC_FLOW, k)

    def test_no_column_lost_or_added(self):
        expected = {c.key for c in COLUMNS if ViewMode.COST_CODE in c.visible_modes}
        got = {c.key for c in visible_columns(ViewMode.COST_CODE)}
        self.assertEqual(got, expected)

    def test_layout_keys_match_visible_set(self):
        layout_keys = [k for _sid, keys in COST_CODE_LAYOUT for k in keys]
        self.assertEqual(len(layout_keys), len(set(layout_keys)))  # 无重复
        expected = {c.key for c in COLUMNS if ViewMode.COST_CODE in c.visible_modes}
        self.assertEqual(set(layout_keys), expected)

    def test_hidden_key_respected(self):
        cols = visible_columns(ViewMode.COST_CODE, {"bg_amount"})
        keys = [c.key for c in cols]
        self.assertNotIn("bg_amount", keys)
        self.assertIn("bg_item", keys)
        self.assertIn("subject_dynamic_cost", keys)


class OtherViewsUntouchedTest(unittest.TestCase):
    """remap 只限 COST_CODE: 别的视角列定义/分组 group_id 不能被改坏。"""

    def test_flow_view_keeps_original_groups(self):
        by_key = {c.key: c for c in visible_columns(ViewMode.FLOW)}
        self.assertEqual(by_key["flow_detail"].group_id, "payment_band")
        self.assertEqual(by_key["sw_cost_code"].group_id, "dyn_code_band")
        self.assertEqual(by_key["download_info"].group_id, "download_band")

    def test_static_columns_unmutated(self):
        by_key = {c.key: c for c in COLUMNS}
        self.assertEqual(by_key["cc_code"].group_id, "cost_code_band")
        self.assertEqual(by_key["bg_amount"].group_id, "budget_band")
        self.assertEqual(by_key["flow_detail"].group_id, "payment_band")

    def test_group_member_keys_other_view_static(self):
        flow_payment = group_member_keys("payment_band", ViewMode.FLOW)
        self.assertIn("flow_detail", flow_payment)
        self.assertNotIn("paid_total", flow_payment)


class SuperGroupCollapseTest(unittest.TestCase):
    def test_supergroup_total_keys(self):
        self.assertIsNone(GROUP_BY_ID[G_CC_SUBJECT].collapse_total_key)
        self.assertEqual(GROUP_BY_ID[G_CC_BUDGET].collapse_total_key, "bg_amount")
        self.assertEqual(GROUP_BY_ID[G_CC_DYNAMIC].collapse_total_key, "subject_dynamic_cost")
        self.assertEqual(GROUP_BY_ID[G_CC_PAYMENT].collapse_total_key, "paid_total")
        self.assertEqual(GROUP_BY_ID[G_CC_FLOW].collapse_total_key, "split_amount")

    def test_group_member_keys_dynamic(self):
        keys = group_member_keys(G_CC_DYNAMIC, ViewMode.COST_CODE)
        for k in ("subject_dynamic_cost", "subject_contract_amount", "subject_contract_names"):
            self.assertIn(k, keys)

    def test_collapse_budget_keeps_amount(self):
        keys = group_member_keys(G_CC_BUDGET, ViewMode.COST_CODE)
        hidden, collapsed, _m = apply_group_toggle(G_CC_BUDGET, keys, set(), set(), {})
        self.assertNotIn("bg_amount", hidden)  # 代表列保留
        self.assertIn("bg_item", hidden)
        self.assertEqual(collapsed, {G_CC_BUDGET})

    def test_collapse_payment_keeps_paid_total(self):
        keys = group_member_keys(G_CC_PAYMENT, ViewMode.COST_CODE)
        hidden, _c, _m = apply_group_toggle(G_CC_PAYMENT, keys, set(), set(), {})
        self.assertNotIn("paid_total", hidden)
        self.assertIn("over_paid", hidden)


if __name__ == "__main__":
    unittest.main()

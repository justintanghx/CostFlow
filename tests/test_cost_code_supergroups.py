"""科目视角整体重做 · Step A: 顶部 4 大类合并表头(固定信息/金额/合同/流程)。

owner 2026-06-12 批准重做、并拍板把付款/剩余 5 列归到「金额」大类。本测覆盖:
- COST_CODE 列被重排 + remap 到 4 个 super-group(列顺序/归属 = COST_CODE_LAYOUT);
- 不丢列不加列(与旧 COST_CODE 可见列集合一致);
- **其它视角(FLOW 等)的列与分组完全不变**(remap 只限 COST_CODE, 隔离风险);
- super-group 折叠收成合计列(代表列 = 各大类语义总额列)。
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

G_CC_FIXED = "cc_fixed_band"
G_CC_AMOUNT = "cc_amount_band"
G_CC_CONTRACT = "cc_contract_band"
G_CC_FLOW = "cc_flow_band"


class FourSuperGroupsTest(unittest.TestCase):
    def test_four_bands_in_order(self):
        cols = visible_columns(ViewMode.COST_CODE)
        seen = []
        for c in cols:
            if c.group_id not in seen:
                seen.append(c.group_id)
        self.assertEqual(seen, [G_CC_FIXED, G_CC_AMOUNT, G_CC_CONTRACT, G_CC_FLOW])

    def test_fixed_first_two_columns(self):
        cols = visible_columns(ViewMode.COST_CODE)
        self.assertEqual([cols[0].key, cols[1].key], ["cc_code", "cc_desc_zh"])
        self.assertEqual(cols[0].group_id, G_CC_FIXED)

    def test_payment_and_remain_moved_into_amount(self):
        # owner 拍板: 累计已付款/比例 + 剩余未付款/比例 + 是否超付 归「金额」大类。
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in ("paid_total", "paid_ratio", "remain_amount", "remain_ratio", "over_paid"):
            self.assertEqual(by_key[k].group_id, G_CC_AMOUNT, k)
        for k in ("bg_amount", "subject_dynamic_cost", "subject_incurred_dynamic_cost"):
            self.assertEqual(by_key[k].group_id, G_CC_AMOUNT, k)

    def test_contract_group_members(self):
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in ("subject_contract_names", "subject_contract_amount", "attributed_contract"):
            self.assertEqual(by_key[k].group_id, G_CC_CONTRACT, k)

    def test_flow_group_members(self):
        by_key = {c.key: c for c in visible_columns(ViewMode.COST_CODE)}
        for k in (
            "sw_cost_code",
            "recognized_cost_code",
            "flow_detail",
            "split_amount",
            "download_info",
        ):
            self.assertEqual(by_key[k].group_id, G_CC_FLOW, k)

    def test_no_column_lost_or_added(self):
        # 重排/remap 不得丢列或多列: 新可见列集合 == 旧 COST_CODE 可见列集合。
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
        # 流程视角的列仍挂在原 group(付款信息栏/动态成本/下载信息栏), 没被 remap。
        self.assertEqual(by_key["flow_detail"].group_id, "payment_band")
        self.assertEqual(by_key["sw_cost_code"].group_id, "dyn_code_band")
        self.assertEqual(by_key["download_info"].group_id, "download_band")

    def test_static_columns_unmutated(self):
        # 静态 COLUMNS(被各视角共享)绝不能被 dataclasses.replace 就地改 group_id。
        by_key = {c.key: c for c in COLUMNS}
        self.assertEqual(by_key["cc_code"].group_id, "cost_code_band")
        self.assertEqual(by_key["bg_amount"].group_id, "budget_band")
        self.assertEqual(by_key["flow_detail"].group_id, "payment_band")

    def test_group_member_keys_other_view_static(self):
        # 非 COST_CODE 视角 group_member_keys 行为 == 旧静态逻辑。
        flow_payment = group_member_keys("payment_band", ViewMode.FLOW)
        self.assertIn("flow_detail", flow_payment)
        self.assertNotIn("paid_total", flow_payment)  # pay_ratio_band, 不在 payment_band


class SuperGroupCollapseTest(unittest.TestCase):
    def test_supergroup_total_keys(self):
        self.assertIsNone(GROUP_BY_ID[G_CC_FIXED].collapse_total_key)
        self.assertEqual(GROUP_BY_ID[G_CC_AMOUNT].collapse_total_key, "subject_dynamic_cost")
        self.assertEqual(GROUP_BY_ID[G_CC_CONTRACT].collapse_total_key, "subject_contract_amount")
        self.assertEqual(GROUP_BY_ID[G_CC_FLOW].collapse_total_key, "split_amount")

    def test_group_member_keys_amount(self):
        keys = group_member_keys(G_CC_AMOUNT, ViewMode.COST_CODE)
        for k in ("bg_amount", "paid_total", "remain_amount", "subject_dynamic_cost"):
            self.assertIn(k, keys)

    def test_collapse_amount_keeps_dynamic_total(self):
        keys = group_member_keys(G_CC_AMOUNT, ViewMode.COST_CODE)
        hidden, collapsed, cmap = apply_group_toggle(G_CC_AMOUNT, keys, set(), set(), {})
        self.assertNotIn("subject_dynamic_cost", hidden)  # 代表列保留
        self.assertIn("bg_amount", hidden)  # 其余收起
        self.assertIn("paid_total", hidden)
        self.assertEqual(collapsed, {G_CC_AMOUNT})

    def test_collapse_contract_keeps_amount(self):
        keys = group_member_keys(G_CC_CONTRACT, ViewMode.COST_CODE)
        hidden, _c, _m = apply_group_toggle(G_CC_CONTRACT, keys, set(), set(), {})
        self.assertNotIn("subject_contract_amount", hidden)
        self.assertIn("subject_contract_names", hidden)


if __name__ == "__main__":
    unittest.main()

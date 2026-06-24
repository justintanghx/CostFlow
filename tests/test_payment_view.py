"""大改造III C1b: 付款视角列/行构建(从按月时间轴数据)。"""

import unittest

from costflow.services.payment_timeline import MonthlyPaymentTimeline
from costflow.views.payment_view import (
    build_payment_columns,
    build_payment_rows,
    month_column_key,
)


class PaymentColumnsTest(unittest.TestCase):
    def test_columns_static_plus_months(self):
        cols = build_payment_columns(["24M4", "24M5"])
        keys = [c.key for c in cols]
        # owner 2026-06-24 大改造: pay_surplus 新增, 紧邻 pay_overrun (规则 6)。
        self.assertEqual(
            keys,
            [
                "pay_code",
                "pay_desc",
                "pay_budget",
                "pay_dynamic",
                "pay_overrun",
                "pay_surplus",
                "pay_paid",
                "pay_m_24M4",
                "pay_m_24M5",
            ],
        )
        # 月份列标签 = 月份本身, 金额右对齐。
        m4 = next(c for c in cols if c.key == "pay_m_24M4")
        self.assertEqual(m4.label, "24M4")
        self.assertTrue(m4.is_amount)
        self.assertEqual(m4.align, "right")


class PaymentRowsTest(unittest.TestCase):
    """条18: 付款视角改为科目层级折叠树(L1/L2/L3 父子小计) + 底部合计行。"""

    def _timeline(self):
        return MonthlyPaymentTimeline(
            project_id="P1",
            months=["24M4", "24M5"],
            by_code={
                "06-11-0010": {"24M4": 100.0, "24M5": 200.0},
                "33-70-0000": {"24M4": 0.0, "24M5": 50.0},
            },
            code_total={"06-11-0010": 300.0, "33-70-0000": 50.0},
        )

    @staticmethod
    def _by_token(rows):
        """{Cost Code 裸码 → 行}; 合计行键 = "合计"。pay_code 带层级缩进, 取首 token。"""
        out = {}
        for r in rows:
            txt = (r.cells.get("pay_code") or "").strip()
            out["合计" if txt == "合计" else (txt.split()[0] if txt else "")] = r
        return out

    def test_tree_has_parents_leaf_and_total(self):
        rows = build_payment_rows(self._timeline(), {"06-11-0010": "钢筋"})
        by = self._by_token(rows)
        # L3 叶子 + 自动生成的 L1/L2 父级小计行 + 底部合计行。
        for code in ("06-00-0000", "06-11-0000", "06-11-0010", "33-00-0000", "33-70-0000", "合计"):
            self.assertIn(code, by, code)
        # 折叠层级取自 Cost Code(供 widget 左上角行折叠)。
        self.assertEqual(by["06-00-0000"].cost_code_level, 1)
        self.assertEqual(by["06-11-0000"].cost_code_level, 2)
        self.assertEqual(by["06-11-0010"].cost_code_level, 3)
        self.assertEqual(by["33-70-0000"].cost_code_level, 2)  # aa-bb-0000 = L2
        self.assertEqual(by["合计"].cost_code_level, 0)  # 合计行永不折叠

    def test_leaf_and_parent_rollup(self):
        rows = build_payment_rows(self._timeline(), {"06-11-0010": "钢筋"})
        by = self._by_token(rows)
        leaf = by["06-11-0010"]
        self.assertEqual(leaf.cells["pay_desc"], "钢筋")
        self.assertEqual(leaf.cells["pay_paid"], "300.00")
        self.assertEqual(leaf.cells[month_column_key("24M4")], "100.00")
        self.assertEqual(leaf.cells[month_column_key("24M5")], "200.00")
        # 父级小计 = Σ 子级(此处唯一子级 → 等于叶子)。
        self.assertEqual(by["06-11-0000"].cells["pay_paid"], "300.00")
        self.assertEqual(by["06-00-0000"].cells[month_column_key("24M5")], "200.00")
        # 0 金额显示空串(稀疏更干净)。
        self.assertEqual(by["33-70-0000"].cells[month_column_key("24M4")], "")
        self.assertEqual(by["33-70-0000"].cells[month_column_key("24M5")], "50.00")

    def test_total_row_sums_own(self):
        rows = build_payment_rows(self._timeline())
        total = self._by_token(rows)["合计"]
        # 各月/已付款 = Σ 各码 own(不重复加父级小计)。
        self.assertEqual(total.cells[month_column_key("24M4")], "100.00")  # 100 + 0
        self.assertEqual(total.cells[month_column_key("24M5")], "250.00")  # 200 + 50
        self.assertEqual(total.cells["pay_paid"], "350.00")  # 300 + 50

    def test_pay_overrun_and_surplus_strict_greater_split(self):
        # owner 2026-06-24 大改造: 旧 G2 带符号超支已退役。新规则: 超支与结余严格 > 拆两列, 否则空白。
        # amounts_by_code 由科目视角传 unincurred_display/overrun_display/surplus_display(M3 跨视角统一)。
        amounts = {
            "06-11-0010": {
                "budget": 1000.0,
                "dynamic": 1200.0,
                "desc": "钢筋",
                "unincurred_display": None,
                "overrun_display": 200.0,  # 1200 > 1000
                "surplus_display": None,
            },
            "33-70-0000": {
                "budget": 500.0,
                "dynamic": 300.0,
                "desc": "电",
                "unincurred_display": 200.0,
                "overrun_display": None,
                "surplus_display": 200.0,  # 500 > 300
            },
        }
        rows = build_payment_rows(self._timeline(), amounts_by_code=amounts)
        by = self._by_token(rows)
        self.assertEqual(by["06-11-0010"].cells["pay_overrun"], "200.00")
        self.assertEqual(by["06-11-0010"].cells["pay_surplus"], "")  # 严格 > 结余 None
        self.assertEqual(by["33-70-0000"].cells["pay_overrun"], "")  # 严格 > 超支 None
        self.assertEqual(by["33-70-0000"].cells["pay_surplus"], "200.00")
        # 合计 = Σ 叶子: 超支 200, 结余 200 (分别在不同叶子上, 跨叶子各自有值)
        self.assertEqual(by["合计"].cells["pay_overrun"], "200.00")
        self.assertEqual(by["合计"].cells["pay_surplus"], "200.00")

    def test_all_codes_shows_full_dict_including_empty(self):
        # owner 2026-06-15: 传整套科目释义(all_codes) → 没金额的码也排上(空), 与科目视角口径一致。
        rows = build_payment_rows(
            self._timeline(),
            all_codes=["01-21-0016", "06-11-0010", "09-99-0000"],  # 09-99-0000 无任何数据
        )
        by = self._by_token(rows)
        self.assertIn("09-99-0000", by)  # 无金额的字典码也显示
        self.assertEqual(by["09-99-0000"].cells["pay_paid"], "")  # 空(无金额)
        self.assertEqual(by["06-11-0010"].cells["pay_paid"], "300.00")  # 有数据照常
        self.assertIn("合计", by)

    def test_no_all_codes_keeps_only_data_rows(self):
        # 不传 all_codes → 退回旧行为(只排有数据的码), 纯函数单测/无字典场景不破。
        rows = build_payment_rows(self._timeline())
        by = self._by_token(rows)
        self.assertNotIn("09-99-0000", by)
        self.assertIn("06-11-0010", by)

    def test_rows_use_subject_view_level_colors(self):
        # owner 2026-06-15: 付款上表配色与科目视角一致(共享 ui_colors.COST_CODE_LEVEL_BG)。
        from costflow import ui_colors

        rows = build_payment_rows(self._timeline(), {"06-11-0010": "钢筋"})
        by = self._by_token(rows)
        self.assertEqual(by["06-00-0000"].background, ui_colors.COST_CODE_LEVEL_BG[1])
        self.assertEqual(by["06-11-0000"].background, ui_colors.COST_CODE_LEVEL_BG[2])
        self.assertEqual(by["06-11-0010"].background, ui_colors.COST_CODE_LEVEL_BG[3])

    def test_code_column_indented_and_combined(self):
        # item6: Code 列显 combined「code␠英文描述」; 层级缩进显出树形。
        rows = build_payment_rows(
            self._timeline(),
            {"06-11-0010": "钢筋"},
            None,
            {"06-11-0010": "06-11-0010 Rebar"},
        )
        by = self._by_token(rows)
        # L3 叶子: 4 空格缩进 + combined。
        self.assertEqual(by["06-11-0010"].cells["pay_code"], "    06-11-0010 Rebar")
        # L1 父级无缩进; 字典没 combined → 退回裸码。
        self.assertEqual(by["06-00-0000"].cells["pay_code"], "06-00-0000")
        # L2 父级 2 空格缩进。
        self.assertEqual(by["06-11-0000"].cells["pay_code"], "  06-11-0000")

    def test_budget_dynamic_columns_from_amounts(self):
        # #7(超预算码): 已发生 6000 > 预算 5000 → 动态 = max(已发生, 预算) = 6000(口径自洽)。
        amounts = {
            "06-11-0010": {
                "budget": 5000.0,
                "incurred": 6000.0,
                "dynamic": 6000.0,
                "desc": "钢筋(口径)",
            },
        }
        rows = build_payment_rows(self._timeline(), {}, amounts)
        by = self._by_token(rows)
        leaf = by["06-11-0010"]
        self.assertEqual(leaf.cells["pay_budget"], "5,000.00")
        self.assertEqual(leaf.cells["pay_dynamic"], "6,000.00")
        # desc 缺主映射时回退科目口径 desc。
        self.assertEqual(leaf.cells["pay_desc"], "钢筋(口径)")
        # 动态成本卷到父级(L1/L2 = Σ 子级); 预算 own 不卷 → 父级预算空。
        self.assertEqual(by["06-11-0000"].cells["pay_dynamic"], "6,000.00")
        self.assertEqual(by["06-00-0000"].cells["pay_dynamic"], "6,000.00")
        self.assertEqual(by["06-11-0000"].cells["pay_budget"], "")
        # 无口径金额的码 → 预算/动态列空。
        self.assertEqual(by["33-70-0000"].cells["pay_budget"], "")
        self.assertEqual(by["33-70-0000"].cells["pay_dynamic"], "")
        # #7 合计行: 预算 = 叶子去重和(单叶 5000); 动态 = **总额级** Σ已发生 + max(0,Σ预算−Σ已发生)
        # = 6000 + max(0, 5000−6000) = 6000(= max(已发生总, 预算总), 与科目 footer 同口径, 不逐码相加)。
        total = by["合计"]
        self.assertEqual(total.cells["pay_budget"], "5,000.00")
        self.assertEqual(total.cells["pay_dynamic"], "6,000.00")


if __name__ == "__main__":
    unittest.main()

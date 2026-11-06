"""大改造III C1b: 付款视角列/行构建(从按月时间轴数据)。"""

import unittest

from costflow.services.i18n import current_language, set_language
from costflow.services.payment_timeline import MonthlyPaymentTimeline
from costflow.views.payment_view import (
    build_payment_columns,
    build_payment_rows,
    is_payment_total_row,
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

    def setUp(self):
        # These retained label assertions explicitly exercise Chinese chrome.
        # unittest cleanups restore the caller's language even after failure.
        self.addCleanup(set_language, current_language())
        set_language("zh")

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

    def test_footer_identity_and_amounts_are_stable_across_languages(self):
        numeric_cells = None
        for language, label in (("zh", "合计"), ("en", "Total")):
            with self.subTest(language=language):
                set_language(language)
                rows = build_payment_rows(self._timeline())
                totals = [row for row in rows if is_payment_total_row(row)]
                self.assertEqual(len(totals), 1)
                total = totals[0]
                self.assertIs(rows[-1], total)
                self.assertEqual(total.row_id, "__pay_total__P1")
                self.assertEqual(total.cost_code_level, 0)
                self.assertEqual(total.cells["pay_code"], label)
                self.assertEqual(total.cells["pay_paid"], "350.00")
                self.assertEqual(total.cells[month_column_key("24M4")], "100.00")
                self.assertEqual(total.cells[month_column_key("24M5")], "250.00")
                current = {key: value for key, value in total.cells.items()
                           if key not in {"pay_code", "pay_desc"}}
                if numeric_cells is None:
                    numeric_cells = current
                else:
                    self.assertEqual(current, numeric_cells)

    def test_pay_overrun_and_surplus_strict_greater_split(self):
        # 超支/结余各自计算且只在一级科目拥有汇总值；二级行不重复承载。
        amounts = {
            "06-00-0000": {  # 一级, 超支
                "budget": 0.0,
                "budget_display": 1000.0,
                "incurred": 0.0,
                "dynamic": 0.0,
                "dynamic_display": 1200.0,
                "has_budget_display": True,
                "desc": "粗木",
                "unincurred_display": None,
                "overrun_display": 200.0,  # 1200 > 1000
                "surplus_display": None,
            },
            "06-11-0000": {
                "budget": 1000.0,
                "incurred": 1200.0,
                "dynamic": 1200.0,
                "dynamic_display": 1200.0,
                "desc": "粗木",
                "unincurred_display": None,
                "overrun_display": None,
                "surplus_display": None,
            },
            "33-00-0000": {  # 一级, 结余
                "budget": 0.0,
                "budget_display": 500.0,
                "incurred": 0.0,
                "dynamic": 0.0,
                "dynamic_display": 300.0,
                "has_budget_display": True,
                "desc": "电",
                "unincurred_display": 0.0,
                "overrun_display": None,
                "surplus_display": 200.0,  # 500 > 300
            },
            "33-70-0000": {
                "budget": 500.0,
                "incurred": 300.0,
                "dynamic": 300.0,
                "dynamic_display": 300.0,
                "desc": "电",
                "unincurred_display": 200.0,
                "overrun_display": None,
                "surplus_display": None,
            },
        }
        rows = build_payment_rows(self._timeline(), amounts_by_code=amounts)
        by = self._by_token(rows)
        self.assertEqual(by["06-00-0000"].cells["pay_overrun"], "200.00")
        self.assertEqual(by["06-11-0000"].cells["pay_overrun"], "")
        self.assertEqual(by["33-00-0000"].cells["pay_surplus"], "200.00")
        self.assertEqual(by["33-70-0000"].cells["pay_surplus"], "")
        self.assertEqual(by["合计"].cells["pay_dynamic"], "1,500.00")
        self.assertEqual(by["合计"].cells["pay_overrun"], "200.00")
        self.assertEqual(by["合计"].cells["pay_surplus"], "200.00")

    def test_financial_display_preserves_l1_l2_facts_and_hides_l3_variance(self):
        """付款行与科目视角同口径，合计已发生以权威项目锚为准。"""

        amounts = {
            "06-00-0000": {
                "budget": 0.0,
                "budget_display": 1_000.0,
                "incurred": 10.0,
                "dynamic": 0.0,
                "dynamic_display": 1_050.0,
                "unincurred_display": None,
                "overrun_display": 50.0,
                "surplus_display": None,
            },
            "06-11-0000": {
                "budget": 600.0,
                "incurred": 20.0,
                "dynamic": 600.0,
                "dynamic_display": 600.0,
                # 旧快照可能残留非一级超支/结余；付款视角不得显示。
                "overrun_display": 111.0,
                "surplus_display": 222.0,
            },
            "06-11-0010": {
                "budget": 400.0,
                "incurred": 30.0,
                "dynamic": 400.0,
                "dynamic_display": 400.0,
                "overrun_display": 333.0,
                "surplus_display": 444.0,
            },
        }

        rows = build_payment_rows(
            self._timeline(),
            amounts_by_code=amounts,
            budget_total=1_000.0,
            incurred_total=1_050.0,
        )
        by = self._by_token(rows)

        self.assertEqual(by["06-00-0000"].cells["pay_budget"], "1,000.00")
        self.assertEqual(by["06-00-0000"].cells["pay_overrun"], "50.00")
        self.assertEqual(by["06-11-0000"].cells["pay_overrun"], "111.00")
        self.assertEqual(by["06-11-0000"].cells["pay_surplus"], "222.00")
        self.assertEqual(by["06-11-0010"].cells["pay_overrun"], "")
        self.assertEqual(by["06-11-0010"].cells["pay_surplus"], "")
        # 合计优先使用权威已发生 1,050；不重加各层 incurred。
        totals = [row for row in rows if is_payment_total_row(row)]
        self.assertEqual(len(totals), 1)
        self.assertIs(rows[-1], totals[0])
        self.assertEqual(totals[0].cells["pay_dynamic"], "1,050.00")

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
            {
                "06-00-0000": "06-00-0000 Rough Carpentry",
                "06-11-0000": "06-11-0000 Wood Framing",
                "06-11-0010": "06-11-0010 Rebar",
            },
        )
        by = self._by_token(rows)
        # L3 叶子: 4 空格缩进 + combined。
        self.assertEqual(by["06-11-0010"].cells["pay_code"], "    06-11-0010 Rebar")
        # L1 父级无缩进，也严格使用 code + 英文描述。
        self.assertEqual(
            by["06-00-0000"].cells["pay_code"],
            "06-00-0000 Rough Carpentry",
        )
        # L2 父级 2 空格缩进。
        self.assertEqual(
            by["06-11-0000"].cells["pay_code"],
            "  06-11-0000 Wood Framing",
        )

    def test_code_missing_english_description_keeps_raw_code_and_marks_yellow(self):
        from costflow import ui_colors

        rows = build_payment_rows(self._timeline(), combined_by_code={})
        leaf = self._by_token(rows)["06-11-0010"]
        self.assertEqual(leaf.cells["pay_code"], "    06-11-0010")
        self.assertEqual(
            leaf.cell_backgrounds["pay_code"],
            ui_colors.RECOGNITION_UNMATCHED,
        )

        chinese_only = build_payment_rows(
            self._timeline(),
            combined_by_code={"06-11-0010": "06-11-0010 钢筋"},
        )
        chinese_leaf = self._by_token(chinese_only)["06-11-0010"]
        self.assertEqual(chinese_leaf.cells["pay_code"], "    06-11-0010")
        self.assertEqual(
            chinese_leaf.cell_backgrounds["pay_code"],
            ui_colors.RECOGNITION_UNMATCHED,
        )

    def test_budget_dynamic_columns_from_amounts(self):
        # owner 2026-06-26 (560 报障): pay_dynamic 取 dynamic_display(层级口径), 逐码直接显示(不再卷 own)。
        # 二级 06-11-0000: 已发生 6000 > 预算 5000 → 动态 6000(待发生空), 超支 1000。
        amounts = {
            "06-11-0000": {
                "budget": 5000.0,
                "incurred": 6000.0,
                "dynamic": 6000.0,
                "dynamic_display": 6000.0,
                "overrun_display": 1000.0,
                "desc": "钢筋(口径)",
            },
        }
        rows = build_payment_rows(self._timeline(), {}, amounts)
        by = self._by_token(rows)
        leaf = by["06-11-0000"]
        self.assertEqual(leaf.cells["pay_budget"], "5,000.00")
        self.assertEqual(leaf.cells["pay_dynamic"], "6,000.00")
        # desc 缺主映射时回退科目口径 desc。
        self.assertEqual(leaf.cells["pay_desc"], "钢筋(口径)")
        # 无口径金额的码 → 预算/动态列空。
        self.assertEqual(by["33-70-0000"].cells["pay_budget"], "")
        self.assertEqual(by["33-70-0000"].cells["pay_dynamic"], "")
        # 合计行: 预算 = 叶子去重和 5000; 动态 = 已发生 6000 + 待发生 0 = 6000。
        total = by["合计"]
        self.assertEqual(total.cells["pay_budget"], "5,000.00")
        self.assertEqual(total.cells["pay_dynamic"], "6,000.00")

    def test_l2_l3_budget_uses_same_scope_display_as_cost_code_view(self):
        amounts = {
            "06-00-0000": {
                "budget": 0.0,
                "budget_display": 2000.0,
                "dynamic_display": 2000.0,
            },
            "06-11-0000": {
                "budget": 0.0,
                "budget_display": 2000.0,
                "dynamic_display": 2000.0,
            },
            "06-11-0010": {
                "budget": 2000.0,
                "budget_display": 2000.0,
                "dynamic_display": 2000.0,
            },
        }

        rows = build_payment_rows(self._timeline(), {}, amounts)
        by = self._by_token(rows)

        self.assertEqual(by["06-00-0000"].cells["pay_budget"], "2,000.00")
        self.assertEqual(by["06-11-0000"].cells["pay_budget"], "2,000.00")
        self.assertEqual(by["06-11-0010"].cells["pay_budget"], "2,000.00")
        self.assertEqual(by["合计"].cells["pay_budget"], "2,000.00")


if __name__ == "__main__":
    unittest.main()

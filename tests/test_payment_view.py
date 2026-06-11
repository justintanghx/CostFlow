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
        self.assertEqual(
            keys,
            [
                "pay_code",
                "pay_desc",
                "pay_budget",
                "pay_dynamic",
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

    def test_rows_one_per_code_with_months(self):
        rows = build_payment_rows(self._timeline(), {"06-11-0010": "钢筋"})
        self.assertEqual([r.cells["pay_code"] for r in rows], ["06-11-0010", "33-70-0000"])
        r0 = rows[0]
        self.assertEqual(r0.cells["pay_desc"], "钢筋")
        self.assertEqual(r0.cells["pay_paid"], "300.00")
        self.assertEqual(r0.cells[month_column_key("24M4")], "100.00")
        self.assertEqual(r0.cells[month_column_key("24M5")], "200.00")
        # 折叠层级取自 Cost Code(L3 叶子)。
        self.assertEqual(r0.cost_code_level, 3)
        # 0 金额显示空串(稀疏更干净)。
        r1 = rows[1]
        self.assertEqual(r1.cells[month_column_key("24M4")], "")
        self.assertEqual(r1.cells[month_column_key("24M5")], "50.00")

    def test_code_column_shows_combined(self):
        # item6(第二验收批): Code 列要显 combined「code␠英文描述」, 与科目视角一致(不再只显数字码)。
        rows = build_payment_rows(
            self._timeline(),
            {"06-11-0010": "钢筋"},
            None,
            {"06-11-0010": "06-11-0010 Rebar"},
        )
        self.assertEqual(rows[0].cells["pay_code"], "06-11-0010 Rebar")
        # 字典里没有的码 → 退回裸码(不报错)。
        self.assertEqual(rows[1].cells["pay_code"], "33-70-0000")

    def test_budget_dynamic_columns_from_amounts(self):
        amounts = {
            "06-11-0010": {"budget": 5000.0, "dynamic": 4200.0, "desc": "钢筋(口径)"},
        }
        rows = build_payment_rows(self._timeline(), {}, amounts)
        r0 = rows[0]  # 06-11-0010
        self.assertEqual(r0.cells["pay_budget"], "5,000.00")
        self.assertEqual(r0.cells["pay_dynamic"], "4,200.00")
        # desc 缺主映射时回退科目口径 desc。
        self.assertEqual(r0.cells["pay_desc"], "钢筋(口径)")
        # 无口径金额的码 → 预算/动态列空。
        r1 = rows[1]  # 33-70-0000
        self.assertEqual(r1.cells["pay_budget"], "")
        self.assertEqual(r1.cells["pay_dynamic"], "")


if __name__ == "__main__":
    unittest.main()

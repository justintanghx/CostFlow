"""大改造III D-M2c: 成本报告 4 图渲染(→ base64 PNG data URI; 空数据优雅降级)。"""

import unittest

from costflow.services.cost_report_charts import (
    _fmt_amount,
    bar_budget_vs_dynamic_png,
    bar_current_vs_previous_png,
    history_png,
    pie_png,
)

try:
    import matplotlib  # noqa: F401

    _HAS_MPL = True
except Exception:
    _HAS_MPL = False


def _is_png_uri(s: str) -> bool:
    return isinstance(s, str) and s.startswith("data:image/png;base64,") and len(s) > 100


class FmtAmountUSDTest(unittest.TestCase):
    """金额标注一律美元(美制单位), 紧凑式 $K/$M/$B; 不再出现人民币 ¥ 或中文 万/亿。"""

    def test_usd_compact_format(self):
        self.assertEqual(_fmt_amount(63422.28), "$63.4K")
        self.assertEqual(_fmt_amount(1_234_567), "$1.23M")
        self.assertEqual(_fmt_amount(2_500_000_000), "$2.50B")
        self.assertEqual(_fmt_amount(850), "$850")
        self.assertEqual(_fmt_amount(0), "$0")

    def test_no_rmb_or_chinese_scale(self):
        for v in (63422.28, 1_234_567, 2_500_000_000, 850):
            s = _fmt_amount(v)
            self.assertNotIn("¥", s)
            self.assertNotIn("￥", s)
            self.assertNotIn("万", s)
            self.assertNotIn("亿", s)
            self.assertTrue(s.startswith("$"), s)


class ChartsTest(unittest.TestCase):
    def test_empty_inputs_return_blank(self):
        # 空数据一律空串(报告省略该图), 不依赖 matplotlib。
        self.assertEqual(pie_png({}), "")
        self.assertEqual(pie_png({"人工费": 0.0}), "")  # 全 0
        self.assertEqual(bar_budget_vs_dynamic_png({}), "")
        self.assertEqual(bar_current_vs_previous_png({}, {}), "")
        self.assertEqual(history_png({"labels": [], "dynamics": []}), "")

    @unittest.skipUnless(_HAS_MPL, "需要 matplotlib")
    def test_pie_renders_png(self):
        uri = pie_png({"人工费": 100.0, "材料费": 60.0, "分包商费用": 40.0})
        self.assertTrue(_is_png_uri(uri))

    @unittest.skipUnless(_HAS_MPL, "需要 matplotlib")
    def test_budget_vs_dynamic_renders(self):
        l1 = {"06-00-0000": {"desc": "框架", "budget": 180.0, "dynamic": 200.0}}
        self.assertTrue(_is_png_uri(bar_budget_vs_dynamic_png(l1)))

    @unittest.skipUnless(_HAS_MPL, "需要 matplotlib")
    def test_current_vs_previous_renders_union(self):
        now = {"06-00-0000": {"dynamic": 200.0}, "33-00-0000": {"dynamic": 90.0}}
        prev = {"06-00-0000": {"dynamic": 150.0}}
        self.assertTrue(_is_png_uri(bar_current_vs_previous_png(now, prev)))

    @unittest.skipUnless(_HAS_MPL, "需要 matplotlib")
    def test_history_renders(self):
        series = {
            "labels": ["24-04-01 10:00", "24-05-01 10:00"],
            "dynamics": [180.0, 220.0],
            "budget_line": 200.0,
        }
        self.assertTrue(_is_png_uri(history_png(series)))


if __name__ == "__main__":
    unittest.main()

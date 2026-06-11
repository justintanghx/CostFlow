"""大改造III C1c: 付款视角柱线图(每月总额计算 + 控件构建/降级)。"""

import unittest

from PyQt6.QtWidgets import QApplication, QWidget

from costflow.services.payment_timeline import MonthlyPaymentTimeline
from costflow.views.payment_chart import _bar_index_at, monthly_totals, payment_chart_widget

_app = QApplication.instance() or QApplication([])


def _timeline():
    return MonthlyPaymentTimeline(
        project_id="P1",
        months=["24M4", "24M5"],
        by_code={
            "06-11-0010": {"24M4": 100.0, "24M5": 200.0},
            "33-70-0000": {"24M4": 0.0, "24M5": 50.0},
        },
        code_total={"06-11-0010": 300.0, "33-70-0000": 50.0},
    )


class MonthlyTotalsTest(unittest.TestCase):
    def test_sum_across_codes_per_month(self):
        months, totals = monthly_totals(_timeline())
        self.assertEqual(months, ["24M4", "24M5"])
        self.assertEqual(totals, [100.0, 250.0])  # 100+0 / 200+50

    def test_empty_timeline(self):
        months, totals = monthly_totals(MonthlyPaymentTimeline(project_id="P0"))
        self.assertEqual((months, totals), ([], []))


class ChartWidgetTest(unittest.TestCase):
    def test_widget_builds(self):
        w = payment_chart_widget(_timeline())
        self.assertIsInstance(
            w, QWidget
        )  # matplotlib 在则 FigureCanvas, 否则降级 QLabel(也是 QWidget)
        w.deleteLater()

    def test_empty_does_not_crash(self):
        w = payment_chart_widget(MonthlyPaymentTimeline(project_id="P0"))
        self.assertIsInstance(w, QWidget)
        w.deleteLater()

    def test_title_reflects_granularity(self):
        # owner 反馈2: 切季度后图标题应变「按季度支付额」, 不再硬编码「按月」。
        from costflow.services.i18n import set_language

        set_language("zh")
        self.addCleanup(lambda: set_language("zh"))
        try:
            import matplotlib  # noqa: F401
        except Exception:
            self.skipTest("matplotlib 未装, 图降级为标签")
        tl = MonthlyPaymentTimeline(
            project_id="P1", months=["24Q2"], by_code={"x": {"24Q2": 10.0}}, code_total={"x": 10.0}
        )
        w = payment_chart_widget(tl, None, "quarter")
        title = w.figure.axes[0].get_title()
        self.assertEqual(title, "按季度支付额")
        w.deleteLater()
        w2 = payment_chart_widget(tl, None, "week")
        self.assertEqual(w2.figure.axes[0].get_title(), "按周支付额")
        w2.deleteLater()

    def test_title_english(self):
        # E 长尾: 英文界面图标题随语言切。
        from costflow.services.i18n import set_language

        try:
            import matplotlib  # noqa: F401
        except Exception:
            self.skipTest("matplotlib 未装")
        self.addCleanup(lambda: set_language("zh"))
        set_language("en")
        tl = MonthlyPaymentTimeline(
            project_id="P1", months=["24Q2"], by_code={"x": {"24Q2": 10.0}}, code_total={"x": 10.0}
        )
        w = payment_chart_widget(tl, None, "quarter")
        self.assertEqual(w.figure.axes[0].get_title(), "Payment by Quarter")
        w.deleteLater()


class BarHitTest(unittest.TestCase):
    """req#17: 鼠标 x → 命中第几根柱(hover 高亮的命中判定)。"""

    def test_inside_bar_returns_index(self):
        self.assertEqual(_bar_index_at(0.0, 3), 0)
        self.assertEqual(_bar_index_at(1.05, 3), 1)  # 1±0.3 内
        self.assertEqual(_bar_index_at(2.0, 3), 2)

    def test_gap_between_bars_returns_none(self):
        self.assertIsNone(_bar_index_at(0.5, 3))  # 柱 0/1 之间的空隙(>0.3)
        self.assertIsNone(_bar_index_at(1.5, 3))

    def test_out_of_range_or_no_bars(self):
        self.assertIsNone(_bar_index_at(-1.0, 3))
        self.assertIsNone(_bar_index_at(5.0, 3))
        self.assertIsNone(_bar_index_at(0.0, 0))
        self.assertIsNone(_bar_index_at(None, 3))


if __name__ == "__main__":
    unittest.main()

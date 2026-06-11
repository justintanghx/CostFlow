"""大改造III C1c: 付款视角柱线图(每月总额计算 + 控件构建/降级)。"""

import unittest

from PyQt6.QtWidgets import QApplication, QWidget

from costflow.services.payment_timeline import MonthlyPaymentTimeline
from costflow.views.payment_chart import monthly_totals, payment_chart_widget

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


if __name__ == "__main__":
    unittest.main()

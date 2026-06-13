"""大改造III Stage2b/2c: 指标(建面/基准) + 付款 左上角只加「行」折叠(列由各自现有控件管, owner)。"""

import unittest

from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


def _building_matrix():
    from costflow.services.indicator_views import area_unit_rates_for_project
    from costflow.views.metrics_view import build_building_matrix

    amounts = {
        "01-00-0000": {"budget": 400.0, "dynamic": 360.0, "desc": "一般要求"},
        "01-11-0000": {"budget": 200.0, "dynamic": 180.0, "desc": "测量"},
        "01-11-0010": {"budget": 200.0, "dynamic": 180.0, "desc": "测量人工"},
    }
    per = {"P1": area_unit_rates_for_project(amounts, {"building_area": 2000, "living_area": 1800})}
    return build_building_matrix(per, ["P1"], {"P1": "甲"})


class MetricsRowFoldTest(unittest.TestCase):
    def test_building_corner_row_only(self):
        from costflow.views.metrics_widget import MetricsViewWidget

        w = MetricsViewWidget()
        try:
            w.load(_building_matrix(), None, None)
            ctl = w._metric_corners.get("building")
            self.assertIsNotNone(ctl)
            self.assertTrue(ctl.corner._show_row)  # 行 折叠
            self.assertFalse(ctl.corner._show_col)  # 列 由「预算/动态/全部」管, 不显列轴
        finally:
            w.deleteLater()

    def test_building_row_fold_hides_deeper(self):
        from costflow.views.metrics_widget import MetricsViewWidget

        w = MetricsViewWidget()
        try:
            w.load(_building_matrix(), None, None)
            ctl = w._metric_corners["building"]
            ctl.set_levels(1, 4)
            ctl.reapply()
            view = w.table_view("building")
            levels = [
                int(getattr(r, "cost_code_level", 0) or 0) for r in w._loaded["building"].rows
            ]
            for r, lvl in enumerate(levels):
                self.assertEqual(view.isRowHidden(r), lvl > 1, f"row{r} lvl{lvl}")
        finally:
            w.deleteLater()


class PaymentRowFoldTest(unittest.TestCase):
    def _widget(self):
        from costflow.services.payment_timeline import MonthlyPaymentTimeline
        from costflow.views.payment_widget import PaymentViewWidget

        tl = MonthlyPaymentTimeline(
            project_id="P1",
            months=["24M4", "24M5"],
            by_code={
                "01-00-0000": {"24M4": 100.0, "24M5": 0.0},
                "01-11-0010": {"24M4": 100.0, "24M5": 0.0},
            },
            code_total={"01-00-0000": 100.0, "01-11-0010": 100.0},
        )
        w = PaymentViewWidget()
        w.load({"P1": tl}, desc_by_code={"01-00-0000": "一般要求", "01-11-0010": "测量人工"})
        return w

    def test_payment_corner_row_only(self):
        w = self._widget()
        try:
            self.assertTrue(w._payment_corners)
            ctl = w._payment_corners[0]
            self.assertTrue(ctl.corner._show_row)
            self.assertFalse(ctl.corner._show_col)  # 列由 月/周/半月/季度 粒度管
        finally:
            w.deleteLater()


if __name__ == "__main__":
    unittest.main()

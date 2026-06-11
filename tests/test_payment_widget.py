"""大改造III C1d: 付款视角汇总合并(纯) + 复合子标签控件(冒烟)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.payment_timeline import MonthlyPaymentTimeline, merge_timelines
from costflow.views.payment_widget import PaymentViewWidget

_app = QApplication.instance() or QApplication([])


def _p1():
    return MonthlyPaymentTimeline(
        project_id="P1",
        months=["24M4", "24M5"],
        by_code={"A": {"24M4": 100.0, "24M5": 200.0}},
        code_total={"A": 300.0},
    )


def _p2():
    return MonthlyPaymentTimeline(
        project_id="P2",
        months=["24M5", "24M6"],
        by_code={"A": {"24M5": 50.0, "24M6": 30.0}, "B": {"24M5": 10.0, "24M6": 20.0}},
        code_total={"A": 80.0, "B": 30.0},
    )


class MergeTimelinesTest(unittest.TestCase):
    def test_union_months_and_sum_codes(self):
        merged = merge_timelines({"P1": _p1(), "P2": _p2()})
        self.assertEqual(merged.months, ["24M4", "24M5", "24M6"])
        self.assertEqual(merged.by_code["A"], {"24M4": 100.0, "24M5": 250.0, "24M6": 30.0})
        self.assertEqual(merged.by_code["B"], {"24M4": 0.0, "24M5": 10.0, "24M6": 20.0})
        self.assertEqual(merged.code_total["A"], 380.0)
        self.assertEqual(merged.code_total["B"], 30.0)

    def test_empty(self):
        self.assertEqual(merge_timelines({}).months, [])


class PaymentWidgetTest(unittest.TestCase):
    def test_tabs_summary_first_then_projects(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1(), "P2": _p2()}, project_names={"P1": "项目一", "P2": "项目二"})
        self.assertEqual(w.tab_labels(), ["汇总", "项目一", "项目二"])

    def test_empty_shows_placeholder(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({})
        self.assertEqual(w.tab_labels(), ["付款"])

    def test_export_sheets_roundtrip(self):
        import os
        import tempfile

        from openpyxl import load_workbook

        from costflow.services.excel_workbook_export import export_views

        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(
            {"P1": _p1(), "P2": _p2()},
            desc_by_code={"A": "钢筋"},
            project_names={"P1": "项目一", "P2": "项目二"},
        )
        sheets = w.export_sheets()
        self.assertEqual([s.name for s in sheets], ["汇总", "项目一", "项目二"])
        h = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        path = h.name
        h.close()
        try:
            export_views(sheets, path)
            wb = load_workbook(path)
            self.assertIn("汇总", wb.sheetnames)
            self.assertEqual(wb["汇总"].cell(1, 1).value, "Cost Code")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_export_sheets_empty(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({})
        self.assertEqual(w.export_sheets(), [])

    def test_granularity_combo_defaults_month_and_emits(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        self.assertEqual(w.current_granularity(), "month")
        self.assertEqual(w._granularity_combo.count(), 4)  # 月/周/半月/季度
        captured = []
        w.granularity_changed.connect(captured.append)
        # 切到「季度」(索引 3)
        w._granularity_combo.setCurrentIndex(3)
        self.assertEqual(w.current_granularity(), "quarter")
        self.assertEqual(captured[-1], "quarter")


if __name__ == "__main__":
    unittest.main()

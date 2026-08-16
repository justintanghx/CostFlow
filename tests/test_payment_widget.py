"""大改造III C1d: 付款视角汇总合并(纯) + 复合子标签控件(冒烟)。"""

import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QDialog, QTableView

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
    def setUp(self):
        from costflow.services.i18n import set_language

        set_language("zh")  # 隔离: 其它用例可能切到 en
        self.addCleanup(lambda: set_language("zh"))

    def test_tabs_summary_first_then_projects(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1(), "P2": _p2()}, project_names={"P1": "项目一", "P2": "项目二"})
        self.assertEqual(w.tab_labels(), ["汇总", "项目一", "项目二"])

    def test_single_project_drops_summary_tab(self):
        # #8(owner 2026-06-18): 单项目无可汇总 → 不显「汇总」标签, 直接只显示该项目。
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1()}, project_names={"P1": "项目一"})
        self.assertEqual(w.tab_labels(), ["项目一"])

    def test_retranslate_uses_source_model_and_stable_total_row_role(self):
        from costflow.services.i18n import set_language

        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1()}, project_names={"P1": "项目一"})
        table = w._tabs.widget(0).findChild(QTableView)
        self.assertIsNotNone(table)

        set_language("en")
        w.retranslate()

        source = table.model().sourceModel()
        self.assertEqual(source.item(source.rowCount() - 1, 0).text(), "Total")

    def test_jump_keeps_the_only_project_tab_without_text_heuristics(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1()}, project_names={"P1": "项目一"})
        captured = []

        class _Picker:
            def __init__(self, projects, **_kwargs):
                captured.extend(projects)

            def exec(self):
                return QDialog.DialogCode.Rejected

        with patch(
            "costflow.views.project_picker_dialog.ProjectPickerDialog",
            _Picker,
        ):
            w._on_jump_clicked()

        self.assertEqual([item["name"] for item in captured], ["项目一"])

    def test_empty_shows_placeholder(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({})
        self.assertEqual(w.tab_labels(), ["付款视角"])  # E-M4: 空态占位标签用视角名(i18n)

    def test_summary_text_reports_real_totals_and_granularity(self):
        # owner 反馈2: 底部「当前展示」要给付款视角自己的口径(项目/CostCode/已付款/粒度), 不是流程 0。
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1(), "P2": _p2()})  # 月格式时间轴, 默认粒度=月
        s = w.summary_text()
        self.assertIn("付款视角", s)
        self.assertIn("项目 2", s)  # 两个项目
        self.assertIn("Cost Code 2", s)  # 合并后 A/B
        self.assertIn("410.00", s)  # 已付款 = 380(A) + 30(B)
        self.assertIn("时间粒度 月", s)

    def test_summary_text_quarter_label(self):
        # 切季度时控制器会重载季度格式时间轴; 模拟之: 粒度=季度 + 季度格式数据 → 标签「季度」。
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w._granularity_combo.setCurrentIndex(3)  # 季度
        qtl = MonthlyPaymentTimeline(
            project_id="P1",
            months=["24Q2"],
            by_code={"A": {"24Q2": 100.0}},
            code_total={"A": 100.0},
        )
        w.load({"P1": qtl})
        self.assertIn("时间粒度 季度", w.summary_text())

    def test_summary_text_empty(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({})
        self.assertIn("没有付款数据", w.summary_text())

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
            self.assertEqual(wb["汇总"].cell(1, 1).value, "科目代码")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_export_sheets_english_names_and_headers(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(
            {"P1": _p1(), "P2": _p2()},
            desc_by_code={"A": "钢筋"},
            project_names={"P1": "项目一", "P2": "项目二"},
        )

        sheets = w.export_sheets(language="en")

        self.assertEqual([s.name for s in sheets], ["Summary", "项目一", "项目二"])
        self.assertEqual(sheets[0].columns[0].label, "Cost Code")
        self.assertEqual(sheets[0].charts[0].title, "Payment by Month")
        self.assertEqual(sheets[0].charts[0].value_title, "Per-Month payment")

    def test_export_sheets_empty(self):
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({})
        self.assertEqual(w.export_sheets(), [])

    def test_export_sheets_include_native_chart(self):
        # owner 2026-06-19: 付款柱状+折线图是「重中之重」, 导出用**原生 Excel 图**(从数据生成, 非图片)。
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1(), "P2": _p2()})
        sheets = w.export_sheets()
        self.assertTrue(all(len(s.charts) >= 1 for s in sheets), [len(s.charts) for s in sheets])
        ch = sheets[0].charts[0]
        self.assertTrue(ch.categories)  # 期间(月份)
        self.assertEqual(len(ch.categories), len(ch.values))  # 每期一个值

    def test_export_native_chart_writes_to_xlsx(self):
        # 端到端: 原生图写进 .xlsx 后, openpyxl 读回该 sheet 里确实有图对象。
        import os
        import tempfile

        from openpyxl import load_workbook

        from costflow.services.excel_workbook_export import export_views

        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        w.load({"P1": _p1()})  # 单项目
        path = os.path.join(tempfile.mkdtemp(), "pay.xlsx")
        export_views(w.export_sheets(), path)
        wb = load_workbook(path)
        ws = wb[wb.sheetnames[-1]]
        self.assertGreaterEqual(len(getattr(ws, "_charts", [])), 1)  # 原生图在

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

    def test_jump_empty_prompt_is_english_in_english_mode(self):
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import set_language

        set_language("en")
        self.addCleanup(lambda: set_language("zh"))
        w = PaymentViewWidget()
        self.addCleanup(w.deleteLater)
        seen = []
        with patch.object(
            QMessageBox,
            "information",
            side_effect=lambda *args: seen.append(args[1:3]),
        ):
            w._on_jump_clicked()
        self.assertEqual(seen, [("Jump to Project", "No project tabs available.")])


if __name__ == "__main__":
    unittest.main()

"""核对结果弹窗(新版, 大改造III F·核对结果重做): 渲染 + 采纳勾选收集 + (6)建议按需生成(offscreen Qt)。"""

import unittest

from PyQt6.QtWidgets import QApplication, QPushButton

from costflow.services.doc_intelligence.review_result import (
    CompareRow,
    ConsistencyRow,
    FileAnalysis,
    ReviewResult,
)
from costflow.views.doc_analysis_dialog import DocAnalysisDialog, _split_label

_app = QApplication.instance() or QApplication([])


def _result():
    fa = FileAnalysis(
        file_name="hd.png",
        project="560 Madrone",
        payee="THE HOME DEPOT",
        doc_type="采购小票",
        total=300.0,
        cost_splits=[
            ("26-05-0020 Rough Electrical Materials", 100.0),
            ("26-08-0020 Finish Electrical Materials", 80.0),
        ],
        receipt_count=2,
        receipt_amounts=[200.0, 100.0],
    )
    table = [
        CompareRow(
            file_name="hd.png",
            expense_names="ROMEX",
            ai_code="26-05-0020 Rough Electrical Materials",
            ai_amount=100.0,
            ai_total=300.0,
            flow_code="",
            flow_amount=None,
            flow_total=300.0,
            adopt=True,
        ),
        CompareRow(
            file_name="hd.png",
            expense_names="OUTLET",
            ai_code="26-08-0020 Finish Electrical Materials",
            ai_amount=80.0,
            ai_total=300.0,
            flow_code="26-08-0020",
            flow_amount=80.0,
            flow_total=300.0,
            adopt=False,
        ),
    ]
    cons = [
        ConsistencyRow("收款单位", "THE HOME DEPOT", "Home Depot", True),
        ConsistencyRow("文件总金额", "300.00", "300.00", True),
    ]
    return ReviewResult(record_id=7, files=[fa], consistency=cons, table=table)


class DocAnalysisDialogTest(unittest.TestCase):
    def test_split_label(self):
        self.assertEqual(
            _split_label("26-05-0020 Rough Electrical Materials"),
            ("26-05-0020", "Rough Electrical Materials"),
        )
        self.assertEqual(_split_label("26-00-0000"), ("26-00-0000", ""))
        self.assertEqual(_split_label(""), ("", ""))

    def test_builds_and_collects_only_adopted(self):
        dlg = DocAnalysisDialog(None, result=_result(), labels={7: "INV-1"})
        self.addCleanup(dlg.deleteLater)
        checked = dlg.checked_rows()
        self.assertEqual(len(checked), 1)  # 仅第一行 adopt=True
        self.assertEqual(checked[0].ai_code, "26-05-0020 Rough Electrical Materials")

    def test_uncheck_drops_all(self):
        dlg = DocAnalysisDialog(None, result=_result())
        self.addCleanup(dlg.deleteLater)
        for _row, cb in dlg._checks:
            cb.setChecked(False)
        self.assertEqual(dlg.checked_rows(), [])

    def test_apply_sets_flag(self):
        dlg = DocAnalysisDialog(None, result=_result())
        self.addCleanup(dlg.deleteLater)
        self.assertFalse(dlg.applied)
        dlg._on_apply()
        self.assertTrue(dlg.applied)

    def test_advice_on_demand_button_calls_provider(self):
        calls = {}

        def provider(fa):
            calls["fa"] = fa
            return "建议：核对 26-05-0020 是否已在合同台账登记。"

        dlg = DocAnalysisDialog(None, result=_result(), advice_provider=provider)
        self.addCleanup(dlg.deleteLater)
        btns = [b for b in dlg.findChildren(QPushButton) if b.text() == "生成 AI 管理建议"]
        self.assertEqual(len(btns), 1)  # 有 provider + advice 空 → 出现按钮
        btns[0].click()
        self.assertIn("fa", calls)  # 点了才调网关(按需, 省 token)

    def test_no_provider_means_no_button(self):
        dlg = DocAnalysisDialog(None, result=_result())  # 不传 provider
        self.addCleanup(dlg.deleteLater)
        btns = [b for b in dlg.findChildren(QPushButton) if b.text() == "生成 AI 管理建议"]
        self.assertEqual(len(btns), 0)


if __name__ == "__main__":
    unittest.main()

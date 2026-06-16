"""核对结果弹窗(新版, 可编辑拆分): 预填/Σ校验拦截/加删行/split_rows/(6)建议按需(offscreen Qt)。"""

import unittest

from PyQt6.QtWidgets import QApplication, QPushButton

from costflow.services.doc_intelligence.review_result import FileAnalysis, ReviewResult
from costflow.views.doc_analysis_dialog import DocAnalysisDialog, PickerButton, _split_label

_app = QApplication.instance() or QApplication([])

PROJECTS = [("p1", "560 Madrone"), ("p2", "61 Irving")]
COST_CODES = [
    ("26-05-0020", "Rough Electrical Materials"),
    ("22-05-0020", "Rough Plumbing Materials"),
]


def _result():
    fa = FileAnalysis(
        file_name="hd.png",
        project="560 Madrone",
        payee="THE HOME DEPOT",
        doc_type="采购小票",
        total=300.0,
        cost_splits=[
            ("26-05-0020 Rough Electrical Materials", 100.0),
            ("22-05-0020 Rough Plumbing Materials", 200.0),
        ],
        receipt_count=1,
        receipt_amounts=[300.0],
    )
    return ReviewResult(record_id=7, files=[fa], consistency=[], table=[])


def _dlg(**kw):
    return DocAnalysisDialog(
        None,
        result=_result(),
        projects=PROJECTS,
        cost_codes=COST_CODES,
        flow_total=300.0,
        default_project="p1",
        **kw,
    )


class PickerButtonTest(unittest.TestCase):
    def test_value_and_display(self):
        b = PickerButton([("26-05-0020", "26-05-0020 Rough Electrical Materials")], "26-05-0020")
        self.addCleanup(b.deleteLater)
        self.assertEqual(b.value(), "26-05-0020")
        self.assertIn("Rough Electrical", b.display())
        b.set_value("")
        self.assertEqual(b.value(), "")


class SplitEditorTest(unittest.TestCase):
    def test_split_label(self):
        self.assertEqual(
            _split_label("26-05-0020 Rough Electrical Materials"),
            ("26-05-0020", "Rough Electrical Materials"),
        )
        self.assertEqual(_split_label("26-00-0000"), ("26-00-0000", ""))

    def test_prefill_two_rows_total_matches_enables_apply(self):
        dlg = _dlg()
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(dlg._rows), 2)  # 预填两条拆分
        self.assertTrue(dlg._btn_apply.isEnabled())  # 100+200=300=流程总额 → 可应用
        rows = dlg.split_rows()
        self.assertEqual({c for _pid, _pn, c, _a in rows}, {"26-05-0020", "22-05-0020"})
        self.assertEqual(round(sum(a for *_x, a in rows), 2), 300.0)
        self.assertTrue(all(pid == "p1" for pid, *_ in rows))  # 默认项目

    def test_total_mismatch_disables_apply(self):
        dlg = _dlg()
        self.addCleanup(dlg.deleteLater)
        dlg._rows[0][2].setText("150")  # 150+200=350 ≠ 300
        self.assertFalse(dlg._btn_apply.isEnabled())  # 对不上 → 禁用应用(owner: 弹窗里调平)

    def test_add_and_remove_row(self):
        dlg = _dlg()
        self.addCleanup(dlg.deleteLater)
        dlg._add_split_row("p2", "22-05-0020", 50.0)
        self.assertEqual(len(dlg._rows), 3)
        dlg._remove_split_row(dlg._rows[0][0])
        self.assertEqual(len(dlg._rows), 2)

    def test_split_rows_skips_incomplete(self):
        dlg = _dlg()
        self.addCleanup(dlg.deleteLater)
        dlg._add_split_row("p1", "", None)  # 无码无额 → split_rows 跳过
        rows = dlg.split_rows()
        self.assertEqual(len(rows), 2)

    def test_no_flow_total_allows_apply(self):
        dlg = DocAnalysisDialog(
            None, result=_result(), projects=PROJECTS, cost_codes=COST_CODES, flow_total=None
        )
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg._btn_apply.isEnabled())  # 总额未知 → 不拦(显示合计)

    def test_advice_on_demand_button_calls_provider(self):
        calls = {}

        def provider(fa):
            calls["fa"] = fa
            return "建议：核对合同台账。"

        dlg = _dlg(advice_provider=provider)
        self.addCleanup(dlg.deleteLater)
        btns = [b for b in dlg.findChildren(QPushButton) if b.text() == "生成 AI 管理建议"]
        self.assertEqual(len(btns), 1)
        btns[0].click()
        self.assertIn("fa", calls)


if __name__ == "__main__":
    unittest.main()

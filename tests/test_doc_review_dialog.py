"""大改造III F-M4: 本地核对审阅弹窗渲染 + 勾选项收集(offscreen Qt)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.doc_intelligence.review import build_record_review
from costflow.services.doc_intelligence.schema import ExtractedDocument
from costflow.services.doc_intelligence.semantic_map import MappingResult
from costflow.views.doc_review_dialog import DocReviewDialog, review_sections_html

_app = QApplication.instance() or QApplication([])


class _FakeMapper:
    def __init__(self, r):
        self._r = r

    def map_document(self, d):
        return self._r


def _review():
    doc = ExtractedDocument(total=1500, vendor="Home Depot", raw_text="560 Madrone lumber")
    mapping = MappingResult(by_code={"06-12-0000": 1500.0}, total=1500)
    system = {
        "amount": 1500,
        "payee": "Home Depot",
        "project_name": "560 Madrone",
        "project_addr": "560 Madrone",
        "cost_code": "",
        "split_amounts": [1500],
    }
    return build_record_review(9, system, doc, _FakeMapper(mapping))


class DocReviewDialogTest(unittest.TestCase):
    def test_sections_html_has_six_sections(self):
        html = review_sections_html(_review())
        for marker in ("① 项目", "② 属什么 Cost Code", "③ 文件金额", "④ 造价指标", "⑤ 成本"):
            self.assertIn(marker, html)

    def test_dialog_builds_and_collects_checked(self):
        dlg = DocReviewDialog(None, reviews=[_review()], labels={9: "INV-1"})
        self.addCleanup(dlg.deleteLater)
        checked = dlg.checked_items()
        # sw_cost_code 系统空 → 默认勾, 且 writable → 出现在勾选项里。
        self.assertTrue(any(it.field == "sw_cost_code" for (_rid, it) in checked))
        self.assertTrue(all(rid == 9 for (rid, _it) in checked))

    def test_uncheck_drops_item(self):
        dlg = DocReviewDialog(None, reviews=[_review()], labels={9: "INV-1"})
        self.addCleanup(dlg.deleteLater)
        for _rid, _it, cb in dlg._checks:
            cb.setChecked(False)
        self.assertEqual(dlg.checked_items(), [])

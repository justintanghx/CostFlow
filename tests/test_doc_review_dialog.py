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


def _multi_code_review():
    """零售小票一票多工种(电气/给排水/瓷砖, 求和=票面总额)→ 触发"一键生成拆分行"。"""
    from costflow.services.doc_intelligence.receipt_classify import TradeSplit

    doc = ExtractedDocument(total=945.18, vendor="Home Depot", raw_text="560 Madrone")
    ts = TradeSplit(
        by_code={"26-00-0000": 300.0, "22-00-0000": 400.0, "09-30-0000": 245.18},
        code_desc={"26-00-0000": "电气", "22-00-0000": "给排水", "09-30-0000": "瓷砖"},
        total=945.18,
        total_source="document",
    )
    mapping = MappingResult(by_code=dict(ts.by_code), total=945.18, trade_split=ts)
    system = {
        "amount": 945.18,
        "payee": "Home Depot",
        "project_name": "560 Madrone",
        "project_addr": "560 Madrone",
        "cost_code": "",
        "split_amounts": [945.18],
    }
    return build_record_review(9, system, doc, _FakeMapper(mapping))


class GenSplitTest(unittest.TestCase):
    """req1: 多工种小票 → 弹窗给"一键生成拆分行"勾选(默认勾) + 收集 + 抑制单码覆盖。"""

    def test_multi_code_offers_one_click_split(self):
        dlg = DocReviewDialog(None, reviews=[_multi_code_review()], labels={9: "HD"})
        self.addCleanup(dlg.deleteLater)
        gen = dlg.receipt_splits_to_generate()
        self.assertEqual(len(gen), 1)
        rid, pairs = gen[0]
        self.assertEqual(rid, 9)
        self.assertEqual({c for c, _a in pairs}, {"26-00-0000", "22-00-0000", "09-30-0000"})
        # 各码已含税摊入, 本例恰好求和=票面总额。
        self.assertAlmostEqual(sum(a for _c, a in pairs), 945.18, places=2)

    def test_multi_code_suppresses_single_writeback(self):
        rv = _multi_code_review()
        # 多工种 → 不再给单码 sw_cost_code 覆盖项(否则与拆多行冲突)。
        self.assertFalse(any(it.field == "sw_cost_code" for it in rv.items))

    def test_uncheck_gen_split_drops_it(self):
        dlg = DocReviewDialog(None, reviews=[_multi_code_review()], labels={9: "HD"})
        self.addCleanup(dlg.deleteLater)
        for _rid, _pairs, cb in dlg._gen_splits:
            cb.setChecked(False)
        self.assertEqual(dlg.receipt_splits_to_generate(), [])

    def test_single_code_keeps_writeback_no_gen_box(self):
        # 单码票仍走原有"单码覆盖", 不出现"一键生成拆分行"。
        dlg = DocReviewDialog(None, reviews=[_review()], labels={9: "INV-1"})
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.receipt_splits_to_generate(), [])
        self.assertTrue(any(it.field == "sw_cost_code" for (_rid, it) in dlg.checked_items()))

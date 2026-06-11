"""大改造III F-M1③: AI 识别文档助手(渲染纯函数 + 对话框 offscreen 冒烟, extractor 注入)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.doc_intelligence import (
    ExtractedDocument,
    LineItem,
    SourceKind,
    extract_document,
)
from costflow.services.doc_intelligence.extract import ExtractionResult
from costflow.services.doc_intelligence.schema import validate_document
from costflow.views.doc_import_dialog import DocImportDialog, extraction_to_html

_app = QApplication.instance() or QApplication([])


class ExtractionHtmlTest(unittest.TestCase):
    def test_structured_rows_rendered(self):
        res = ExtractionResult(kind=SourceKind.STRUCTURED, rows=[["A", "B"], ["1", "2"]])
        html = extraction_to_html(res)
        self.assertIn("结构化文件内容", html)
        self.assertIn("<td>A</td>", html)

    def test_document_with_validation_pass(self):
        doc = ExtractedDocument(
            vendor="Home Depot", total=150, line_items=[LineItem("wood", 3, 50, 150)]
        )
        res = ExtractionResult(
            kind=SourceKind.IMAGE, document=doc, validation=validate_document(doc)
        )
        html = extraction_to_html(res)
        self.assertIn("Home Depot", html)
        self.assertIn("100%", html)
        self.assertIn("✅", html)

    def test_document_low_confidence_shows_issues(self):
        doc = ExtractedDocument(total=120, line_items=[LineItem("x", 2, 50, 120)])  # 2×50≠120
        res = ExtractionResult(
            kind=SourceKind.IMAGE, document=doc, validation=validate_document(doc)
        )
        html = extraction_to_html(res)
        self.assertIn("需人工复核", html)
        self.assertIn("数量×单价", html)

    def test_needs_model_hint(self):
        res = ExtractionResult(kind=SourceKind.IMAGE, needs_model=True, error="需本地 AI")
        html = extraction_to_html(res)
        self.assertIn("本地 AI", html)

    def test_none_safe(self):
        self.assertIn("无结果", extraction_to_html(None))


class DocImportDialogTest(unittest.TestCase):
    def test_run_with_injected_extractor_renders(self):
        captured = {}

        def fake_extractor(path):
            captured["path"] = path
            doc = ExtractedDocument(
                vendor="甲公司", total=300, line_items=[LineItem("a", 1, 300, 300)]
            )
            return ExtractionResult(
                kind=SourceKind.IMAGE, document=doc, validation=validate_document(doc)
            )

        dlg = DocImportDialog(extractor=fake_extractor)
        self.addCleanup(dlg.deleteLater)
        dlg.set_path("receipt.png")
        # 同步跑 worker.run() 逻辑: 直接调内部以避开线程时序。
        dlg._on_done(fake_extractor("receipt.png"))
        self.assertEqual(captured["path"], "receipt.png")
        self.assertIn("甲公司", dlg.result.toHtml())

    def test_no_extractor_degrades(self):
        dlg = DocImportDialog(extractor=None)
        self.addCleanup(dlg.deleteLater)
        dlg.set_path("x.png")
        dlg._run()
        self.assertIn("未配置识别器", dlg.result.toHtml())

    def test_exception_result_shown(self):
        dlg = DocImportDialog(extractor=lambda p: None)
        self.addCleanup(dlg.deleteLater)
        dlg._on_done(RuntimeError("boom"))
        self.assertIn("识别失败", dlg.result.toHtml())

    def test_structured_extract_end_to_end_no_model(self):
        # 结构化文件不需模型: 真走 extract_document。
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8", newline=""
        ) as f:
            f.write("Code,Amt\n01-00-0000,1000\n")
            path = f.name
        res = extract_document(path)
        html = extraction_to_html(res)
        self.assertIn("01-00-0000", html)


if __name__ == "__main__":
    unittest.main()

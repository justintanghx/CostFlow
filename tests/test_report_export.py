"""Focused tests for cost report PDF/Word export helpers."""

import os
import tempfile
import unittest

import pytest
from PyQt6.QtGui import QTextDocument

from costflow.services.cost_report_charts import pie_png
from costflow.services.report_export import (
    export_pdf,
    export_word_doc,
    register_data_images,
    word_doc_html,
)

pytestmark = pytest.mark.usefixtures("qapp")

_REPORT = "<div><h1>成本报告</h1><table><tr><td>钢筋</td><td>100.00</td></tr></table>{img}</div>"


def _report_with_image():
    uri = pie_png({"人工费": 100.0, "材料费": 60.0})
    return _REPORT.format(img=f'<img src="{uri}"/>' if uri else "")


class WordDocTest(unittest.TestCase):
    def test_word_doc_html_wraps_with_namespace(self):
        out = word_doc_html("<p>报告正文</p>")
        self.assertIn("urn:schemas-microsoft-com:office:word", out)
        self.assertIn("charset='utf-8'", out)
        self.assertIn("<p>报告正文</p>", out)

    def test_word_doc_html_supports_explicit_english_title(self):
        out = word_doc_html("<p>Body</p>", language="en")
        self.assertIn("<title>Cost Report</title>", out)

    def test_word_doc_html_prefers_explicit_document_title(self):
        out = word_doc_html("<p>Body</p>", document_title="Dynamic Cost Report")
        self.assertIn("<title>Dynamic Cost Report</title>", out)

    def test_export_word_doc_writes_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.doc")
            self.assertTrue(export_word_doc(_report_with_image(), path))
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn("成本报告", content)
            self.assertIn("钢筋", content)

    def test_export_word_doc_writes_english_title_when_requested(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.doc")
            self.assertTrue(export_word_doc("<p>Body</p>", path, language="en"))
            with open(path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn("<title>Cost Report</title>", content)


class RegisterImagesTest(unittest.TestCase):
    def test_registers_base64_images(self):
        html = _report_with_image()
        doc = QTextDocument()
        count = register_data_images(doc, html)
        self.assertEqual(count, 1)

    def test_no_images_zero(self):
        doc = QTextDocument()
        self.assertEqual(register_data_images(doc, "<p>No image</p>"), 0)


class ExportPdfTest(unittest.TestCase):
    def test_export_pdf_produces_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.pdf")
            self.assertTrue(export_pdf(_report_with_image(), path))
            self.assertTrue(os.path.exists(path))
            with open(path, "rb") as f:
                head = f.read(5)
            self.assertEqual(head[:4], b"%PDF")
            self.assertGreater(os.path.getsize(path), 500)

    def test_pdf_actually_embeds_image(self):
        with tempfile.TemporaryDirectory() as d:
            with_img = os.path.join(d, "with.pdf")
            no_img = os.path.join(d, "no.pdf")
            export_pdf(_report_with_image(), with_img)
            export_pdf(_REPORT.format(img=""), no_img)
            self.assertGreater(os.path.getsize(with_img), os.path.getsize(no_img) + 2000)


if __name__ == "__main__":
    unittest.main()

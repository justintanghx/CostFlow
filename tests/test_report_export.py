"""大改造III D-M3: 成本报告导出(PDF / Word.doc / base64图注册)。"""

import os
import tempfile
import unittest

from PyQt6.QtGui import QTextDocument
from PyQt6.QtWidgets import QApplication

from costflow.services.cost_report_charts import pie_png
from costflow.services.report_export import (
    export_pdf,
    export_word_doc,
    register_data_images,
    word_doc_html,
)

_app = QApplication.instance() or QApplication([])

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

    def test_export_word_doc_writes_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.doc")
            self.assertTrue(export_word_doc(_report_with_image(), path))
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn("成本报告", content)
            self.assertIn("钢筋", content)


class RegisterImagesTest(unittest.TestCase):
    def test_registers_base64_images(self):
        html = _report_with_image()
        doc = QTextDocument()
        n = register_data_images(doc, html)
        self.assertEqual(n, 1)  # 一张饼图被注册

    def test_no_images_zero(self):
        doc = QTextDocument()
        self.assertEqual(register_data_images(doc, "<p>无图</p>"), 0)


class ExportPdfTest(unittest.TestCase):
    def test_export_pdf_produces_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.pdf")
            self.assertTrue(export_pdf(_report_with_image(), path))
            self.assertTrue(os.path.exists(path))
            with open(path, "rb") as f:
                head = f.read(5)
            self.assertEqual(head[:4], b"%PDF")  # 真 PDF
            self.assertGreater(os.path.getsize(path), 500)

    def test_pdf_actually_embeds_image(self):
        # 带图 PDF 应显著大于无图 PDF —— 证明 register_data_images + 渲染顺序生效, 图真嵌入。
        with tempfile.TemporaryDirectory() as d:
            with_img = os.path.join(d, "with.pdf")
            no_img = os.path.join(d, "no.pdf")
            export_pdf(_report_with_image(), with_img)
            export_pdf(_REPORT.format(img=""), no_img)
            self.assertGreater(os.path.getsize(with_img), os.path.getsize(no_img) + 2000)


if __name__ == "__main__":
    unittest.main()

"""大改造III F-M0b: 文档智能(三类分流 + 统一 schema + 代码做算术校验)。纯函数/mock 模型。"""

import unittest

from costflow.services.doc_intelligence import (
    ExtractedDocument,
    LineItem,
    SourceKind,
    classify_source,
    extract_document,
    line_amount,
    needs_model,
    parse_model_json,
    validate_document,
)


class DispatchTest(unittest.TestCase):
    def test_classify_by_extension(self):
        self.assertEqual(classify_source("a.xlsx"), SourceKind.STRUCTURED)
        self.assertEqual(classify_source("b.CSV"), SourceKind.STRUCTURED)
        self.assertEqual(classify_source("c.pdf"), SourceKind.DIGITAL_DOC)
        self.assertEqual(classify_source("d.docx"), SourceKind.DIGITAL_DOC)
        self.assertEqual(classify_source("e.png"), SourceKind.IMAGE)
        self.assertEqual(classify_source("f.jpeg"), SourceKind.IMAGE)
        self.assertEqual(classify_source("g.xyz"), SourceKind.UNKNOWN)

    def test_needs_model(self):
        self.assertTrue(needs_model(SourceKind.IMAGE))
        self.assertFalse(needs_model(SourceKind.STRUCTURED))
        self.assertFalse(needs_model(SourceKind.DIGITAL_DOC))


class SchemaValidationTest(unittest.TestCase):
    def test_line_amount_prefers_amount_then_qty_price(self):
        self.assertEqual(line_amount(LineItem(amount=100)), 100.0)
        self.assertEqual(line_amount(LineItem(quantity=3, unit_price=10)), 30.0)
        self.assertIsNone(line_amount(LineItem(description="x")))

    def test_valid_document_full_confidence(self):
        doc = ExtractedDocument(
            line_items=[LineItem("a", 2, 50, 100), LineItem("b", 1, 30, 30)], total=130
        )
        res = validate_document(doc)
        self.assertTrue(res.ok)
        self.assertEqual(res.confidence, 1.0)
        self.assertEqual(res.computed_total, 130.0)

    def test_line_arithmetic_mismatch_flagged(self):
        # 2×50=100 但金额写 120 → 代码抓出, 不信模型。
        doc = ExtractedDocument(line_items=[LineItem("a", 2, 50, 120)], total=120)
        res = validate_document(doc)
        self.assertFalse(res.ok)
        self.assertTrue(any("数量×单价" in i for i in res.issues))
        self.assertLess(res.confidence, 1.0)

    def test_total_mismatch_flagged(self):
        doc = ExtractedDocument(line_items=[LineItem("a", 1, 100, 100)], total=999)
        res = validate_document(doc)
        self.assertFalse(res.ok)
        self.assertTrue(any("总额" in i for i in res.issues))

    def test_no_checkable_amounts_mid_confidence(self):
        doc = ExtractedDocument(line_items=[LineItem(description="只有文字")], total=None)
        res = validate_document(doc)
        self.assertFalse(res.ok)
        self.assertEqual(res.confidence, 0.5)

    def test_tolerates_rounding(self):
        doc = ExtractedDocument(line_items=[LineItem("a", 3, 33.33, 99.99)], total=99.99)
        self.assertTrue(validate_document(doc).ok)


class ParseModelJsonTest(unittest.TestCase):
    def test_parse_plain_json(self):
        raw = '{"vendor":"ABC","total":300,"line_items":[{"description":"x","amount":300}]}'
        doc = parse_model_json(raw, source_path="p.png")
        self.assertEqual(doc.vendor, "ABC")
        self.assertEqual(doc.total, 300.0)
        self.assertEqual(len(doc.line_items), 1)
        self.assertEqual(doc.source_path, "p.png")

    def test_parse_with_markdown_fence_and_prose(self):
        raw = '好的, 结果如下:\n```json\n{"vendor":"甲","total":"1,200.50"}\n```\n谢谢'
        doc = parse_model_json(raw)
        self.assertEqual(doc.vendor, "甲")
        self.assertEqual(doc.total, 1200.5)

    def test_parse_garbage_returns_empty_doc(self):
        doc = parse_model_json("模型今天不想输出 JSON")
        self.assertEqual(doc.vendor, "")
        self.assertEqual(doc.line_items, [])


class ExtractDocumentTest(unittest.TestCase):
    def test_structured_reads_csv_without_model(
        self,
    ):
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8", newline=""
        ) as f:
            f.write("Cost Code,Budget\n01-00-0000,1000\n")
            path = f.name
        res = extract_document(path)
        self.assertEqual(res.kind, SourceKind.STRUCTURED)
        self.assertEqual(res.rows[0], ["Cost Code", "Budget"])
        self.assertEqual(res.rows[1], ["01-00-0000", "1000"])
        self.assertIsNone(res.document)

    def test_image_without_model_needs_model(self):
        # F-M1: 既无 OCR 也无模型 → 仍 needs_model, 提示装 OCR 或启用本地 AI。
        res = extract_document("receipt.png")
        self.assertEqual(res.kind, SourceKind.IMAGE)
        self.assertTrue(res.needs_model)
        self.assertIn("OCR", res.error)

    def test_image_with_model_extracts_and_validates(self):
        def fake_model(prompt, image_path):
            assert image_path == "receipt.png"
            return '{"vendor":"Home Depot","total":150,"line_items":[{"description":"wood","quantity":3,"unit_price":50,"amount":150}]}'

        res = extract_document("receipt.png", model_caller=fake_model)
        self.assertEqual(res.kind, SourceKind.IMAGE)
        self.assertEqual(res.document.vendor, "Home Depot")
        self.assertTrue(res.validation.ok)
        self.assertEqual(res.validation.computed_total, 150.0)

    def test_unknown_kind_errors(self):
        res = extract_document("mystery.xyz")
        self.assertEqual(res.kind, SourceKind.UNKNOWN)
        self.assertTrue(res.error)


if __name__ == "__main__":
    unittest.main()

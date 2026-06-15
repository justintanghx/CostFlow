"""大改造III F-M1: OCR 接入 + 规则抽取 单测(不需真装 RapidOCR; 用注入的假 OCR)。

验证: ① 规则抽取 parse_text_document 从纯文本抽 vendor/date/currency/total/line_items;
② 图片分支经注入 OcrProvider 出文字 → 结构化 + 代码校验 + ocr_text 回传(无模型也能跑);
③ 有模型时模型拿到的是 OCR **文字**(image_path=None, 本机多模态看不了图);
④ 缺 OCR+缺模型 → needs_model 提示; ⑤ 结构化分支不受影响; ⑥ 优雅降级。
"""

from __future__ import annotations

from costflow.services.doc_intelligence import extract_document, parse_text_document
from costflow.services.doc_intelligence.ocr import (
    OcrLine,
    OcrProvider,
    OcrResult,
    get_default_ocr_provider,
    rapidocr_available,
    rasterize_pdf,
)


class FakeOcr(OcrProvider):
    name = "fake"

    def __init__(self, text):
        self._text = text

    def ocr_image(self, path):
        lines = [OcrLine(text=ln, score=0.95) for ln in self._text.splitlines() if ln.strip()]
        return OcrResult(text=self._text, lines=lines, engine=self.name)


RECEIPT_TEXT = """Home Depot
Invoice  2025-06-01
2x6 Lumber          $800.00
Stucco Mix          $700.00
Freight             $50.00
Subtotal           $1,550.00
Total Due          $1,550.00
"""


def test_parse_text_document_basics():
    doc = parse_text_document(RECEIPT_TEXT, source_path="r.png")
    assert doc.vendor == "Home Depot"
    assert doc.currency == "USD"
    assert doc.date == "2025-06-01"
    assert doc.total == 1550.00
    descs = " ".join(it.description for it in doc.line_items)
    assert "Lumber" in descs and "Stucco" in descs
    amts = sorted(it.amount for it in doc.line_items)
    assert 800.0 in amts and 700.0 in amts  # 抓到了行金额
    # subtotal/total 行不当作明细行(避免把合计算进各行)
    assert all(
        "ubtotal" not in it.description and "Total" not in it.description for it in doc.line_items
    )


def test_image_branch_uses_injected_ocr_no_model():
    res = extract_document("x.png", ocr_provider=FakeOcr(RECEIPT_TEXT))
    assert res.kind.value == "image"
    assert res.document is not None and res.document.total == 1550.00
    assert res.ocr_text.startswith("Home Depot")
    assert res.validation is not None  # 代码校验跑了
    assert not res.needs_model


def test_image_branch_needs_ocr_or_model_when_absent():
    res = extract_document("x.png")  # 无 ocr_provider 无 model_caller
    assert res.needs_model and "OCR" in res.error


def test_image_branch_feeds_ocr_text_to_model_not_image():
    calls = {}

    def fake_model(prompt, image_path=None):
        calls["prompt"] = prompt
        calls["image_path"] = image_path
        return '{"doc_type":"invoice","vendor":"ACME","total":1550.0,"line_items":[]}'

    res = extract_document("x.png", model_caller=fake_model, ocr_provider=FakeOcr(RECEIPT_TEXT))
    # 模型拿到的是 OCR 文字, 不是图片(本机多模态看不了 → image_path 必须 None)。
    assert calls["image_path"] is None
    assert "Home Depot" in calls["prompt"]
    assert res.document.vendor == "ACME"


def test_structured_branch_unaffected(tmp_path):
    csv = tmp_path / "a.csv"
    csv.write_text("code,amount\n06-12,800\n", encoding="utf-8")
    res = extract_document(str(csv))
    assert res.kind.value == "structured"
    assert res.rows and res.rows[0] == ["code", "amount"]


def test_rasterize_pdf_graceful_on_bad_path():
    assert rasterize_pdf("C:/nonexistent/nope-xyz.pdf") == []


def test_default_ocr_provider_matches_availability():
    prov = get_default_ocr_provider()
    assert (prov is not None) == rapidocr_available()

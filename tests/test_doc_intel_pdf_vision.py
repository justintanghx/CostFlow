"""读小票上云(owner 决策 2026-06-17): PDF 优先**逐页**交云视觉读 + 多页合并; 云视觉不可用 → 落回本地。

根因: 本地规则解析对真实小票太脆(把 "/ each $12.76" 单价行当商品、供应商取成 "Customer Receipt"、
合计抓不到)。owner 拍板: 读取交云端 AI。本测用假 vision_eye + 假栅格化, 不依赖真网络/真 PDF。
"""

import os

from costflow.services.doc_intelligence.extract import _merge_vision_pages, extract_document
from costflow.services.doc_intelligence.schema import ExtractedDocument, LineItem


def _img(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return str(p)


class _FakeEye:
    def __init__(self, by_name):
        self._by = by_name
        self.calls = []

    def is_available(self):
        return True

    def read_document(self, img):
        self.calls.append(img)
        return self._by(os.path.basename(img))


def test_pdf_routes_to_cloud_vision_and_merges(tmp_path, monkeypatch):
    pdf = tmp_path / "homedepot.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    imgs = [_img(tmp_path, "p0.png"), _img(tmp_path, "p1.png"), _img(tmp_path, "p2.png")]
    monkeypatch.setattr(
        "costflow.services.doc_intelligence.ocr.rasterize_pdf", lambda p, **k: list(imgs)
    )

    def by_name(name):
        if name == "p0.png":
            return ExtractedDocument(
                vendor="HOME DEPOT", line_items=[LineItem(description="Paint", amount=50.0)]
            )
        if name == "p1.png":
            return ExtractedDocument(line_items=[LineItem(description="Brush", amount=10.0)])
        return ExtractedDocument(total=60.0)  # 末页合计

    eye = _FakeEye(by_name)
    res = extract_document(str(pdf), vision_eye=eye)
    assert len(eye.calls) == 3  # 逐页都交了云视觉
    assert res.document.vendor == "HOME DEPOT"  # 首页供应商
    assert [li.description for li in res.document.line_items] == ["Paint", "Brush"]  # 跨页合并
    assert res.document.total == 60.0  # 末页合计
    assert res.document.read_source == "云端 AI 视觉"  # 读取方式打标=云端(铁证)
    assert not any(os.path.isfile(i) for i in imgs)  # 临时图已清掉


def test_pdf_falls_back_to_local_when_vision_unavailable(tmp_path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    class _OffEye:
        def is_available(self):
            return False

        def read_document(self, img):
            raise AssertionError("vision 不可用时不该被调用")

    res = extract_document(str(pdf), vision_eye=_OffEye())  # 没 ocr/model → 走本地降级, 不崩
    assert res.document is not None


def test_merge_single_or_empty():
    d = ExtractedDocument(vendor="V", line_items=[LineItem(description="a", amount=1.0)], total=5.0)
    assert _merge_vision_pages([d]) is d  # 单页原样返回
    assert _merge_vision_pages([]) is None
    assert _merge_vision_pages([None]) is None


def test_image_no_cloud_tags_local_reason(tmp_path):
    """没云视觉时图片走本地 OCR, 且 read_source 写明原因(owner 要"读取方式"铁证, 不再靠猜)。"""

    class _Ocr:
        def ocr_image(self, p):
            class _R:
                text = "Some Store\nTOTAL $5.00"

            return _R()

    res = extract_document(_img(tmp_path, "r.png"), ocr_provider=_Ocr(), vision_eye=None)
    assert res.document.read_source.startswith("本地 OCR")
    assert "云端未启用" in res.document.read_source

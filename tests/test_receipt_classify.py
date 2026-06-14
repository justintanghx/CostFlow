"""大改造III F(小票工种分类): detect_trade / classify_receipt + 弹窗主码选择(逐行 vs 整票工种)。"""

from __future__ import annotations

from costflow.services.doc_intelligence.receipt_classify import (
    TradeResult,
    classify_receipt,
    detect_trade,
)
from costflow.services.doc_intelligence.review import build_record_review
from costflow.services.doc_intelligence.schema import ExtractedDocument
from costflow.services.doc_intelligence.semantic_map import MappedLine, MappingResult


class FakeMapper:
    """map_text 据 query 工种词返回码; map_document 返回注入的 MappingResult。"""

    def __init__(self, result=None):
        self._r = result

    def map_text(self, text):
        t = str(text).lower()
        if "electrical" in t or "电气" in t:
            return ("26-00-0000", "电气工程", 0.8, "literal")
        if "plumbing" in t or "水暖" in t:
            return ("22-00-0000", "给排水", 0.8, "literal")
        if "stucco" in t or "抹灰" in t:
            return ("07-24-0000", "抹灰工程", 0.8, "literal")
        return ("", "", 0.0, "unmatched")

    def map_document(self, document):
        return self._r


def test_detect_trade_electrical():
    trade, hits, _ = detect_trade("SIEMENS breaker 20A GFCI outlet decora switch")
    assert trade == "electrical" and hits >= 3


def test_detect_trade_plumbing_even_concatenated():
    # OCR 把字粘一起也能认(pvc/coupling 子串)。
    trade, hits, _ = detect_trade("NDSCouplingWhitePVC8in.HubxHub")
    assert trade == "plumbing" and hits >= 2


def test_detect_trade_none_for_non_construction():
    trade, hits, _ = detect_trade("Pacifico beer Atm fee State tax CRV")
    assert trade == "" and hits == 0


def test_classify_receipt_maps_to_code():
    r = classify_receipt("breaker outlet GFCI siemens switch wire conduit", FakeMapper())
    assert r is not None and r.trade == "electrical" and r.code == "26-00-0000"


def test_classify_receipt_below_min_hits_returns_none():
    assert classify_receipt("one paint can only", FakeMapper(), min_hits=2) is None


def test_review_low_coverage_uses_trade():
    # 逐行覆盖低(一条侥幸命中)+ 有整票工种 → 用工种码, 不用侥幸的逐行码。
    doc = ExtractedDocument(raw_text="breaker outlet gfci")
    mapping = MappingResult(
        lines=[MappedLine("Charged", 219.0, "11-11-0036", "充电桩", 0.8, "literal")],
        by_code={"11-11-0036": 219.0},
        unmatched_amount=12000.0,
        total=12219.0,
        receipt_trade=TradeResult(
            trade="electrical", code="26-00-0000", desc="电气工程", hits=3, score=0.8
        ),
    )
    rv = build_record_review(5, {"cost_code": ""}, doc, FakeMapper(mapping))
    cc = next(it for it in rv.items if it.field == "sw_cost_code")
    assert cc.ai_value.startswith("26-00-0000")


def test_review_high_coverage_uses_per_line():
    # 覆盖 100%(干净明细票) → 用逐行主码, 即便整票工种判成别的。
    doc = ExtractedDocument(raw_text="stucco materials")
    mapping = MappingResult(
        lines=[MappedLine("Stucco", 18015.0, "07-24-0000", "抹灰工程", 0.8, "literal")],
        by_code={"07-24-0000": 18015.0},
        unmatched_amount=0.0,
        total=18015.0,
        receipt_trade=TradeResult(
            trade="electrical", code="26-00-0000", desc="电气", hits=2, score=0.8
        ),
    )
    rv = build_record_review(5, {"cost_code": ""}, doc, FakeMapper(mapping))
    cc = next(it for it in rv.items if it.field == "sw_cost_code")
    assert cc.ai_value.startswith("07-24-0000")


def test_review_low_coverage_no_trade_gives_no_proposal():
    # 覆盖低又判不出工种(杂乱小票) → 不瞎报, 无 Cost Code 建议(交人工)。
    doc = ExtractedDocument(raw_text="misc hardware screws")
    mapping = MappingResult(
        lines=[MappedLine("Charged", 219.0, "11-11-0036", "充电桩", 0.8, "literal")],
        by_code={"11-11-0036": 219.0},
        unmatched_amount=12000.0,
        total=12219.0,
        receipt_trade=None,
    )
    rv = build_record_review(5, {"cost_code": "X"}, doc, FakeMapper(mapping))
    assert not any(it.field == "sw_cost_code" for it in rv.items)

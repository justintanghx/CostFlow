"""大改造III F-M4(核心): 单行复核组装 build_record_review 单测(纯逻辑, 无 Qt)。

验证: 无附件只做数学体检 + 6 段齐全; 有文件映射给"识别 Cost Code(主)"提议(系统空→默认勾);
系统码与提议主码不符→标 mismatch 默认勾。
"""

from __future__ import annotations

from costflow.services.doc_intelligence.review import build_record_review
from costflow.services.doc_intelligence.schema import (
    VERDICT_MISMATCH,
    VERDICT_OK,
    ExtractedDocument,
)
from costflow.services.doc_intelligence.semantic_map import MappedLine, MappingResult


class FakeMapper:
    def __init__(self, result):
        self._r = result

    def map_document(self, document):
        return self._r


def test_review_without_document_math_only():
    rv = build_record_review(7, {"amount": 1000, "split_amounts": [600, 400]})
    assert rv.record_id == 7
    assert rv.status == VERDICT_OK
    assert any(it.field == "split_sum" for it in rv.items)
    for key in ("identity", "cost_code", "amount", "metric", "advice"):
        assert key in rv.sections


def test_review_with_mapping_proposes_cost_code():
    doc = ExtractedDocument(total=1500, vendor="Home Depot", raw_text="560 Madrone lumber")
    mapping = MappingResult(
        lines=[MappedLine("2x6 lumber", 800, "06-12-0000", "框架", 0.8, "embed")],
        by_code={"06-12-0000": 800.0, "09-20-0000": 700.0},
        unmatched_amount=0.0,
        total=1500,
    )
    system = {
        "amount": 1500,
        "payee": "Home Depot",
        "project_name": "560 Madrone",
        "project_addr": "560 Madrone",
        "cost_code": "",
        "split_amounts": [1500],
    }
    rv = build_record_review(9, system, doc, FakeMapper(mapping))
    cc = next(it for it in rv.items if it.field == "sw_cost_code")
    assert cc.ai_value.startswith("06-12-0000") and cc.writable and cc.checked
    assert "06-12-0000=$800.00" in rv.sections["cost_code"]


def test_review_cost_code_mismatch_flagged():
    doc = ExtractedDocument(total=800, raw_text="lumber")
    mapping = MappingResult(by_code={"06-12-0000": 800.0}, total=800)
    system = {"amount": 800, "cost_code": "09-99-0000 Other", "split_amounts": [800]}
    rv = build_record_review(1, system, doc, FakeMapper(mapping))
    cc = next(it for it in rv.items if it.field == "sw_cost_code")
    assert cc.verdict == VERDICT_MISMATCH and cc.checked
    assert rv.status == VERDICT_MISMATCH

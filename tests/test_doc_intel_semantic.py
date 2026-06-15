"""大改造III F-M3: 嵌入语义映射单测(hermetic, 用假嵌入器, 不需真装 fastembed/下模型)。

验证: ① 字面层先命中(method=literal); ② 字面对不上走嵌入语义最近(method=embed);
③ 低于阈值留 unmatched; ④ map_document 按 Code 汇总金额 + unmatched; ⑤ 无嵌入器优雅降级。
嵌入层用 FakeEmbedder(关键词→正交概念向量)精确控制, literal 层用 monkeypatch 隔离。
"""

from __future__ import annotations

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.doc_intelligence.schema import ExtractedDocument, LineItem
from costflow.services.doc_intelligence.semantic_map import Embedder, SemanticMapper

_LIT = "costflow.services.doc_intelligence.recognition_bridge.literal_cost_code"


class FakeEmbedder(Embedder):
    """关键词 → 正交 one-hot 概念向量; 无关键词落到末维(与任何码正交)。"""

    name = "fake-concept"

    def __init__(self, concept_map, dim=3):
        self.concept_map = concept_map
        self.dim = dim

    def embed(self, texts):
        out = []
        for t in texts:
            tl = str(t).lower()
            v = [0.0] * self.dim
            placed = False
            for sub, i in self.concept_map.items():
                if sub in tl:
                    v[i] = 1.0
                    placed = True
                    break
            if not placed:
                v[self.dim - 1] = 1.0
            out.append(v)
        return out


CONCEPTS = {
    "framing": 0,
    "wood": 0,
    "lumber": 0,
    "board": 0,
    "stucco": 1,
    "plaster": 1,
    "lath": 1,
}


def _index():
    return CostCodeIndex(
        [
            CostCodeEntry(
                code="06-12-0000", description="Framing", scope_en="Wood framing material", level=2
            ),
            CostCodeEntry(
                code="09-20-0000", description="Stucco", scope_en="Exterior plaster lath", level=2
            ),
        ]
    )


def test_literal_layer_used_first():
    mapper = SemanticMapper(_index(), embedder=FakeEmbedder(CONCEPTS), threshold=0.5)
    code, _, _, method = mapper.map_text("Stucco")
    assert code == "09-20-0000" and method == "literal"


def test_embed_layer_maps_semantically(monkeypatch):
    monkeypatch.setattr(_LIT, lambda text, index: ("", "", "unmatched"))
    mapper = SemanticMapper(_index(), embedder=FakeEmbedder(CONCEPTS), threshold=0.5)
    code, _, score, method = mapper.map_text("2x6 board")
    assert code == "06-12-0000" and method == "embed" and score >= 0.5
    code2, _, _, m2 = mapper.map_text("exterior plaster coat")
    assert code2 == "09-20-0000" and m2 == "embed"


def test_unmatched_below_threshold(monkeypatch):
    monkeypatch.setattr(_LIT, lambda text, index: ("", "", "unmatched"))
    mapper = SemanticMapper(_index(), embedder=FakeEmbedder(CONCEPTS), threshold=0.99)
    code, _, _, method = mapper.map_text("nondescript widget")
    assert code == "" and method == "unmatched"


def test_map_document_aggregates_by_code(monkeypatch):
    monkeypatch.setattr(_LIT, lambda text, index: ("", "", "unmatched"))
    mapper = SemanticMapper(_index(), embedder=FakeEmbedder(CONCEPTS), threshold=0.5)
    doc = ExtractedDocument(
        line_items=[
            LineItem(description="2x6 lumber", amount=800),
            LineItem(description="wood framing nails", amount=200),
            LineItem(description="stucco mix", amount=700),
            LineItem(description="mystery fee", amount=50),
        ],
        total=1750,
    )
    res = mapper.map_document(doc)
    assert res.by_code["06-12-0000"] == 1000.0
    assert res.by_code["09-20-0000"] == 700.0
    assert res.unmatched_amount == 50.0
    assert res.total == 1750.0


def test_graceful_without_embedder():
    mapper = SemanticMapper(_index(), embedder=None)
    code, _, _, method = mapper.map_text("zzzqqq nonsense widget")
    assert method == "unmatched" and code == ""

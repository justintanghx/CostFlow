"""AI 按「科目释义」配 Cost Code(owner 2026-06-18): 整本字典交 AI 逐行对号, 代码核验 + 求和。

纯逻辑(mock chat_fn, 不连网关)。核心断言:
  - 字典块 / messages 含码与释义、编号明细行、JSON 输出约束;
  - parse_match_reply **逐码核验"必在字典里"**(拒幻觉假码 / 接受真码 / 容 "code 描述" 形 / 空与越界忽略);
  - match_line_codes: chat 返回 JSON → 正确映射; chat 抛错 → {}(退本地); 空输入 → {};
  - annotate_document_codes 只给配中行打 cost_code + code_source;
  - split_by_leaf / split_by_trade 优先用已核验的 it.cost_code(跳过本地工种); 假码不采用;
  - review_result.raw_lines 逐行透视(描述/金额/码/来源)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.doc_intelligence.ai_cost_match import (
    annotate_document_codes,
    build_dict_block,
    build_match_messages,
    match_line_codes,
    parse_match_reply,
)
from costflow.services.doc_intelligence.schema import ExtractedDocument, LineItem


def _idx() -> CostCodeIndex:
    return CostCodeIndex(
        [
            CostCodeEntry(
                "03-30-0010", "Concrete Slab", scope_en="cast-in-place concrete slab on grade"
            ),
            CostCodeEntry(
                "26-05-0010", "Electrical Rough", scope_en="romex wiring breakers panel outlet"
            ),
            CostCodeEntry("09-90-0010", "Paint Materials", scope_en="interior paint primer"),
        ]
    )


class DictBlockTest(unittest.TestCase):
    def test_block_includes_code_desc_scope(self):
        block = build_dict_block(_idx())
        self.assertIn("03-30-0010", block)
        self.assertIn("Concrete Slab", block)
        self.assertIn("concrete", block.lower())

    def test_messages_have_numbered_lines_and_json_instruction(self):
        msgs = build_match_messages(_idx(), ["80lb concrete bag", "romex 12/2"])
        self.assertEqual(msgs[0]["role"], "system")
        user = msgs[-1]["content"]
        self.assertIn("0. 80lb concrete bag", user)
        self.assertIn("1. romex 12/2", user)
        self.assertIn("JSON", user)
        self.assertIn("03-30-0010", user)  # 字典也在提示词里


class ParseReplyTest(unittest.TestCase):
    def test_valid_codes_kept(self):
        out = parse_match_reply(
            '[{"i":0,"code":"03-30-0010"},{"i":1,"code":"26-05-0010"}]', _idx(), 2
        )
        self.assertEqual(out, {0: "03-30-0010", 1: "26-05-0010"})

    def test_hallucinated_code_rejected(self):
        # 模型编了个字典里没有的码 → 核验闸丢弃(防幻觉假码)。
        self.assertEqual(parse_match_reply('[{"i":0,"code":"99-99-9999"}]', _idx(), 1), {})

    def test_empty_code_uncertain_skipped(self):
        out = parse_match_reply('[{"i":0,"code":""},{"i":1,"code":"09-90-0010"}]', _idx(), 2)
        self.assertEqual(out, {1: "09-90-0010"})

    def test_code_with_desc_form_normalized(self):
        out = parse_match_reply('[{"i":0,"code":"03-30-0010 Concrete Slab"}]', _idx(), 1)
        self.assertEqual(out, {0: "03-30-0010"})

    def test_out_of_range_index_ignored(self):
        self.assertEqual(parse_match_reply('[{"i":5,"code":"03-30-0010"}]', _idx(), 2), {})

    def test_json_with_fence_and_prose(self):
        reply = '好的：\n```json\n[{"i":0,"code":"03-30-0010"}]\n```'
        self.assertEqual(parse_match_reply(reply, _idx(), 1), {0: "03-30-0010"})

    def test_bad_json_returns_empty(self):
        self.assertEqual(parse_match_reply("not json at all", _idx(), 1), {})


class MatchLineCodesTest(unittest.TestCase):
    def test_calls_chat_and_maps(self):
        captured = {}

        def chat_fn(messages):
            captured["messages"] = messages
            return '[{"i":0,"code":"03-30-0010"}]'

        out = match_line_codes(chat_fn, _idx(), ["concrete bag"])
        self.assertEqual(out, {0: "03-30-0010"})
        self.assertTrue(captured.get("messages"))

    def test_chat_error_returns_empty(self):
        def chat_fn(messages):
            raise RuntimeError("offline")

        self.assertEqual(match_line_codes(chat_fn, _idx(), ["x"]), {})

    def test_empty_or_unusable_inputs(self):
        self.assertEqual(match_line_codes(lambda m: "[]", _idx(), []), {})
        self.assertEqual(match_line_codes(None, _idx(), ["x"]), {})
        self.assertEqual(match_line_codes(lambda m: "[]", CostCodeIndex([]), ["x"]), {})


class AnnotateTest(unittest.TestCase):
    def test_annotate_sets_codes_on_matched_only(self):
        doc = ExtractedDocument(
            line_items=[LineItem("concrete bag", amount=12), LineItem("mystery item", amount=5)]
        )

        def chat_fn(messages):
            return '[{"i":0,"code":"03-30-0010"}]'  # 只配中第 0 行

        n, tot = annotate_document_codes(doc, _idx(), chat_fn)
        self.assertEqual((n, tot), (1, 2))
        self.assertEqual(doc.line_items[0].cost_code, "03-30-0010")
        self.assertEqual(doc.line_items[0].code_source, "ai_dict")
        self.assertEqual(doc.line_items[1].cost_code, "")  # 未配中 → 留空交本地


class SplitPrefersAICodeTest(unittest.TestCase):
    def _mapper(self, idx):
        from costflow.services.doc_intelligence.semantic_map import SemanticMapper

        return SemanticMapper(idx)  # embedder=None: 本地只 TF-IDF, 但 AI 码优先

    def test_leaf_split_uses_validated_ai_code(self):
        from costflow.services.doc_intelligence.receipt_classify import split_by_leaf

        doc = ExtractedDocument(
            doc_type="采购小票",
            line_items=[
                LineItem("concrete bag", amount=100, cost_code="03-30-0010", code_source="ai_dict")
            ],
            total=100,
        )
        ts = split_by_leaf(doc, self._mapper(_idx()))
        self.assertIn("03-30-0010", ts.by_code)
        self.assertEqual(ts.by_code["03-30-0010"], 100.0)
        self.assertEqual(ts.code_trade.get("03-30-0010"), "ai_dict")

    def test_trade_split_uses_validated_ai_code(self):
        from costflow.services.doc_intelligence.receipt_classify import split_by_trade

        doc = ExtractedDocument(
            line_items=[
                LineItem("romex 12/2", amount=80, cost_code="26-05-0010", code_source="ai_dict")
            ],
            total=80,
        )
        ts = split_by_trade(doc, self._mapper(_idx()))
        self.assertIn("26-05-0010", ts.by_code)
        self.assertEqual(ts.by_code["26-05-0010"], 80.0)

    def test_invalid_ai_code_not_used(self):
        # 假码(不在字典)即便混进 it.cost_code, split 也不采用(双保险)。
        from costflow.services.doc_intelligence.receipt_classify import split_by_leaf

        doc = ExtractedDocument(
            doc_type="采购小票",
            line_items=[LineItem("concrete bag", amount=100, cost_code="99-99-9999")],
            total=100,
        )
        ts = split_by_leaf(doc, self._mapper(_idx()))
        self.assertNotIn("99-99-9999", ts.by_code)


class RawLinesTest(unittest.TestCase):
    def test_review_result_raw_lines(self):
        from costflow.services.doc_intelligence.review_result import build_review_result
        from costflow.services.doc_intelligence.semantic_map import SemanticMapper

        idx = _idx()
        doc = ExtractedDocument(
            doc_type="采购小票",
            line_items=[
                LineItem("concrete bag", amount=100, cost_code="03-30-0010", code_source="ai_dict")
            ],
            total=100,
        )
        rr = build_review_result(1, files=[("r.pdf", doc)], index=idx, mapper=SemanticMapper(idx))
        fa = rr.files[0]
        self.assertTrue(fa.raw_lines)
        desc, amt, label, src = fa.raw_lines[0]
        self.assertEqual(desc, "concrete bag")
        self.assertIn("03-30-0010", label)
        self.assertEqual(src, "AI 对释义")


if __name__ == "__main__":
    unittest.main()

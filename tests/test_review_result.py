"""核对结果重做 数据层(review_result): 成本科目码+释义铁绑科目释义字典 / (6)建议注入 / (7)小票一致性。

owner 2026-06-16 锁定: ① AI 成本科目必须来自科目释义字典 ② AI 管理建议真接入(注入点)。
纯逻辑, 用假 index/mapper, 不依赖 Qt / 网络 / 真库。
"""

import unittest

from costflow.services.doc_intelligence.review_result import (
    FileAnalysis,
    _dict_label,
    advice_prompt,
    build_review_result,
)


class _Entry:
    def __init__(self, code, description, desc_zh=""):
        self.code = code
        self.description = description  # 英文 Description 列(owner 要显示这个)
        self.desc_zh = desc_zh  # 中文描述列(英文缺才退它)


class _Index:
    """假科目释义字典: 只实现 build_review_result 用到的 get()。"""

    ordered = []

    def __init__(self, mapping):
        self._d = {str(k): v for k, v in mapping.items()}

    def get(self, code):
        return self._d.get(str(code))


class _TradeSplit:
    def __init__(self, by_code, code_desc, lines):
        self.by_code = by_code
        self.code_desc = code_desc
        self.lines = lines

    def allocated_by_code(self):
        return dict(self.by_code)


class _Mapping:
    def __init__(self, ts):
        self.trade_split = ts


class _Mapper:
    def __init__(self, mapping):
        self._m = mapping

    def map_document(self, _doc):
        return self._m


class _Doc:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _hd_doc():
    return _Doc(
        doc_type="采购小票",
        vendor="THE HOME DEPOT",
        project="560 Madrone",
        total=945.18,
        receipt_count=2,
        receipts=[900.0, 45.18],
        line_items=[],
    )


def _hd_mapper():
    ts = _TradeSplit(
        by_code={"26-00-0000": 882.57, "22-00-0000": 62.61},
        code_desc={
            "26-00-0000": "错误的旧名字",
            "22-00-0000": "另一个旧名字",
        },  # 故意写错 → 证明显示用字典覆盖
        lines=[
            ("DECORA OUTLET 10PK", 882.57, "electrical", "26-00-0000"),
            ("PVC CONDUIT", 62.61, "plumbing", "22-00-0000"),
        ],
    )
    return _Mapper(_Mapping(ts))


def _hd_index():
    return _Index(
        {
            "26-00-0000": _Entry("26-00-0000", "Electrical", "电气工程"),
            "22-00-0000": _Entry("22-00-0000", "Plumbing", "给排水工程"),
        }
    )


class DictLabelTest(unittest.TestCase):
    def test_label_uses_english_description_from_dict(self):
        idx = _hd_index()
        # owner: 显示英文 Description(12-30-0030 Cabinet Subcontractors 这种), 不是中文; 也覆盖上游名字。
        self.assertEqual(_dict_label(idx, "26-00-0000", "上游给的名字"), "26-00-0000 Electrical")

    def test_english_preferred_over_chinese(self):
        idx = _Index({"12-30-0030": _Entry("12-30-0030", "Cabinet Subcontractors", "橱柜分包商")})
        self.assertEqual(_dict_label(idx, "12-30-0030"), "12-30-0030 Cabinet Subcontractors")

    def test_chinese_used_only_when_english_empty(self):
        idx = _Index({"99-00-0000": _Entry("99-00-0000", "", "仅中文")})
        self.assertEqual(_dict_label(idx, "99-00-0000"), "99-00-0000 仅中文")

    def test_code_missing_from_dict_is_flagged(self):
        idx = _hd_index()
        self.assertEqual(_dict_label(idx, "99-99-9999"), "99-99-9999（字典无此码）")

    def test_no_index_falls_back_then_bare_code(self):
        self.assertEqual(_dict_label(None, "26-00-0000", "电气"), "26-00-0000 电气")
        self.assertEqual(_dict_label(None, "26-00-0000"), "26-00-0000")

    def test_empty_code(self):
        self.assertEqual(_dict_label(_hd_index(), ""), "")


class CostSplitFromDictTest(unittest.TestCase):
    def test_5_splits_use_dict_label_overriding_stale_upstream(self):
        r = build_review_result(
            1, files=[("hd.png", _hd_doc())], mapper=_hd_mapper(), index=_hd_index()
        )
        fa = r.files[0]
        labels = [lbl for lbl, _amt in fa.cost_splits]
        self.assertIn("26-00-0000 Electrical", labels)  # 字典英文名
        self.assertIn("22-00-0000 Plumbing", labels)
        self.assertFalse(any("旧名字" in lbl for lbl in labels))  # 旧/错名字被字典覆盖

    def test_5_sorted_by_amount_desc(self):
        r = build_review_result(
            1, files=[("hd.png", _hd_doc())], mapper=_hd_mapper(), index=_hd_index()
        )
        amts = [amt for _lbl, amt in r.files[0].cost_splits]
        self.assertEqual(amts, sorted(amts, reverse=True))

    def test_3_table_ai_code_uses_dict_label(self):
        r = build_review_result(
            1, files=[("hd.png", _hd_doc())], mapper=_hd_mapper(), index=_hd_index()
        )
        codes = [t.ai_code for t in r.table if t.ai_code]
        self.assertTrue(all("（字典无此码）" not in c for c in codes))
        self.assertIn("26-00-0000 Electrical", codes)


class FlowCompareTest(unittest.TestCase):
    def test_adopt_when_ai_differs_or_flow_missing(self):
        flow = {
            "payee": "Home Depot",
            "project": "560 Madrone",
            "total": 945.18,
            "splits": [("26-00-0000", 900.0)],
        }  # 26 流程有但金额不同; 22 流程缺
        r = build_review_result(
            1, files=[("hd.png", _hd_doc())], mapper=_hd_mapper(), index=_hd_index(), flow=flow
        )
        by_code = {t.ai_code.split()[0]: t for t in r.table if t.ai_code}
        self.assertTrue(by_code["26-00-0000"].adopt)  # 882.57 ≠ 900 → 勾
        self.assertTrue(by_code["22-00-0000"].adopt)  # 流程没有 → 勾

    def test_no_adopt_when_equal(self):
        flow = {"total": 945.18, "splits": [("26-00-0000", 882.57), ("22-00-0000", 62.61)]}
        r = build_review_result(
            1, files=[("hd.png", _hd_doc())], mapper=_hd_mapper(), index=_hd_index(), flow=flow
        )
        for t in r.table:
            if t.ai_code:
                self.assertFalse(t.adopt)  # AI=流程 → 不勾


class ReceiptConsistencyTest(unittest.TestCase):
    def test_consistent_true(self):
        fa = FileAnalysis(total=945.18, receipt_amounts=[900.0, 45.18])
        self.assertEqual(fa.receipts_sum, 945.18)
        self.assertIs(fa.receipts_consistent, True)

    def test_mismatch_false(self):
        fa = FileAnalysis(total=945.18, receipt_amounts=[400.0, 45.18])  # 合计 445.18 ≠ 945.18
        self.assertIs(fa.receipts_consistent, False)

    def test_none_when_no_receipts_or_total(self):
        self.assertIsNone(FileAnalysis(total=945.18, receipt_amounts=[]).receipts_consistent)
        self.assertIsNone(FileAnalysis(total=None, receipt_amounts=[1.0]).receipts_consistent)


class AdviceProviderTest(unittest.TestCase):
    def test_advice_provider_called_and_stored(self):
        seen = {}

        def provider(fa):
            seen["fa"] = fa
            return "建议：核对 26-00-0000 是否已在合同台账登记。"

        r = build_review_result(
            1,
            files=[("hd.png", _hd_doc())],
            mapper=_hd_mapper(),
            index=_hd_index(),
            advice_provider=provider,
        )
        self.assertEqual(r.files[0].advice, "建议：核对 26-00-0000 是否已在合同台账登记。")
        self.assertIsInstance(seen.get("fa"), FileAnalysis)

    def test_advice_provider_exception_is_swallowed(self):
        def boom(_fa):
            raise RuntimeError("断网")

        r = build_review_result(
            1,
            files=[("hd.png", _hd_doc())],
            mapper=_hd_mapper(),
            index=_hd_index(),
            advice_provider=boom,
        )
        self.assertEqual(r.files[0].advice, "")  # 出错 → 留空, 不崩

    def test_no_provider_leaves_advice_blank(self):
        r = build_review_result(
            1, files=[("hd.png", _hd_doc())], mapper=_hd_mapper(), index=_hd_index()
        )
        self.assertEqual(r.files[0].advice, "")


class AdvicePromptTest(unittest.TestCase):
    def test_prompt_lists_facts_and_codes(self):
        fa = FileAnalysis(
            project="560 Madrone",
            payee="HD",
            doc_type="采购小票",
            total=945.18,
            cost_splits=[("26-00-0000 Electrical", 882.57)],
        )
        p = advice_prompt(fa)
        self.assertIn("560 Madrone", p)
        self.assertIn("26-00-0000 Electrical", p)
        self.assertIn("不要", p)  # 含"不要复述/编造"护栏

    def test_prompt_flags_receipt_mismatch(self):
        fa = FileAnalysis(total=945.18, receipt_count=2, receipt_amounts=[400.0, 45.18])
        self.assertIn("不一致", advice_prompt(fa))


class MultiFileTest(unittest.TestCase):
    def test_two_files_two_analyses(self):
        r = build_review_result(
            1,
            files=[("a.png", _hd_doc()), ("b.png", _hd_doc())],
            mapper=_hd_mapper(),
            index=_hd_index(),
        )
        self.assertEqual(len(r.files), 2)
        self.assertEqual({t.file_name for t in r.table}, {"a.png", "b.png"})


if __name__ == "__main__":
    unittest.main()

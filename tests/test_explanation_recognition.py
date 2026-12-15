"""owner: 识别Cost Code 第③步「释义兜底」——用科目释义中英文释义理解流程描述, 保守匹配。

阈值按真实字典(277条)的 IDF 标定; 此处用一个足够大的合成字典(分词独特、释义对齐), 验证
「命中正确科目 / 拒绝歧义垃圾 / 不破坏码优先与短描述匹配 / 墙砖不被框架抢」。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_split_cost_code


def _idx() -> CostCodeIndex:
    E = CostCodeEntry
    return CostCodeIndex(
        [
            E(
                code="01-51-0013",
                description="Temp Power",
                desc_zh="临时供电",
                scope_en="Costs for temporary electrical service and temporary lighting wiring power cords",
            ),
            E(
                code="06-11-0010",
                description="Framing Labor",
                desc_zh="框架人工",
                scope_en="Labor for wood framing of walls floors and roof studs joists",
            ),
            E(
                code="21-14-0000",
                description="Fire Alarm",
                desc_zh="火灾报警",
                scope_en="Fire alarm system smoke detectors control panels sounders",
            ),
            E(
                code="31-13-0013",
                description="Tree Removal",
                desc_zh="树木移除",
                scope_en="Removal of trees stumps grinding hauling debris",
            ),
            E(
                code="09-30-0010",
                description="Tile Setting",
                desc_zh="瓷砖铺贴",
                scope_en="Installation of ceramic wall tile floor tile thinset grout",
            ),
            E(
                code="09-90-0010",
                description="Painting Labor",
                desc_zh="油漆人工",
                scope_en="Interior exterior painting primer coats finish",
            ),
            E(
                code="32-32-0000",
                description="Retaining Wall",
                desc_zh="挡土墙",
                scope_en="Retaining walls reinforced concrete block segmental",
            ),
            E(
                code="07-40-0010",
                description="Roofing Labor",
                desc_zh="屋顶人工",
                scope_en="Roof shingles underlayment flashing vents ridge",
            ),
            E(
                code="23-00-0000",
                description="HVAC",
                desc_zh="暖通",
                scope_en="Heating ventilation air conditioning ductwork furnace condenser",
            ),
            E(
                code="09-29-0010",
                description="Sheetrock Labor",
                desc_zh="石膏板人工",
                scope_en="Hanging taping drywall sheetrock gypsum board",
            ),
            E(
                code="03-30-0000",
                description="Foundation",
                desc_zh="基础",
                scope_en="Concrete foundation footings rebar pour",
            ),
        ]
    )


class FuzzyPrefilterEquivalenceTest(unittest.TestCase):
    """Text-only fuzzy matching stays equivalent to an unfiltered brute-force scan.

    Explicit source codes now use exact identities, covered separately by
    test_flow_recognition_desc and test_source_code_parser. They must not enter
    this fuzzy oracle merely because an old code-normalization rule allowed it.
    """

    def _brute_text_match(self, cell, detail, index):
        from difflib import SequenceMatcher

        from costflow.services import budget_recognition as BR
        text = BR._normalise_text(f"{cell or ''} {detail or ''}")
        if text:
            best, bk = None, (0.0, 0)
            for entry in index.ordered:
                if not entry.code:
                    continue
                for c in (entry.description, entry.desc_zh):
                    cn = BR._normalise_text(c)
                    if not cn:
                        continue
                    s = SequenceMatcher(None, text, cn).ratio()
                    if cn in text or text in cn:
                        s = max(s, 0.9)
                    k = (s, len(cn))
                    if k > bk:
                        bk, best = k, entry
            if best is not None and bk[0] >= BR.FUZZY_THRESHOLD:
                return (best.code, best.desc_zh, "suggested")
        ent = BR._explanation_matcher(index).match(f"{cell or ''} {detail or ''}")
        if ent is not None:
            return (ent.code, ent.desc_zh, "suggested")
        return ("", "", "unmatched")

    def test_optimized_equals_brute_force(self):
        inputs = [
            ("Framing Labor on site", ""),
            ("", "interior painting two coats finish"),
            ("General Requirement Allowances", "Caillong Li labor"),
            ("", "temporary electrical service wiring"),
            ("", "Vanscope Construction 1500 Sunnyslope Ave"),
            ("", "wall tile floor tile payment"),
            ("", "rebar foundation pour"),
            ("", "stripping trees stumps grinding"),
            ("zzz-qqq", "nothing matches here at all"),
        ]
        for cell, det in inputs:
            opt = recognize_split_cost_code(cell, det, _idx())  # fresh index → no memo carryover
            brute = self._brute_text_match(cell, det, _idx())
            self.assertEqual(opt, brute, f"mismatch for {(cell, det)!r}: {opt} != {brute}")

    def test_memoization_repeats_return_same(self):
        idx = _idx()
        a = recognize_split_cost_code("", "interior painting two coats", idx)
        b = recognize_split_cost_code("", "interior painting two coats", idx)  # memo hit
        self.assertEqual(a, b)


class ExplanationRecognitionTest(unittest.TestCase):
    def test_temp_power_via_explanation(self):
        code, _, state = recognize_split_cost_code(
            "", "temporary electrical service and temporary lighting", _idx()
        )
        self.assertEqual(code, "01-51-0013")
        self.assertEqual(state, "suggested")

    def test_smoke_detectors_match_fire_alarm(self):
        code, _, _ = recognize_split_cost_code("", "install smoke detectors control panels", _idx())
        self.assertEqual(code, "21-14-0000")

    def test_tree_removal(self):
        code, _, _ = recognize_split_cost_code("", "stripping trees stumps grinding job", _idx())
        self.assertEqual(code, "31-13-0013")

    def test_wall_tile_not_framing(self):
        # owner 关注: 「墙砖」不应被框架(scope 含 walls)抢走 —— 短名权重高于释义。
        code, _, _ = recognize_split_cost_code("", "ceramic wall tile floor tile", _idx())
        self.assertEqual(code, "09-30-0010")
        self.assertNotEqual(code, "06-11-0010")

    def test_ambiguous_junk_rejected(self):
        # 公司名/地址/通用词 → 保守不匹配(准确优先, 宁缺毋滥)。
        _, _, state = recognize_split_cost_code(
            "", "Vanscope Construction 1500 Sunnyslope Ave Belmont", _idx()
        )
        self.assertEqual(state, "unmatched")

    def test_code_first_unchanged(self):
        code, _, state = recognize_split_cost_code("06-11-0010", "anything", _idx())
        self.assertEqual((code, state), ("06-11-0010", "confirmed"))

    def test_work_scope_does_not_invent_a_trade_or_a_cost_type(self):
        sibling = CostCodeEntry("09-90-0020", "Painting Materials", scope_en="Paint and primer")
        index = CostCodeIndex([*_idx().ordered, sibling])
        for work in (
            "temporary electrical service and interior painting",
            "temporary electrical service and storage",
            "interior painting two coats finish",
        ):
            with self.subTest(work=work):
                self.assertEqual(recognize_split_cost_code("", work, index), ("", "", "unmatched"))

    def test_short_description_match_unchanged(self):
        # ② 短描述子串命中仍走 suggested(回归)。
        code, _, state = recognize_split_cost_code("", "Sheetrock Labor", _idx())
        self.assertEqual((code, state), ("09-29-0010", "suggested"))


if __name__ == "__main__":
    unittest.main()

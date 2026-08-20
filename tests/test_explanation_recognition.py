"""owner: 识别Cost Code 第③步「释义兜底」——用科目释义中英文释义理解流程描述, 保守匹配。

阈值按真实字典(277条)的 IDF 标定; 此处用一个足够大的合成字典(分词独特、释义对齐), 验证
「命中正确科目 / 拒绝歧义垃圾 / 不破坏码优先与短描述匹配 / 墙砖不被框架抢」。
"""

import re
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
    """性能根治: quick_ratio 预过滤 + 候选预计算 + 记忆化 必须与原始 O(n²) 暴力模糊匹配
    **逐条等价**(零结果变化)。这里用参考实现(暴力)对照优化实现。"""

    def _brute(self, cell, detail, index):
        from difflib import SequenceMatcher

        from costflow.services import budget_recognition as BR
        from costflow.services.cost_code_utils import looks_like_cost_code, normalise_cost_code

        raw = str(cell or "").strip()
        if raw:
            n = normalise_cost_code(raw)
            compact_code_only = bool(re.fullmatch(r"\d{3}\s*-\s*\d{4}", raw))
            e = (
                index.get(n)
                if looks_like_cost_code(n) and (raw == n or compact_code_only)
                else None
            )
            if e is None:
                e = index.get(raw)
            if e is not None:
                return (e.code, e.desc_zh, "confirmed")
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
            ("006-1110 Framing Labor", ""),
            ("", "interior painting two coats finish"),
            ("01-21-0017 General Requirement Allowances", "Caillong Li labor"),
            ("", "temporary electrical service wiring"),
            ("", "Vanscope Construction 1500 Sunnyslope Ave"),
            ("", "wall tile floor tile payment"),
            ("03-30-0000", "rebar foundation pour"),
            ("", "stripping trees stumps grinding"),
            ("zzz-qqq", "nothing matches here at all"),
        ]
        for cell, det in inputs:
            opt = recognize_split_cost_code(cell, det, _idx())  # fresh index → no memo carryover
            brute = self._brute(cell, det, _idx())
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

    def test_short_description_match_unchanged(self):
        # ② 短描述子串命中仍走 suggested(回归)。
        code, _, state = recognize_split_cost_code("", "Sheetrock Labor", _idx())
        self.assertEqual((code, state), ("09-29-0010", "suggested"))


if __name__ == "__main__":
    unittest.main()

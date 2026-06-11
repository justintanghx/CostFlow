"""大改造III item18: 识别的模糊匹配遇 difflib 内部崩(共享 SM 边角)不应让识别/拍照崩。

真实日志: 拍照 → auto_split → recognize_split_cost_code → _recognize_split_impl 里复用的
SequenceMatcher 在 Py3.14 difflib 对个别输入 IndexError, 整个拍照崩。修法=守护退化跳过候选。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services import budget_recognition as br


class _BoomSM:
    """模拟 difflib 在 ratio()/quick_ratio() 内部崩的 SequenceMatcher。"""

    def set_seq1(self, _t):
        pass

    def real_quick_ratio(self):
        return 1.0

    def quick_ratio(self):
        return 1.0

    def ratio(self):
        raise IndexError("string index out of range")


class DifflibSafeTest(unittest.TestCase):
    def test_recognize_split_survives_candidate_difflib_crash(self):
        idx = CostCodeIndex([CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工")])
        # 预置一个「非子串、会在 ratio() 崩」的候选 → 必须被守护跳过, 不抛异常。
        entry = idx.ordered[0]
        idx._fuzzy_cands = [(entry, "zzz totally different candidate", _BoomSM())]
        # 不应抛异常(崩则拍照崩)。
        code, desc, state = br.recognize_split_cost_code(
            "XYZ", "some unrelated flow detail text", idx
        )
        self.assertIsInstance(code, str)
        self.assertIsInstance(state, str)

    def test_substring_candidate_crash_still_scores_09(self):
        # 子串命中即便 ratio() 崩, 也应给 0.9 → 仍能识别(退化但不丢匹配)。
        idx = CostCodeIndex([CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工")])
        entry = idx.ordered[0]
        # 候选文本是流程文本的子串(is_sub=True 分支), ratio() 崩 → 退化 0.9 ≥ 阈值 → 命中。
        idx._fuzzy_cands = [(entry, "framing labor", _BoomSM())]
        code, desc, state = br.recognize_split_cost_code(
            "", "framing labor on the second floor", idx
        )
        self.assertEqual(code, "06-11-0010")
        self.assertEqual(state, "suggested")


if __name__ == "__main__":
    unittest.main()

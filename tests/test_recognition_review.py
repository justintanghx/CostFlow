"""大改造III F-M1④: 识别复核(低置信判定 + 批量调 analyze_row 收建议)。provider mock。"""

import json
import unittest

from costflow.services.recognition_review import (
    collect_suggestions,
    filter_low_confidence,
    needs_review,
)


class _FakeProvider:
    """analyze(messages)->str: 据行 payload 里的 row_id 给一条 cost_code 建议(模拟模型 JSON)。"""

    def __init__(self, new_code="01-00-0000", record=None):
        self._new = new_code
        self._record = record

    def analyze(self, messages):
        if self._record is not None:
            self._record.append(messages)
        return json.dumps(
            {
                "analysis": "看起来是基础工程",
                "suggestions": [
                    {
                        "column": "sw_cost_code",
                        "new_value": self._new,
                        "reason": "据描述",
                        "confidence": 0.8,
                    }
                ],
            }
        )


class NeedsReviewTest(unittest.TestCase):
    def test_empty_code_needs_review(self):
        self.assertTrue(needs_review({"sw_cost_code": ""}))
        self.assertTrue(needs_review({"sw_cost_code": "   "}))
        self.assertTrue(needs_review({}))

    def test_has_code_no_review(self):
        self.assertFalse(needs_review({"sw_cost_code": "06-11-0010"}))

    def test_filter_low_confidence(self):
        payloads = [
            {"row_id": "1", "sw_cost_code": ""},
            {"row_id": "2", "sw_cost_code": "06-11-0010"},
            {"row_id": "3", "sw_cost_code": None},
        ]
        low = filter_low_confidence(payloads)
        self.assertEqual([p["row_id"] for p in low], ["1", "3"])


class CollectSuggestionsTest(unittest.TestCase):
    def test_collects_per_row(self):
        payloads = [
            {"row_id": "1", "record_key": "k1", "request_no": "RMP-1", "desc_details": "挖基础"},
            {"row_id": "2", "record_key": "k2", "request_no": "RMP-2", "desc_details": "框架"},
        ]
        out = collect_suggestions(payloads, _FakeProvider())
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].column, "sw_cost_code")
        self.assertEqual(out[0].new_value, "01-00-0000")
        self.assertEqual(out[0].row_id, "1")
        self.assertEqual(out[1].row_id, "2")

    def test_progress_callback(self):
        seen = []
        collect_suggestions(
            [{"row_id": "1"}, {"row_id": "2"}],
            _FakeProvider(),
            on_progress=lambda d, t: seen.append((d, t)),
        )
        self.assertEqual(seen, [(1, 2), (2, 2)])

    def test_one_row_failure_does_not_abort(self):
        class FlakyProvider:
            def __init__(self):
                self.n = 0

            def analyze(self, messages):
                self.n += 1
                if self.n == 1:
                    raise RuntimeError("model timeout")
                return json.dumps(
                    {
                        "suggestions": [
                            {"column": "sw_cost_code", "new_value": "X", "confidence": 0.5}
                        ]
                    }
                )

        out = collect_suggestions([{"row_id": "1"}, {"row_id": "2"}], FlakyProvider())
        # 第一行抛错跳过, 第二行成功 → 1 条。
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].row_id, "2")

    def test_empty_payloads(self):
        self.assertEqual(collect_suggestions([], _FakeProvider()), [])


if __name__ == "__main__":
    unittest.main()

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex, classify_level


class CostCodeTest(unittest.TestCase):
    def test_classify_level_from_code_shape(self):
        cases = {
            "01-00-0000": 1,
            "01-20-0000": 2,
            "01-20-0030": 3,
            "not-a-code": 3,
            " 1 - 0 - 0 ": 1,
        }

        for code, expected in cases.items():
            with self.subTest(code=code):
                self.assertEqual(classify_level(code), expected)

    def test_index_get_resolves_code_combined_and_prefixed_text(self):
        entry = CostCodeEntry(
            code="04-42-0010",
            description="Rough Carpentry",
            scope_en="English explanation",
            scope_zh="中文解释",
            level=3,
        )
        index = CostCodeIndex([entry])

        self.assertIs(index.get("04-42-0010"), entry)
        self.assertIs(index.get("04-42-0010 Rough Carpentry"), entry)
        self.assertIs(index.get("04-42-0010 extra text from dropdown"), entry)
        self.assertIsNone(index.get("99-99-9999"))

    def test_explain_and_palette_fall_back_for_unknown_code(self):
        entry = CostCodeEntry(
            code="01-00-0000", description="General", scope_en="Scope", scope_zh="范围", level=1
        )
        index = CostCodeIndex([entry])

        self.assertEqual(index.explain("01-00-0000"), ("Scope", "范围"))
        self.assertEqual(index.explain("missing"), ("", ""))
        self.assertEqual(index.level_palette("missing"), ("#000000", "#FFFFFF"))


if __name__ == "__main__":
    unittest.main()

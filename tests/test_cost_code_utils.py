import unittest

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.cost_code_utils import (
    dictionary_cost_code,
    flow_dictionary_cost_code,
    looks_like_cost_code,
    normalise_cost_code,
)

pytestmark = pytest.mark.unit


class CostCodeUtilsTest(unittest.TestCase):
    def test_expense_code_recovery_keeps_strict_dictionary_lookup_separate(self):
        index = CostCodeIndex([CostCodeEntry("08-50-0020", "Window Materials")])
        self.assertEqual(flow_dictionary_cost_code("008-5020 Window Materials", index), "08-50-0020")
        self.assertEqual(dictionary_cost_code("008-5020 Window Materials", index), "")
        for value in ("008-50202", "008-5020 | 008-5030", "008-5020X", "008-5030"):
            self.assertEqual(flow_dictionary_cost_code(value, index), "")

    def test_legacy_parent_code_needs_same_family_item_description_for_child(self):
        index = CostCodeIndex([CostCodeEntry("08-50-0000", "Window"),
                               CostCodeEntry("08-50-0010", "Window Installation Labor"),
                               CostCodeEntry("08-50-0020", "Window Materials"),
                               CostCodeEntry("08-10-0020", "Door Materials")])
        for detail in ("Software and Subscriptions Refund", "Door Materials",
                       "Window materials and labor"):
            self.assertEqual(flow_dictionary_cost_code("008-5000 Window", index, detail), "08-50-0000")
        self.assertEqual(flow_dictionary_cost_code("008-5000 Window", index,
                                                  "Window material delivery"), "08-50-0020")

    def test_normalise_cost_code_pads_segments(self):
        self.assertEqual(normalise_cost_code("4-2-10"), "04-02-0010")
        self.assertEqual(normalise_cost_code("04 - 02 - 0010 extra"), "04-02-0010")
        self.assertEqual(normalise_cost_code("006-1110"), "06-11-0010")
        self.assertEqual(normalise_cost_code("010-1400 Signage"), "10-14-0000")
        self.assertEqual(normalise_cost_code("not a code"), "not a code")

    def test_looks_like_cost_code_requires_canonical_shape(self):
        self.assertTrue(looks_like_cost_code("04-02-0010"))
        self.assertFalse(looks_like_cost_code("4-2-10"))
        self.assertFalse(looks_like_cost_code(""))


if __name__ == "__main__":
    unittest.main()

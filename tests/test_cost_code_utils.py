import unittest

import pytest

from costflow.services.cost_code_utils import looks_like_cost_code, normalise_cost_code

pytestmark = pytest.mark.unit


class CostCodeUtilsTest(unittest.TestCase):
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

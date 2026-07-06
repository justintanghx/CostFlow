import unittest

import pytest

from costflow.filter_terms import parse_filter_terms

pytestmark = pytest.mark.unit


class FilterTermParsingTest(unittest.TestCase):
    def test_commas_are_plain_text(self):
        self.assertEqual(
            parse_filter_terms("2 Lowery Dr, Atherton"),
            ["2 Lowery Dr, Atherton"],
        )

    def test_newline_separator(self):
        self.assertEqual(parse_filter_terms("A, Inc.\nB, LLC"), ["A, Inc.", "B, LLC"])

    def test_double_pipe_separator(self):
        self.assertEqual(parse_filter_terms("A, Inc.||B, LLC"), ["A, Inc.", "B, LLC"])

    def test_escaped_double_pipe(self):
        self.assertEqual(parse_filter_terms(r"A \|| B||C"), ["A || B", "C"])

    def test_json_array(self):
        self.assertEqual(
            parse_filter_terms('["美金金额, 含税", "Speed, Inc."]'),
            ["美金金额, 含税", "Speed, Inc."],
        )

    def test_empty_input(self):
        self.assertEqual(parse_filter_terms(""), [])
        self.assertEqual(parse_filter_terms("", keep_empty=True), [""])


if __name__ == "__main__":
    unittest.main()

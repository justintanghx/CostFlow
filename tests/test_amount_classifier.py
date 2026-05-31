import unittest

from costflow.amount_classifier import (
    BASIS_AVERAGE,
    BASIS_CALC,
    BASIS_FLOW,
    BASIS_RATIO,
    classify_and_split,
)


class AmountClassifierTest(unittest.TestCase):
    def test_chinese_days_with_daily_rate_calculates_amounts(self):
        out = classify_and_split(
            "南加高师傅2月工资",
            "南加高师傅2月工资\n214 11天\n306 9天\n1500 2天\n139 0.5天\n779 0.5天\n合计23天，每天300\n合计：6900\n国内发工资",
            "",
            ["214", "306", "1500", "139", "779"],
            6900.0,
        )

        self.assertEqual([x.basis for x in out], [BASIS_CALC] * 5)
        self.assertEqual([x.amount for x in out], [3300.0, 2700.0, 600.0, 150.0, 150.0])

    def test_flow_split_amount_takes_priority_before_regex_segments(self):
        out = classify_and_split(
            "Salary $350x13 days=$4,550",
            "2 days at 1500|11 days at 2970",
            "100|200",
            ["P1", "P2"],
            4550.0,
        )

        self.assertEqual(
            [(x.project, x.amount, x.basis) for x in out],
            [
                ("P1", 100.0, BASIS_FLOW),
                ("P2", 200.0, BASIS_FLOW),
            ],
        )

    def test_ratio_split_uses_weights_when_amounts_do_not_match_total(self):
        out = classify_and_split(
            "Salary $330x14 Days",
            "4 days at 2970|9 days at 10341|0.5 day at 2475|0.5 day at 1381",
            "",
            ["A", "B", "C", "D"],
            4620.0,
        )

        self.assertEqual([x.basis for x in out], [BASIS_RATIO] * 4)
        self.assertEqual([x.amount for x in out], [1320.0, 2970.0, 165.0, 165.0])

    def test_average_split_when_no_parseable_details(self):
        out = classify_and_split("", "general note only", "", ["A", "B"], 101.0)

        self.assertEqual([x.basis for x in out], [BASIS_AVERAGE, BASIS_AVERAGE])
        self.assertEqual([x.amount for x in out], [50.5, 50.5])

    def test_explicit_project_amounts_are_summed_and_flag_mismatch(self):
        out = classify_and_split(
            "",
            "1049 $1400 + 2970 $175\n1049 $100 + 2970 $25",
            "",
            ["1049 Woodland", "2970 Alpine"],
            2000.0,
        )

        self.assertEqual([x.amount for x in out], [1500.0, 200.0])
        self.assertEqual([x.note for x in out], ["sum_mismatch", "sum_mismatch"])


if __name__ == "__main__":
    unittest.main()

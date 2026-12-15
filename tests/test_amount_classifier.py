import unittest

import pytest

from costflow import amount_classifier as amount_classifier_module
from costflow.amount_classifier import (
    BASIS_AVERAGE,
    BASIS_CALC,
    BASIS_FLOW,
    BASIS_RATIO,
    classify_and_split,
)

pytestmark = pytest.mark.unit


class AmountClassifierTest(unittest.TestCase):
    def test_two_unbound_rates_do_not_switch_between_sites_when_keys_change(self):
        work = ("Transfer from 100 Main St to 21000 Park Ave\n"
                "$240 x 14.5 Hours = $3,480\n$120 x 13 Hours = $1,560\nTotal Amount: $5,040")
        sites = ["100 Main St", "21000 Park Ave"]
        for tokens in (sites, sites[::-1]):
            out = classify_and_split("", work, "", tokens, 5040)
            self.assertEqual([(x.amount, x.basis) for x in out], [(2520, BASIS_AVERAGE)] * 2)
        stated = classify_and_split("", work, "3480 | 1560", sites, 5040)
        self.assertEqual([x.amount for x in stated], [3480, 1560])

    def test_large_average_assigns_the_cent_residual_to_the_stable_last_leaf(self):
        out = classify_and_split("", "general note only", "", ["A", "B", "C"], 1_000_000)

        self.assertEqual([x.amount for x in out], [333333.33, 333333.33, 333333.34])
        self.assertEqual(sum(x.amount for x in out), 1_000_000)

    def test_dynamic_project_patterns_are_reused_without_changing_matches(self):
        aliases = ("1049", "1049 woodland")
        amount_classifier_module._project_amount_pattern.cache_clear()
        amount_classifier_module._project_alias_boundary_pattern.cache_clear()

        first_amount = amount_classifier_module._project_amount_pattern(aliases)
        second_amount = amount_classifier_module._project_amount_pattern(aliases)
        first_boundary = amount_classifier_module._project_alias_boundary_pattern("1049")
        second_boundary = amount_classifier_module._project_alias_boundary_pattern("1049")

        self.assertIs(first_amount, second_amount)
        self.assertIs(first_boundary, second_boundary)
        self.assertIsNotNone(first_amount.search("1049 Woodland $125"))
        self.assertIsNotNone(first_boundary.search("1049 Woodland"))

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

    def test_average_split_assigns_the_cent_residual_to_the_stable_last_leaf(self):
        out = classify_and_split("", "general note only", "", ["A", "B", "C"], 100.0)

        self.assertEqual([x.amount for x in out], [33.33, 33.33, 33.34])
        self.assertEqual(sum(x.amount for x in out), 100.0)

    def test_calculated_split_assigns_cent_residual_without_changing_basis(self):
        out = classify_and_split(
            "",
            "A 1 day\nB 2 days\nC 4 days",
            "",
            ["A", "B", "C"],
            100.0,
        )

        self.assertEqual(round(sum(x.amount for x in out), 2), 100.0)
        self.assertEqual([x.basis for x in out], [BASIS_CALC] * 3)

    def test_mixed_days_and_hours_converts_at_8h_per_day(self):
        # 真实行 0038：流程详情含"天+小时混合"(3 days 1h)。8 小时=1 工天 →
        # 3 days 1h = 3.125 天。费率 *220，工天对了即走计算拆分得精确值。
        out = classify_and_split(
            "Romeo Gomez labor   16-31 Oct  14 days 1h *220",
            "6 days at 1585|3 days 1h at 374 s|4 days at 15851 Izorah way|1 day at 906",
            "",
            ["1585", "374 s", "15851 Izorah way", "906"],
            3107.5,
        )
        self.assertEqual([x.basis for x in out], [BASIS_CALC] * 4)
        self.assertEqual([x.amount for x in out], [1320.0, 687.5, 880.0, 220.0])

    def test_breakdown_in_reason_with_workday_unit(self):
        # 每项目拆分在 Reason 列(换行)、且用"个工作日"单位；Details 为空 → 回退解析
        # Reason，费率"每天340"。
        out = classify_and_split(
            "小黄师傅\n1535 1个工作日\n469 2个工作日\n306 3个工作日\n每天340",
            "",
            "",
            ["1535", "469", "306"],
            2040.0,
        )
        self.assertEqual([x.amount for x in out], [340.0, 680.0, 1020.0])

    def test_slash_separated_segments_with_half_day(self):
        # 单行 "/" 分隔的"项目 工天"组，含 half Day=0.5；无费率 → 按工天比例分总额。
        out = classify_and_split(
            "Salary  809 1Day/1429  half Day/1500 1Day/10341  8 Days",
            "",
            "",
            ["809", "1429", "1500", "10341"],
            2100.0,
        )
        self.assertEqual([x.basis for x in out], [BASIS_RATIO] * 4)
        # 权重 [1, 0.5, 1, 8] / 10.5 * 2100
        self.assertEqual([x.amount for x in out], [200.0, 100.0, 200.0, 1600.0])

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


class AmountClassifierV2RealCasesTest(unittest.TestCase):
    """Phase B v2 — the 5 bug classes the owner found by comparing 识别拆分金额
    vs 流程详情. Every expected number below was verified against the real DB
    (request_no rows) and sums exactly to the flow Amount."""

    def test_perhour_slash_line_in_reason_202305150015(self):
        # ① 每项目工时在 Reason 的 "/" 分隔行(且整段在换行后)。$85.5 是"总工时"
        # 不是费率；按工时比例分总额即得精确值 (rate=37.5/hr 自然导出)。
        out = classify_and_split(
            "Salary  Total:$85.5 hours \n372 17hrs/1467 28hrs/410 7.5hrs/2970 25 hrs/11234 8hrs",
            "May.1-13",
            "",
            ["372", "1467", "410", "2970", "11234"],
            3206.25,
        )
        self.assertEqual([x.amount for x in out], [637.5, 1050.0, 281.25, 937.5, 300.0])
        self.assertTrue(all(x.note == "" for x in out))

    def test_perhour_rate_in_reason_202307170033(self):
        # ① $37.5/hour，明细按 "X hours at door#"。
        out = classify_and_split(
            "Salary $300 $37.5/hourx 85 hours Jul.1-15",
            "43 hours at 2970|40 hours at 1500|2 hours at 1467",
            "",
            ["2970", "1500", "1467"],
            3187.5,
        )
        self.assertEqual([x.amount for x in out], [1612.5, 1500.0, 75.0])
        self.assertTrue(all(x.note == "" for x in out))

    def test_gas_no_breakdown_equal_split_and_flag_202503080024(self):
        # ① 加油报销，源数据无每项目工天 → 平均分配全部 + 标红 (D 类)。
        out = classify_and_split(
            "Gas Reimbursement for Hugo\nProject: 1355, 10050, 1271, 2469 Richard, "
            "38324& 38328, 906 & 647\nTo Pay: Hugo \nAmount to Pay: $704.28",
            "",
            "",
            ["2469 Richard", "1355", "10050", "1271", "38324", "38328", "906", "647"],
            704.28,
        )
        self.assertEqual(len(out), 8)
        self.assertEqual([x.basis for x in out], [BASIS_AVERAGE] * 8)
        self.assertLessEqual(
            round(max(x.amount for x in out) - min(x.amount for x in out), 2), 0.01
        )
        self.assertEqual(round(sum(x.amount for x in out), 2), 704.28)
        self.assertAlmostEqual(sum(x.amount for x in out), 704.28, delta=0.2)

    def test_detail_total_ne_flow_amount_flags_mismatch_202306080002(self):
        # ② 明细工天合计(20天)×费率 ≠ 流程 Amount(4000)。仍按工天比例分 4000，
        # 但标红复核。
        out = classify_and_split(
            "Salalry $160x25 Days",
            "3 Days at 266|0.5 Day at 14471|0.5 Day at 549|1.5 Days at 1361|"
            "7 Days at 469|0.5 Day at 123|6.5 Days at 4664|0.5 Day at 2316",
            "",
            ["266", "14471", "549", "1361", "469", "123", "4664", "2316"],
            4000.0,
        )
        self.assertEqual(
            [x.amount for x in out],
            [600.0, 100.0, 100.0, 300.0, 1400.0, 100.0, 1300.0, 100.0],
        )
        self.assertEqual([x.note for x in out], ["sum_mismatch"] * 8)

    def test_ampersand_in_segment_splits_weight_202307120033(self):
        # ③ "1 day at 870&872" = 2 个项目共享 1 天 → 各 0.5 天。
        out = classify_and_split(
            "Salary $350x9  Days for July(Jul.1-11)",
            "1 day at 2855|2.5 days at 1500|3.5 days at 2970|1 day at 870&872|"
            "0.5 day at 1155|0.5 day at 896",
            "",
            ["2855", "1500", "2970", "870", "872", "1155", "896"],
            3150.0,
        )
        self.assertEqual(
            [x.amount for x in out], [350.0, 875.0, 1225.0, 175.0, 175.0, 175.0, 175.0]
        )
        self.assertTrue(all(x.note == "" for x in out))

    def test_ampersand_in_segment_202307120034(self):
        out = classify_and_split(
            "Salary $240x9  Days for July(Jul.1-11)",
            "1 day at 2855|2.5 days at 1500|3.5 days at 2970|1 day at 870&872|"
            "0.5 day at 1155|0.5 day at 896",
            "",
            ["2855", "1500", "2970", "870", "872", "1155", "896"],
            2160.0,
        )
        self.assertEqual([x.amount for x in out], [240.0, 600.0, 840.0, 120.0, 120.0, 120.0, 120.0])

    def test_slash_pair_and_no_at_segment_202310310021(self):
        # ③ "4 days at 1270/1250" = 2 项目共享 4 天 → 各 2 天；"2 days 1295" 无 "at"。
        out = classify_and_split(
            "Chirs Cong Salary $ 250 x 12 Days Oct. 16-31",
            "4 days at 1270/1250|1 day at 1445|1 day at 1035|3 days at 61|1 day at 355|2 days 1295",
            "",
            ["1270", "1250", "1445", "1035", "61", "355", "1295"],
            3000.0,
        )
        self.assertEqual([x.amount for x in out], [500.0, 500.0, 250.0, 250.0, 750.0, 250.0, 500.0])

    def test_percentage_split_202401030020(self):
        # ④ "667（50%）10341（30%）966（10%）97（10%）" → 总额 × 百分比。
        out = classify_and_split(
            "He Bin 汽油费 Nov. 2023 Dec. 2023",
            "667（50%）10341（30%）966（10%）97（10%）",
            "",
            ["667", "10341", "966", "97"],
            1040.0,
        )
        self.assertEqual([x.amount for x in out], [520.0, 312.0, 104.0, 104.0])

    def test_percentage_in_project_column_with_name_before_pct_202402020012(self):
        # ④ 百分比在【归属】列(流程描述PROJECT)，且 "%" 跟在项目名后面而非门牌号后:
        # "97：25%，8 fern Way：45%，355：30%"。原因/明细列没有百分比，引擎必须读第三列。
        out = classify_and_split(
            "何师傅一月份汽油票",  # 原因
            "Gas",  # 明细
            "",
            ["8 fern Way", "97", "355"],
            710.0,
            "97：25%，8 fern Way：45%，355：30%",  # 归属 / desc_project
        )
        # sw 顺序 [8 fern Way(45%), 97(25%), 355(30%)] × 710
        self.assertEqual([x.amount for x in out], [319.5, 177.5, 213.0])
        self.assertEqual([x.basis for x in out], [BASIS_CALC] * 3)

    def test_duplicate_project_and_order_by_doornum_202505160024(self):
        # ⑤ 项目顺序(sw去重) ≠ 明细顺序；"924 Magnolia Dr" 出现两次 → 工时相加。
        # 明细 104 工时 × $27.5 = 2860 ≠ 流程 2420 → 标红，按工时比例分 2420。
        out = classify_and_split(
            "Dat Nguyen labor 1 - 15 April 11 days *$27.50",
            "1538 San Fernando - 8 Hours|2398 Arden - 8 Hours|27000 Almaden Ct  - 16 Hours|"
            "905 Warehouse - 8 Hours|924 Magnolia Dr - 16 Hours|3974 Churchill Dr - 8 Hours|"
            "924 Magnolia Dr - 16 Hours|1860 Poplar Dr - 16 Hours|882 S Almaden Ave - 4 Hours|"
            "25 S. 23rd St - 4 Hours",
            "",
            [
                "25 S 23rd St",
                "1538 San Fernando",
                "2398 Arden",
                "27000 Almaden Ct",
                "905 Warehouse",
                "924 Magnolia Dr",
                "3974 Churchill Dr",
                "1860 Poplar Dr",
                "882 S Almaden Ave",
            ],
            2420.0,
        )
        self.assertEqual([x.note for x in out], ["sum_mismatch"] * 9)
        self.assertAlmostEqual(sum(x.amount for x in out), 2420.0, delta=0.05)
        # 924 Magnolia Dr (index 5) 拿到双倍工时份额；25 (index 0) 4 工时。
        self.assertAlmostEqual(out[5].amount, 32 / 104 * 2420, places=2)
        self.assertAlmostEqual(out[0].amount, 4 / 104 * 2420, places=2)


if __name__ == "__main__":
    unittest.main()

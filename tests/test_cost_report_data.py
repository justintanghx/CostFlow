"""大改造III D-M2b: 成本报告聚合数据层(L1/费用类别/关键明细/历次时间序列)。"""

import unittest

from costflow.services.cost_report_data import (
    aggregate_budget_by_fee_category,
    aggregate_by_fee_category,
    aggregate_by_l1,
    aggregate_incurred_by_fee_category,
    budget_exec_ratio,
    code_hierarchy_rows,
    deviation_reason,
    l1_detail_rows,
    l1_of,
    l2_of,
    large_deviation_rows,
    snapshot_history_series,
    summary_analysis,
    total_dynamic,
)
from costflow.services.cost_snapshot import build_cost_snapshot


def _snap():
    amounts = {
        "06-00-0000": {
            "budget": 0.0,
            "budget_display": 180.0,
            "incurred": 0.0,
            "dynamic": 0.0,
            "dynamic_display": 180.0,
            "unincurred_display": 100.0,
            "overrun_display": None,
            "surplus_display": None,
            "has_budget": False,
            "has_budget_display": True,
            "desc": "Framing",
        },
        "06-11-0000": {
            "budget": 0.0,
            "budget_display": 100.0,
            "incurred": 0.0,
            "dynamic": 0.0,
            "dynamic_display": 100.0,
            "unincurred_display": 40.0,
            "overrun_display": None,
            "surplus_display": None,
            "has_budget": False,
            "has_budget_display": True,
            "desc": "Framing Labor",
        },
        "06-11-0010": {
            "budget": 100.0,
            "incurred": 60.0,
            "dynamic": 100.0,
            "has_budget": True,
            "desc": "Framing Labor",
        },
        "06-12-0000": {
            "budget": 0.0,
            "budget_display": 80.0,
            "incurred": 0.0,
            "dynamic": 0.0,
            "dynamic_display": 80.0,
            "unincurred_display": 60.0,
            "overrun_display": None,
            "surplus_display": None,
            "has_budget": False,
            "has_budget_display": True,
            "desc": "Framing Material",
        },
        "06-12-0020": {
            "budget": 80.0,
            "incurred": 20.0,
            "dynamic": 80.0,
            "has_budget": True,
            "desc": "Framing Material",
        },
        "33-00-0000": {
            "budget": 0.0,
            "budget_display": 50.0,
            "incurred": 0.0,
            "dynamic": 0.0,
            "dynamic_display": 90.0,
            "unincurred_display": None,
            "overrun_display": 40.0,
            "surplus_display": None,
            "has_budget": False,
            "has_budget_display": True,
            "desc": "Electrical",
        },
        "33-70-0000": {
            "budget": 50.0,
            "incurred": 90.0,
            "dynamic": 90.0,
            "has_budget": True,
            "desc": "Electrical",
        },
    }
    return build_cost_snapshot("P1", "560 Madrone", amounts)


class L1AggTest(unittest.TestCase):
    def test_l1_of(self):
        self.assertEqual(l1_of("06-11-0010"), "06-00-0000")
        self.assertEqual(l1_of("33-70-0000"), "33-00-0000")
        self.assertEqual(l1_of(""), "")

    def test_aggregate_by_l1(self):
        agg = aggregate_by_l1(_snap(), {"06-00-0000": "框架"})
        # 06-11 + 06-12 合并到 06-00-0000
        self.assertEqual(agg["06-00-0000"]["budget"], 180.0)  # 100+80
        self.assertEqual(agg["06-00-0000"]["dynamic"], 180.0)  # 130+50
        self.assertEqual(agg["06-00-0000"]["desc"], "框架")  # L1 中文名
        self.assertEqual(agg["33-00-0000"]["dynamic"], 90.0)


class FeeCategoryAggTest(unittest.TestCase):
    def test_dynamic_by_fee_category_is_explicitly_unavailable(self):
        self.assertEqual(
            aggregate_by_fee_category(_snap()),
            {
                "人工费": None,
                "材料费": None,
                "分包商费用": None,
                "其他费用": None,
            },
        )

    def test_incurred_uses_frozen_fee_category(self):
        # 拍照时冻结的 fee_category 优先(分包商需合同信息, 冻结才准, 复核修)。
        snap = {
            "codes": [
                {
                    "code": "06-11-0010",
                    "desc": "L",
                    "incurred": 130.0,
                    "budget": 0.0,
                    "dynamic": 130.0,
                    "fee_category": "分包商费用",
                },
                {
                    "code": "x-y-z",
                    "desc": "y",
                    "incurred": 50.0,
                    "budget": 0.0,
                    "dynamic": 50.0,
                    "fee_category": "人工费",
                },
            ]
        }
        agg = aggregate_incurred_by_fee_category(snap)
        self.assertEqual(agg["分包商费用"], 130.0)
        self.assertEqual(agg["人工费"], 50.0)

    def test_incurred_fallback_does_not_invent_subcontractor_without_contract_info(self):
        # 旧快照无 fee_category → 按码/描述分类; 不据 incurred 判分包商(incurred 含无合同付款)。
        agg = aggregate_incurred_by_fee_category(_snap())  # _snap codes 无 fee_category
        self.assertEqual(agg["人工费"], 60.0)
        self.assertEqual(agg["材料费"], 20.0)
        self.assertEqual(agg["其他费用"], 90.0)
        self.assertEqual(agg["分包商费用"], 0.0)  # 无合同信息 → 不误判分包商


class SubjectViewCaliberTest(unittest.TestCase):
    """报告、快照与科目视角共享冻结金额且不叠加层级范围。"""

    def _snap_mixed(self):
        # 两个二级码同属人工费; 06-11-0000 在预算内(待发生 800, 动态=预算 1000); 06-12-0000 超支(动态 500)。
        amounts = {
            "06-00-0000": {
                "budget": 0.0,
                "budget_display": 1100.0,
                "incurred": 0.0,
                "dynamic": 0.0,
                "dynamic_display": 1500.0,
                "unincurred_display": 800.0,
                "overrun_display": 400.0,
                "surplus_display": None,
                "has_budget": False,
                "has_budget_display": True,
                "desc": "labor",
                "fee_category": "人工费",
            },
            "06-11-0000": {
                "budget": 1000.0,
                "incurred": 200.0,
                "dynamic": 1000.0,
                "unincurred_display": 800.0,
                "overrun_display": None,
                "surplus_display": None,
                "has_budget": True,
                "desc": "a",
                "fee_category": "人工费",
            },
            "06-12-0000": {
                "budget": 100.0,
                "incurred": 500.0,
                "dynamic": 500.0,
                "unincurred_display": None,
                "overrun_display": None,
                "surplus_display": None,
                "has_budget": True,
                "desc": "b",
                "fee_category": "人工费",
            },
        }
        return build_cost_snapshot("P", "x", amounts)

    def test_snapshot_totals_use_l1_owner_once(self):
        # 同一 L1 范围预算 1100、已发生 700，只剩 400；不能把某个 L2
        # 的 800 待发生与另一个 L2 的 500 超支重复叠加。
        snap = self._snap_mixed()
        self.assertEqual(snap["totals"]["incurred"], 700.0)
        self.assertEqual(snap["totals"]["unincurred"], 400.0)
        self.assertEqual(snap["totals"]["overrun"], 0.0)
        self.assertEqual(snap["totals"]["dynamic"], 1100.0)

    def test_total_dynamic_helper_takes_snapshot_total(self):
        # total_dynamic 直接取快照冻结的 L1 范围结果，不再汇总 L2 动态。
        snap = self._snap_mixed()
        self.assertEqual(total_dynamic(snap["totals"]), 1100.0)

    def test_l1_dynamic_uses_rolled_incurred_and_pending(self):
        # 一级 06-00-0000: 已发生 700，待发生 400，动态 = 1100。
        agg = aggregate_by_l1(self._snap_mixed())
        self.assertEqual(agg["06-00-0000"]["incurred"], 700.0)
        self.assertEqual(agg["06-00-0000"]["dynamic"], 1100.0)

    def test_fee_category_incurred_is_category_caliber(self):
        # 单一费用类别只汇总不重叠的 own 已发生；不由预算重算动态。
        agg = aggregate_incurred_by_fee_category(self._snap_mixed())
        self.assertEqual(agg["人工费"], 700.0)


class LargeDeviationTest(unittest.TestCase):
    def test_top_deviation_sorted_abs(self):
        # 偏差与超支都只按 L1 权威行展示。
        rows = large_deviation_rows(_snap(), top_n=2)
        self.assertEqual(rows[0]["code"], "33-00-0000")
        self.assertEqual(rows[0]["deviation"], 40.0)
        self.assertEqual(len(rows), 1)

    def test_zero_deviation_excluded(self):
        amounts = {"A": {"budget": 100.0, "dynamic": 100.0, "has_budget": True, "desc": "a"}}
        rows = large_deviation_rows(build_cost_snapshot("P", "x", amounts))
        self.assertEqual(rows, [])


class HistorySeriesTest(unittest.TestCase):
    def test_sorted_with_budget_line(self):
        metas = [
            {"captured_at": "1700000200", "total_dynamic": 220.0, "total_budget": 200.0},
            {"captured_at": "1700000100", "total_dynamic": 180.0, "total_budget": 200.0},
        ]
        s = snapshot_history_series(metas)
        # 按时间升序 → 180 在前, 220 在后
        self.assertEqual(s["dynamics"], [180.0, 220.0])
        self.assertEqual(s["budget_line"], 200.0)  # 最新预算总额
        self.assertEqual(len(s["labels"]), 2)

    def test_empty(self):
        s = snapshot_history_series([])
        self.assertEqual(s["dynamics"], [])
        self.assertEqual(s["budget_line"], 0.0)


class FB6DataLayerTest(unittest.TestCase):
    """反馈6: 预算侧费用类别 + L1/L2/L3 明细 + 单方 + 执行比例 + 规则化原因。"""

    def test_l2_of(self):
        self.assertEqual(l2_of("06-11-0010"), "06-11-0000")
        self.assertEqual(l2_of("33-70-0000"), "33-70-0000")
        self.assertEqual(l2_of("06"), "06-00-0000")
        self.assertEqual(l2_of(""), "")

    def test_budget_by_fee_category(self):
        snap = {
            "codes": [
                {"code": "a", "budget": 100.0, "fee_category": "人工费"},
                {"code": "b", "budget": 60.0, "fee_category": "材料费"},
            ]
        }
        agg = aggregate_budget_by_fee_category(snap)
        self.assertEqual(agg["人工费"], 100.0)
        self.assertEqual(agg["材料费"], 60.0)

    def test_budget_exec_ratio(self):
        # 科目视角口径: 动态 = 已发生 + max(0,预算−已发生)。未超支(已发生<预算)→动态=预算→100%;
        # 超支→已发生/预算。比例按 total_dynamic/预算 算(不取各码动态之和)。
        self.assertEqual(
            budget_exec_ratio({"budget": 200.0, "incurred": 180.0}), 1.0
        )  # 180<200→动态200
        self.assertEqual(
            budget_exec_ratio({"budget": 200.0, "incurred": 260.0}), 1.3
        )  # 超支 260/200
        self.assertIsNone(budget_exec_ratio({"budget": 0.0, "incurred": 50.0}))

    def test_deviation_reason(self):
        self.assertIn("超预算", deviation_reason(100, 130))
        self.assertIn("结余", deviation_reason(100, 70))
        self.assertIn("未发生", deviation_reason(100, 0))
        self.assertIn("无预算", deviation_reason(0, 50, has_budget=False))

    def test_summary_analysis_buckets(self):
        self.assertIn("显著超支", summary_analysis(100, 130))  # +30%
        self.assertIn("明显结余", summary_analysis(100, 70))  # -30%
        self.assertIn("合理区间", summary_analysis(100, 102))

    def test_l1_detail_rows_with_unit_rate(self):
        rows = l1_detail_rows(_snap(), {"06-00-0000": "框架"}, area=2.0)
        by_code = {r["code"]: r for r in rows}
        r = by_code["06-00-0000"]
        self.assertEqual(r["budget"], 180.0)
        self.assertEqual(r["budget_per_area"], 90.0)  # 180/2
        self.assertEqual(r["dynamic_per_area"], 90.0)  # 180/2
        self.assertEqual(r["deviation"], 0.0)
        self.assertTrue(r["reason"])

    def test_l1_detail_unit_rate_none_when_no_area(self):
        rows = l1_detail_rows(_snap(), area=0.0)
        self.assertIsNone(rows[0]["budget_per_area"])

    def test_code_hierarchy_three_levels(self):
        rows = code_hierarchy_rows(_snap(), {"06-00-0000": "框架"}, area=2.0)
        self.assertEqual(
            [(r["level"], r["code"]) for r in rows],
            [
                (1, "06-00-0000"),
                (2, "06-11-0000"),
                (3, "06-11-0010"),
                (2, "06-12-0000"),
                (3, "06-12-0020"),
                (1, "33-00-0000"),
                (2, "33-70-0000"),
            ],
        )
        l1_06 = next(r for r in rows if r["code"] == "06-00-0000" and r["level"] == 1)
        self.assertEqual(l1_06["budget"], 180.0)  # 子叶求和
        self.assertEqual(l1_06["desc"], "框架")
        self.assertTrue(l1_06["analysis"])  # 总结分析非空
        for detail in (row for row in rows if row["level"] == 3):
            self.assertEqual(detail["reason"], "")
            self.assertEqual(detail["analysis"], "")
        l2 = next(row for row in rows if row["code"] == "33-70-0000")
        self.assertEqual(l2["overrun"], 40.0)  # 90 incurred - 50 source budget.
        self.assertTrue(l2["reason"])
        self.assertTrue(l2["analysis"])
        self.assertEqual(len({(r["level"], r["code"]) for r in rows}), len(rows))


if __name__ == "__main__":
    unittest.main()

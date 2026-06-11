"""大改造III D-M2b: 成本报告聚合数据层(L1/费用类别/关键明细/历次时间序列)。"""

import unittest

from costflow.services.cost_report_data import (
    aggregate_by_fee_category,
    aggregate_by_l1,
    l1_of,
    large_deviation_rows,
    snapshot_history_series,
)
from costflow.services.cost_snapshot import build_cost_snapshot


def _snap():
    amounts = {
        "06-11-0010": {
            "budget": 100.0,
            "incurred": 0.0,
            "dynamic": 130.0,
            "has_budget": True,
            "desc": "Framing Labor",
        },
        "06-12-0020": {
            "budget": 80.0,
            "incurred": 0.0,
            "dynamic": 50.0,
            "has_budget": True,
            "desc": "Framing Material",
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
    def test_uses_frozen_fee_category(self):
        # 拍照时冻结的 fee_category 优先(分包商需合同信息, 冻结才准, 复核修)。
        snap = {
            "codes": [
                {"code": "06-11-0010", "desc": "L", "dynamic": 130.0, "fee_category": "分包商费用"},
                {"code": "x-y-z", "desc": "y", "dynamic": 50.0, "fee_category": "人工费"},
            ]
        }
        agg = aggregate_by_fee_category(snap)
        self.assertEqual(agg["分包商费用"], 130.0)
        self.assertEqual(agg["人工费"], 50.0)

    def test_fallback_no_subcontractor_without_contract_info(self):
        # 旧快照无 fee_category → 按码/描述分类; 不据 incurred 判分包商(incurred 含无合同付款)。
        agg = aggregate_by_fee_category(_snap())  # _snap codes 无 fee_category
        self.assertEqual(agg["人工费"], 130.0)  # 06-11-0010 labor
        self.assertEqual(agg["材料费"], 50.0)  # 06-12-0020 material
        self.assertEqual(agg["其他费用"], 90.0)  # 33-70-0000 非0010/0020 → 其他
        self.assertEqual(agg["分包商费用"], 0.0)  # 无合同信息 → 不误判分包商


class LargeDeviationTest(unittest.TestCase):
    def test_top_deviation_sorted_abs(self):
        rows = large_deviation_rows(_snap(), top_n=2)
        # 偏差: 06-11 +30, 06-12 -30, 33-70 +40 → |40|,|30|... top2
        self.assertEqual(rows[0]["code"], "33-70-0000")
        self.assertEqual(rows[0]["deviation"], 40.0)
        self.assertEqual(len(rows), 2)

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


if __name__ == "__main__":
    unittest.main()

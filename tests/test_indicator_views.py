"""大改造III C2c: 指标单方计算(建面单方 + 基准单方 + 合同单方), 金额走科目口径÷面积。"""

import unittest

from costflow.services.indicator_views import (
    area_unit_rates_for_project,
    benchmark_unit_rates_for_project,
    contract_unit_rates,
)

_AMOUNTS = {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "钢筋"}}
_INFO = {"building_area": 2000, "living_area": 1800, "plot_area": 5000}


class AreaUnitRatesTest(unittest.TestCase):
    def test_jianmian_danfang(self):
        out = area_unit_rates_for_project(_AMOUNTS, _INFO)
        r = out["01-11-0010"]
        self.assertEqual(r["desc"], "钢筋")
        self.assertEqual(r["budget"], 400000.0)
        self.assertEqual(r["budget_per_building"], 200.0)  # 400000/2000
        self.assertAlmostEqual(r["budget_per_living"], 400000 / 1800, places=4)
        self.assertEqual(r["dynamic_per_building"], 180.0)  # 360000/2000

    def test_missing_area_gives_none(self):
        out = area_unit_rates_for_project(_AMOUNTS, {"building_area": 0})
        self.assertIsNone(out["01-11-0010"]["budget_per_building"])  # 面积0 → 不可算
        self.assertIsNone(out["01-11-0010"]["budget_per_living"])  # 缺 living_area


class BenchmarkUnitRatesTest(unittest.TestCase):
    def test_benchmark_is_chosen_area(self):
        out = benchmark_unit_rates_for_project(_AMOUNTS, _INFO, "地块面积")
        r = out["01-11-0010"]
        self.assertEqual(r["benchmark_qty"], 5000.0)
        self.assertEqual(r["budget_per_benchmark"], 80.0)  # 400000/5000
        self.assertEqual(r["dynamic_per_benchmark"], 72.0)  # 360000/5000

    def test_unknown_benchmark_none(self):
        out = benchmark_unit_rates_for_project(_AMOUNTS, _INFO, "不存在指标")
        self.assertIsNone(out["01-11-0010"]["benchmark_qty"])
        self.assertIsNone(out["01-11-0010"]["budget_per_benchmark"])


class ContractUnitRatesTest(unittest.TestCase):
    def _areas(self):
        return {
            "P1": {"building_area": 2000, "living_area": 1800, "exterior_wall_area": 4000},
            "P2": {"building_area": 1000, "living_area": 900},
        }

    def test_single_project_single_line(self):
        contracts = [
            {
                "id": "C1",
                "name": "框架合同",
                "vendor_name": "甲供应商",
                "signed_date": "2024-03-01",
                "remark": "首期",
                "amount": 400000.0,
                "fallback_project_id": "P1",
                "lines": [{"code": "01-11-0010", "amount": 400000.0, "project_id": "P1"}],
            }
        ]
        rows = contract_unit_rates(
            contracts, self._areas(), {"P1": "麦德龙"}, {"01-11-0010": "钢筋"}
        )
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["contract_name"], "框架合同")
        self.assertEqual(r["project_name"], "麦德龙")
        self.assertEqual(r["cost_code_label"], "01-11-0010")
        self.assertEqual(r["desc_label"], "钢筋")
        self.assertEqual(r["amount"], 400000.0)
        self.assertEqual(r["amount_per_building"], 200.0)  # 400000/2000
        self.assertAlmostEqual(r["amount_per_living"], 400000 / 1800, places=4)
        self.assertEqual(r["remark"], "首期")

    def test_multi_project_splits_into_rows(self):
        contracts = [
            {
                "id": "C2",
                "name": "跨项目合同",
                "amount": 300000.0,
                "fallback_project_id": "P1",
                "lines": [
                    {"code": "01-11-0010", "amount": 200000.0, "project_id": "P1"},
                    {"code": "01-11-0010", "amount": 100000.0, "project_id": "P2"},
                ],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())
        self.assertEqual(len(rows), 2)
        by_pid = {r["project_id"]: r for r in rows}
        self.assertEqual(by_pid["P1"]["amount"], 200000.0)
        self.assertEqual(by_pid["P1"]["amount_per_building"], 100.0)  # 200000/2000
        self.assertEqual(by_pid["P2"]["amount"], 100000.0)
        self.assertEqual(by_pid["P2"]["amount_per_building"], 100.0)  # 100000/1000

    def test_benchmark_metric_per_contract(self):
        contracts = [
            {
                "id": "C3",
                "name": "外墙合同",
                "amount": 80000.0,
                "fallback_project_id": "P1",
                "lines": [{"code": "07-00-0000", "amount": 80000.0, "project_id": "P1"}],
            }
        ]
        rows = contract_unit_rates(
            contracts, self._areas(), benchmark_by_contract={"C3": "外墙面积"}
        )
        r = rows[0]
        self.assertEqual(r["benchmark"], "外墙面积")
        self.assertEqual(r["benchmark_qty"], 4000.0)
        self.assertEqual(r["amount_per_benchmark"], 20.0)  # 80000/4000

    def test_no_benchmark_and_missing_area(self):
        contracts = [
            {
                "id": "C4",
                "name": "无面积项目合同",
                "amount": 50000.0,
                "fallback_project_id": "PX",  # 无面积数据
                "lines": [{"code": "01-11-0010", "amount": 50000.0, "project_id": "PX"}],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())
        r = rows[0]
        self.assertIsNone(r["amount_per_building"])  # 项目无面积
        self.assertIsNone(r["amount_per_benchmark"])  # 未选基准
        self.assertEqual(r["benchmark"], "")

    def test_contract_without_lines_still_emits_row(self):
        contracts = [
            {
                "id": "C5",
                "name": "空明细合同",
                "amount": 0.0,
                "fallback_project_id": "P1",
                "lines": [],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project_id"], "P1")
        self.assertEqual(rows[0]["amount"], 0.0)
        self.assertEqual(rows[0]["cost_code_label"], "")


if __name__ == "__main__":
    unittest.main()

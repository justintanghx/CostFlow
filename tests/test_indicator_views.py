"""大改造III C2c: 指标单方计算(建面单方 + 基准单方), 金额走科目口径÷面积。"""

import unittest

from costflow.services.indicator_views import (
    area_unit_rates_for_project,
    benchmark_unit_rates_for_project,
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


if __name__ == "__main__":
    unittest.main()

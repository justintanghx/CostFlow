"""大改造III C2b: 面积类型→面积值映射 + 单方除法(owner 拍板的面积口径)。"""

import unittest

import pytest

from costflow.cost_logic import (
    BENCHMARK_AREA_TYPES,
    area_value,
    available_area_types,
    compute_area_metric,
)

pytestmark = pytest.mark.unit


class AreaValueTest(unittest.TestCase):
    def _vals(self):
        return {
            "building_area": 2000,
            "living_area": 1800,
            "main_floor_1_area": 1200,
            "exterior_wall_area": 3000,
            "plot_area": 5000,
        }

    def test_known_area_types(self):
        v = self._vals()
        self.assertEqual(area_value(v, "建筑面积"), 2000.0)
        self.assertEqual(area_value(v, "总建筑面积"), 2000.0)
        self.assertEqual(area_value(v, "生活面积"), 1800.0)
        self.assertEqual(area_value(v, "一层建筑面积"), 1200.0)
        self.assertEqual(area_value(v, "外墙面积"), 3000.0)
        self.assertEqual(area_value(v, "地块面积"), 5000.0)

    def test_unknown_or_missing(self):
        self.assertIsNone(area_value(self._vals(), "不存在的指标"))
        self.assertIsNone(area_value(None, "建筑面积"))
        # 字段缺失 → 0.0(可算但分母为0时单方不可算)
        self.assertEqual(area_value({}, "建筑面积"), 0.0)

    def test_unit_rate_via_area(self):
        v = self._vals()
        # 建面单方 = 金额 / 建筑面积
        self.assertEqual(compute_area_metric(400000, area_value(v, "建筑面积")).value, 200.0)
        # 面积为 0 → 不可算
        self.assertIsNone(compute_area_metric(400000, area_value({}, "建筑面积")).value)


class AvailableAreaTypesTest(unittest.TestCase):
    """req#13: 基准指标下拉随项目信息表面积列动态裁剪。"""

    def test_only_present_fields_in_canonical_order(self):
        # 基准指标只列当前业务允许的五类面积；地块面积不进入指标下拉。
        opts = available_area_types([{"building_area": 2000, "plot_area": 5000}])
        self.assertEqual(opts, ["building_area"])

    def test_zero_or_blank_fields_excluded(self):
        # 0/空/"-" 不算「有值」→ 不进下拉(避免列出项目没填的面积类型)。
        opts = available_area_types([{"building_area": 2000, "living_area": "0", "plot_area": ""}])
        self.assertEqual(opts, ["building_area"])

    def test_union_across_projects(self):
        # 多项目取并集: A 有建筑面积, B 有外墙面积 → 两者都列。
        opts = available_area_types([{"building_area": 1000}, {"exterior_wall_area": 800}])
        self.assertEqual(opts, ["building_area", "exterior_wall_area"])

    def test_empty_falls_back_to_all(self):
        # 完全无可用 → 退回全部候选(下拉不至于空)。
        self.assertEqual(available_area_types([]), list(BENCHMARK_AREA_TYPES))
        self.assertEqual(available_area_types([{}]), list(BENCHMARK_AREA_TYPES))


if __name__ == "__main__":
    unittest.main()

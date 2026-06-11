"""大改造III C2b: 面积类型→面积值映射 + 单方除法(owner 拍板的面积口径)。"""

import unittest

from costflow.cost_logic import area_value, compute_area_metric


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


if __name__ == "__main__":
    unittest.main()

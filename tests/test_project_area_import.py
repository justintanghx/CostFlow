"""owner #2 / M8: 项目面积导入(竖排面积表解析 + 属性→字段映射)纯函数测试。"""

import unittest

from costflow.services.project_area_import import (
    detect_area_columns,
    field_for_attribute,
    parse_area_rows,
)


class ProjectAreaImportTest(unittest.TestCase):
    def test_detect_columns(self):
        header = ["Name", "Notes", "Remarks", "Parent items", "Scope of Work", "Project"]
        c = detect_area_columns(header)
        self.assertEqual(c["name"], 0)
        self.assertEqual(c["value"], 1)
        self.assertEqual(c["parent"], 3)

    def test_field_mapping(self):
        self.assertEqual(field_for_attribute("Lot Size (SF)"), "plot_area")
        self.assertEqual(field_for_attribute("Main House Living Area (SF)"), "main_living_area")
        self.assertEqual(field_for_attribute("First Floor (SF)"), "main_floor_1_area")
        self.assertEqual(field_for_attribute("Second Floor (SF)"), "main_floor_2_area")
        self.assertEqual(field_for_attribute("Garage (SF)"), "main_garage_area")
        self.assertEqual(field_for_attribute("ADU (SF)"), "adu_living_area")
        # 「Total Area Incl. Garage」以 total 开头 → 不误入车库; 比率/覆盖率类无字段 → 忽略。
        self.assertEqual(field_for_attribute("Total Area Incl. Garage (SF)"), "")
        self.assertEqual(field_for_attribute("Floor Area Ratio (%)"), "")
        self.assertEqual(field_for_attribute("Lot Coverage (%)"), "")

    def test_parse_area_rows_groups_by_lot(self):
        values = [
            ["Name", "Notes", "Remarks", "Parent items"],
            ["Lot Size (SF)", "8581 ", "", "20888 CHERRYLAND - Lot 1"],
            ["Main House Living Area (SF)", "3304 ", "", "20888 CHERRYLAND - Lot 1"],
            ["First Floor (SF)", "1977", "", "20888 CHERRYLAND - Lot 1"],
            ["ADU (SF)", "563", "", "20888 CHERRYLAND - Lot 1"],
            ["Floor Area Ratio (%)", "43.3", "", "20888 CHERRYLAND - Lot 1"],
            ["Lot Size (SF)", "7535", "", "20882 CHERRYLAND - Lot 2"],
        ]
        out = parse_area_rows(values, 0, 1, 3)
        lot1 = out["20888 CHERRYLAND - Lot 1"]
        self.assertEqual(lot1["plot_area"], 8581.0)  # 尾随空格被清理
        self.assertEqual(lot1["main_living_area"], 3304.0)
        self.assertEqual(lot1["main_floor_1_area"], 1977.0)
        self.assertEqual(lot1["adu_living_area"], 563.0)
        self.assertNotIn("Floor Area Ratio", str(lot1))  # 比率行被忽略
        self.assertEqual(out["20882 CHERRYLAND - Lot 2"]["plot_area"], 7535.0)


if __name__ == "__main__":
    unittest.main()

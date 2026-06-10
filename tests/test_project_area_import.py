"""owner #2 / M8: 项目面积导入(竖排面积表 → 按 Project 聚合)纯函数测试。"""

import unittest

from costflow.services.project_area_import import (
    detect_area_columns,
    field_and_mode,
    parse_area_rows,
)


class ProjectAreaImportTest(unittest.TestCase):
    def test_detect_columns(self):
        header = ["Name", "Notes", "Remarks", "Parent items", "Scope of Work", "Project"]
        c = detect_area_columns(header)
        self.assertEqual(c["name"], 0)
        self.assertEqual(c["value"], 1)
        self.assertEqual(c["project"], 5)

    def test_field_and_mode(self):
        self.assertEqual(field_and_mode("Lot Size (SF)"), ("plot_area", "sum"))
        self.assertEqual(field_and_mode("Lot Size"), ("plot_area", "sum"))
        self.assertEqual(field_and_mode("Construction Type"), ("construction_type", "take"))
        self.assertEqual(field_and_mode("Construction"), ("project_type", "take"))
        self.assertEqual(field_and_mode("Zone"), ("zone", "take"))
        self.assertEqual(field_and_mode("Occupancy Group"), ("occupancy_group", "take"))
        self.assertEqual(
            field_and_mode("Total Main House Floor Area (SF)"), ("main_living_area", "sum")
        )
        self.assertEqual(field_and_mode("Main House Living Area (SF)"), ("main_living_area", "sum"))
        self.assertEqual(field_and_mode("First Floor Area (SF)"), ("main_floor_1_area", "sum"))
        self.assertEqual(field_and_mode("Second Floor (SF)"), ("main_floor_2_area", "sum"))
        self.assertEqual(field_and_mode("Third Floor (SF)"), ("main_floor_3_area", "sum"))
        self.assertEqual(field_and_mode("Garage Area (SF)"), ("main_garage_area", "sum"))
        self.assertEqual(field_and_mode("ADU Floor Area (SF)"), ("adu_living_area", "sum"))
        self.assertEqual(field_and_mode("Front Porch Area (SF)"), ("main_porch_area", "sum"))
        # 无对应字段 → 忽略, 不误入。
        self.assertEqual(field_and_mode("Total Area Incl. Garage (SF)"), ("", ""))
        self.assertEqual(field_and_mode("Total Building Area (SF)"), ("", ""))
        self.assertEqual(field_and_mode("Lot Coverage (%)"), ("", ""))
        self.assertEqual(field_and_mode("Proposed FAR (%)"), ("", ""))

    def test_sum_units_and_derive_floor_count(self):
        # 同一 Project 多个 Unit → 面积求和; Construction/Zone 取值; 楼层数推导。
        N, V, P = 0, 1, 5
        row = lambda nm, val, proj: [nm, val, "", "Unit", "", proj]  # noqa: E731
        values = [
            ["Name", "Notes", "Remarks", "Parent items", "Scope of Work", "Project"],
            row("Construction", "SFH", "940 Altschul Ave."),
            row("Construction Type", "V-B", "940 Altschul Ave."),
            row("Lot Size", "9615 SF", "940 Altschul Ave."),
            row("Total Main House Floor Area (SF)", "1434", "940 Altschul Ave."),
            row("First Floor Area (SF)", "1434", "940 Altschul Ave."),
            row("Second Floor Area (SF)", "No Second Floor", "940 Altschul Ave."),
            row("Garage Area (SF)", "No Garage", "940 Altschul Ave."),
            row("Total Main House Floor Area (SF)", "1470", "940 Altschul Ave."),  # Unit 2
            row("First Floor Area (SF)", "1470", "940 Altschul Ave."),
        ]
        out = parse_area_rows(values, N, V, P)
        a = out["940 Altschul Ave."]
        self.assertEqual(a["main_living_area"], 2904.0)  # 1434 + 1470 求和
        self.assertEqual(a["main_floor_1_area"], 2904.0)
        self.assertNotIn("main_floor_2_area", a)  # "No Second Floor" 被忽略
        self.assertEqual(a["project_type"], "SFH")
        self.assertEqual(a["construction_type"], "V-B")
        self.assertEqual(a["plot_area"], 9615.0)  # "9615 SF" 提取数字
        self.assertEqual(a["floor_count"], 1)  # 无二/三层面积 → 1 层

    def test_three_floor_sets_floor_count_3(self):
        N, V, P = 0, 1, 5
        row = lambda nm, val: [nm, val, "", "Unit 1", "", "X Ave."]  # noqa: E731
        values = [
            ["Name", "Notes", "Remarks", "Parent items", "Scope of Work", "Project"],
            row("First Floor (SF)", "1000"),
            row("Second Floor (SF)", "800"),
            row("Third Floor (SF)", "580"),
        ]
        out = parse_area_rows(values, N, V, P)
        self.assertEqual(out["X Ave."]["floor_count"], 3)
        self.assertEqual(out["X Ave."]["main_floor_3_area"], 580.0)


if __name__ == "__main__":
    unittest.main()

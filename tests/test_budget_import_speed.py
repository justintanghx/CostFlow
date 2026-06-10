"""owner 修复#1: 预算扫描读值加速(read_styled_sheets with_styles=False / only_sheets)。"""

import os
import tempfile
import unittest

from costflow.services.project_budget_workbook import read_styled_sheets


class ReadStyledSheetsTest(unittest.TestCase):
    def setUp(self):
        import openpyxl

        handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        self.path = handle.name
        handle.close()
        wb = openpyxl.Workbook()
        ws1 = wb.active
        ws1.title = "S0001"
        ws1["A1"] = "Cost Code"
        ws1["B1"] = "预算金额"
        ws1["A2"] = "03-31-0010"
        ws1["B2"] = 100
        ws2 = wb.create_sheet("S0002")
        ws2["A1"] = "Cost Code"
        ws2["A2"] = "06-11-0010"
        wb.save(self.path)
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_values_only_reads_all_sheets_values(self):
        sheets, errors = read_styled_sheets(self.path, with_styles=False)
        self.assertEqual(errors, [])
        names = {n for n, _g in sheets}
        self.assertEqual(names, {"S0001", "S0002"})
        grid = dict(sheets)["S0001"]
        self.assertEqual(grid["values"][0][0], "Cost Code")
        self.assertEqual(grid["values"][1][0], "03-31-0010")
        self.assertEqual(grid["styles"], {})  # 只读值, 无逐格样式(加速)

    def test_only_sheets_filters(self):
        sheets, errors = read_styled_sheets(self.path, with_styles=True, only_sheets={"S0001"})
        self.assertEqual(errors, [])
        self.assertEqual({n for n, _g in sheets}, {"S0001"})  # 没选的 S0002 不解析

    def test_full_styles_default(self):
        sheets, errors = read_styled_sheets(self.path)  # with_styles=True 默认
        self.assertEqual(errors, [])
        self.assertEqual({n for n, _g in sheets}, {"S0001", "S0002"})


if __name__ == "__main__":
    unittest.main()

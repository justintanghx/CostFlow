"""大改造III B2a: 带样式工作簿导出 —— 写出后用 openpyxl 读回, 断言样式/合并/大纲/超链接/冻结。"""

import os
import tempfile
import unittest

from openpyxl import load_workbook

from costflow.services.excel_workbook_export import (
    ExportCell,
    ExportColumn,
    ExportSheet,
    export_views,
)


class ExcelWorkbookExportTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        self.path = h.name
        h.close()
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def _sheet(self):
        cols = [
            ExportColumn("code", "Cost Code", width_chars=18, align="left"),
            ExportColumn("amount", "金额", width_chars=12, align="right"),
            ExportColumn("link", "链接", width_chars=20, align="left"),
        ]
        rows = [
            [ExportCell("01-00-0000", bold=True, bg="#DCE7F7"), ExportCell(100), ExportCell("")],
            [
                ExportCell("01-21-0010"),
                ExportCell(60, fg="#FF0000"),
                ExportCell("打开", hyperlink="https://lark.example/req/1"),
            ],
        ]
        return ExportSheet(
            name="科目视角",
            columns=cols,
            rows=rows,
            freeze_header_rows=1,
            merges=[(0, 0, 1, 0)],  # 合并 code 列前两数据行
            outline_levels=[1, 3],
            collapsed_rows=[False, True],
        )

    def test_roundtrip_styles(self):
        export_views([self._sheet()], self.path)
        wb = load_workbook(self.path)
        self.assertIn("科目视角", wb.sheetnames)
        ws = wb["科目视角"]
        # 表头(行1)粗体
        self.assertEqual(ws.cell(1, 1).value, "Cost Code")
        self.assertTrue(ws.cell(1, 1).font.bold)
        # 数据(行2 起): 值 + 粗体 + 背景填充
        self.assertEqual(ws.cell(2, 1).value, "01-00-0000")
        self.assertTrue(ws.cell(2, 1).font.bold)
        self.assertEqual(ws.cell(2, 1).fill.fgColor.rgb[-6:], "DCE7F7")
        # 字体色
        self.assertEqual(ws.cell(3, 2).value, 60)
        self.assertEqual(ws.cell(3, 2).font.color.rgb[-6:], "FF0000")
        # 超链接
        self.assertEqual(ws.cell(3, 3).hyperlink.target, "https://lark.example/req/1")
        # 冻结表头
        self.assertEqual(ws.freeze_panes, "A2")
        # 列宽
        self.assertAlmostEqual(ws.column_dimensions["A"].width, 18, delta=0.5)
        # 行大纲层级 + 折叠隐藏
        self.assertEqual(ws.row_dimensions[2].outline_level, 1)
        self.assertEqual(ws.row_dimensions[3].outline_level, 3)
        self.assertTrue(ws.row_dimensions[3].hidden)
        # 合并单元格
        self.assertIn("A2:A3", [str(m) for m in ws.merged_cells.ranges])

    def test_multi_sheet_and_title_sanitize(self):
        s1 = ExportSheet(name="A/B:C", columns=[ExportColumn("x", "X")], rows=[[ExportCell(1)]])
        s2 = ExportSheet(name="A/B:C", columns=[ExportColumn("x", "X")], rows=[[ExportCell(2)]])
        export_views([s1, s2], self.path)
        wb = load_workbook(self.path)
        # 非法字符被替换 + 重名去重 → 两个不同 sheet。
        self.assertEqual(len(wb.sheetnames), 2)
        for nm in wb.sheetnames:
            self.assertFalse(set(nm) & set("[]:*?/\\"))


if __name__ == "__main__":
    unittest.main()

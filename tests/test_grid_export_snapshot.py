"""大改造III B2b-i: Grid.export_snapshot 把当前视图渲染态导出为带样式 ExportSheet。

所见即所得: 可见列/文字/背景/粗体/合并/折叠层级/折叠隐藏/http 超链接, 再经 B2a export_views 写出。
"""

import os
import tempfile
import unittest

from openpyxl import load_workbook
from PyQt6.QtWidgets import QApplication

from costflow.services.excel_workbook_export import export_views
from costflow.views.grid import Grid, GridRow

_app = QApplication.instance() or QApplication([])


class GridExportSnapshotTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        self.path = h.name
        h.close()
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_snapshot_carries_text_style_and_link(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        keys = [c.key for c in g._model.columns()]
        k0, k1 = keys[0], keys[1]
        r0 = GridRow(
            row_id="r0",
            record_id=1,
            level=0,
            cells={k0: "01-00-0000", k1: "https://lark.example/req/1"},
            cell_backgrounds={k0: "#DCE7F7"},
            cell_bold={k0},
        )
        r1 = GridRow(row_id="r1", record_id=2, level=0, cells={k0: "01-21-0010", k1: "x"})
        g.set_rows([r0, r1])

        snap = g.export_snapshot("流程视角")
        self.assertEqual(len(snap.columns), len(keys))
        self.assertEqual(snap.rows[0][0].value, "01-00-0000")
        self.assertTrue(snap.rows[0][0].bold)
        self.assertEqual(snap.rows[0][0].bg[-6:].upper(), "DCE7F7")
        # http 单元格 → 超链接(流程原始网址); 非 http → 无
        self.assertEqual(snap.rows[0][1].hyperlink, "https://lark.example/req/1")
        self.assertIsNone(snap.rows[1][1].hyperlink)

        # 写出后 openpyxl 读回(表头占行1, 数据从行2)
        export_views([snap], self.path)
        ws = load_workbook(self.path)[load_workbook(self.path).sheetnames[0]]
        self.assertEqual(ws.cell(2, 1).value, "01-00-0000")
        self.assertEqual(ws.cell(2, 2).hyperlink.target, "https://lark.example/req/1")

    def test_snapshot_merges_outline_and_collapse(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        keys = [c.key for c in g._model.columns()]
        rows = [
            GridRow(
                row_id=f"r{i}",
                record_id=i,
                level=0,
                cells={keys[0]: f"v{i}"},
                cost_code_level=(1 if i == 0 else 2),
            )
            for i in range(2)
        ]
        g.set_rows(rows)
        g.setSpan(0, 0, 2, 1)  # 手动合并前两行第 0 列

        snap = g.export_snapshot("x")
        self.assertIn((0, 0, 1, 0), snap.merges)
        self.assertEqual(snap.outline_levels[0], 1)
        self.assertFalse(snap.collapsed_rows[1])

        # 折叠 L1(行0) → 行1 隐藏 → 再导出标记 collapsed
        g._on_outline_toggle(0)
        snap2 = g.export_snapshot("x")
        self.assertTrue(snap2.collapsed_rows[1])


if __name__ == "__main__":
    unittest.main()

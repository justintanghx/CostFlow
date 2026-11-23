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

    def test_cost_code_export_uses_the_visible_flow_link_column(self):
        from costflow.views.grid_columns import ViewMode

        g = Grid()
        self.addCleanup(g.deleteLater)
        g.set_view_mode(ViewMode.COST_CODE)
        rows = [
            GridRow(
                row_id="cc-04-42-0010",
                record_id=-1,
                level=0,
                is_group=True,
                cells={"cc_code": "04-42-0010"},
                raw_cells={"url": ""},
                merge_group="cc-04-42-0010",
                shared_columns={"cc_code"},
            ),
            GridRow(
                row_id="speed-1",
                record_id=1,
                level=1,
                cells={"cc_code": "04-42-0010"},
                raw_cells={"url": "https://lark.example/speed?q=a%20b&lang=中文"},
                merge_group="cc-04-42-0010",
                shared_columns={"cc_code"},
            ),
            GridRow(
                row_id="payment-1",
                record_id=2,
                level=1,
                cells={"cc_code": "04-42-0010"},
                raw_cells={"url": "https://lark.example/payment/2"},
                merge_group="cc-04-42-0010",
                shared_columns={"cc_code"},
            ),
            GridRow(
                row_id="ramp-1",
                record_id=3,
                level=1,
                cells={"cc_code": "04-42-0010"},
                raw_cells={"url": ""},
                merge_group="cc-04-42-0010",
                shared_columns={"cc_code"},
            ),
        ]
        for row in rows:
            row.cells["flow_url"] = row.raw_cells["url"]
        g.set_rows(rows)

        snap_zh = g.export_snapshot("科目视角", language="zh")
        snap_en = g.export_snapshot("科目视角", language="en")

        link_index = next(i for i, column in enumerate(snap_zh.columns) if column.key == "flow_url")
        self.assertNotIn("__authoritative_link", {column.key for column in snap_zh.columns})
        zh_labels = {column.key: column.label for column in snap_zh.columns}
        en_labels = {column.key: column.label for column in snap_en.columns}
        self.assertEqual(zh_labels["sw_cost_code"], "流程科目代码")
        self.assertEqual(zh_labels["recognized_cost_code"], "识别科目代码")
        self.assertEqual(en_labels["sw_cost_code"], "Flow Cost Code")
        self.assertEqual(en_labels["recognized_cost_code"], "Recognized Cost Code")
        self.assertNotIn("Cost Code", " ".join(zh_labels.values()))
        self.assertEqual(snap_zh.columns[link_index].label, "流程链接")
        self.assertEqual(snap_en.columns[link_index].label, "Flow Link")
        self.assertEqual(snap_zh.rows[1][link_index].value, rows[1].raw_cells["url"])
        self.assertEqual(snap_zh.rows[1][link_index].hyperlink, rows[1].raw_cells["url"])
        self.assertEqual(snap_zh.rows[2][link_index].hyperlink, rows[2].raw_cells["url"])
        self.assertEqual(snap_zh.rows[3][link_index].value, "")
        self.assertIsNone(snap_zh.rows[3][link_index].hyperlink)
        self.assertTrue(all(merge[1] != link_index for merge in snap_zh.merges))

        export_views([snap_zh], self.path)
        wb = load_workbook(self.path)
        ws = wb[wb.sheetnames[0]]
        self.assertEqual(ws.cell(3, link_index + 1).value, rows[1].raw_cells["url"])
        self.assertEqual(
            ws.cell(3, link_index + 1).hyperlink.target,
            rows[1].raw_cells["url"],
        )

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

    def test_unmerged_grid_skips_per_cell_span_lookup(self):
        from unittest.mock import patch

        grid = Grid()
        self.addCleanup(grid.deleteLater)
        grid.set_rows([GridRow(row_id=str(i), record_id=i, level=0, cells={}) for i in range(3)])
        grid.setSpan(0, 0, 2, 1)
        self.assertEqual(grid.span_origin_map()[(1, 0)], (0, 0))
        grid.clearSpans()
        with patch.object(grid, "rowSpan", side_effect=AssertionError("unexpected scan")):
            self.assertEqual(grid.span_origin_map(), {})

    def test_span_origin_map_fills_covered_cells(self):
        # 条10: 合并块覆盖格底层为空 → CSV(无合并)导出会空白; span_origin_map 把覆盖格映到
        # 左上角(值所在), 取值即"所见即所得"。
        from PyQt6.QtCore import Qt

        g = Grid()
        self.addCleanup(g.deleteLater)
        keys = [c.key for c in g._model.columns()]
        k0 = keys[0]
        rows = [
            GridRow(row_id="r0", record_id=0, level=0, cells={k0: "MERGED-VALUE"}),
            GridRow(row_id="r1", record_id=1, level=0, cells={k0: ""}),  # 覆盖格底层空
            GridRow(row_id="r2", record_id=2, level=0, cells={k0: ""}),
        ]
        g.set_rows(rows)
        g.setSpan(0, 0, 3, 1)  # 三行第 0 列纵向合并
        omap = g.span_origin_map()
        self.assertEqual(omap.get((1, 0)), (0, 0))
        self.assertEqual(omap.get((2, 0)), (0, 0))
        self.assertNotIn((0, 0), omap)  # 左上角自己不在覆盖图

        def csv_val(r, c):  # 复刻 _v2_grid_export_rows 的取值逻辑
            rr, cc = omap.get((r, c), (r, c))
            v = g._model.data(g._model.index(rr, cc), Qt.ItemDataRole.DisplayRole)
            return "" if v is None else str(v)

        self.assertEqual(csv_val(1, 0), "MERGED-VALUE")  # 覆盖格不再空白
        self.assertEqual(csv_val(2, 0), "MERGED-VALUE")

    def test_excel_export_preserves_merged_value(self):
        # 条10: Excel 走真合并 → 合并左上角值保留可读(所见即所得), 合并范围登记。
        g = Grid()
        self.addCleanup(g.deleteLater)
        keys = [c.key for c in g._model.columns()]
        rows = [
            GridRow(row_id="r0", record_id=0, level=0, cells={keys[0]: "BLK"}),
            GridRow(row_id="r1", record_id=1, level=0, cells={keys[0]: ""}),
        ]
        g.set_rows(rows)
        g.setSpan(0, 0, 2, 1)
        snap = g.export_snapshot("x")
        # 修复潜伏 bug: 每个合并只记一次于左上角(不再因覆盖格 span>1 重复/越界)。
        self.assertEqual(snap.merges, [(0, 0, 1, 0)])
        export_views([snap], self.path)
        wb = load_workbook(self.path)
        ws = wb[wb.sheetnames[0]]
        self.assertEqual(ws.cell(2, 1).value, "BLK")  # 合并左上角值在
        self.assertIn("A2:A3", [str(m) for m in ws.merged_cells.ranges])


class FooterUnitPriceAndExportTest(unittest.TestCase):
    def setUp(self):
        from costflow.services.i18n import current_language, set_language

        previous = current_language()
        self.addCleanup(set_language, previous)
        set_language("zh")

    """条7: 单价列不求和 + 固定合计行也导出。"""

    def test_unit_price_column_not_summed(self):
        from costflow.views.grid_columns import GridColumn, ViewMode
        from costflow.views.presenter import build_footer_row

        rows = [
            GridRow(row_id="r0", record_id=0, level=0, cells={"amt": "100", "price": "5"}),
            GridRow(row_id="r1", record_id=1, level=0, cells={"amt": "200", "price": "7"}),
        ]
        cols = [
            GridColumn("name", "名称", "g"),
            GridColumn("amt", "金额", "g", is_amount=True),
            GridColumn("price", "单价", "g", is_amount=True, no_footer_sum=True),
        ]
        footer = build_footer_row(rows, cols, ViewMode.FLOW)
        self.assertEqual(footer.cells.get("amt"), "300.00")  # 金额求和
        self.assertNotIn("price", footer.cells)  # 单价不求和(留空)

    def test_contract_ledger_footer_sums(self):
        # 条7: 合同台账有合计行(合同金额/拆分合同金额求和)。
        from costflow.views.grid_columns import ViewMode, visible_columns
        from costflow.views.presenter import build_footer_row

        rows = [
            GridRow(
                row_id="c0",
                record_id=0,
                level=0,
                cells={"led_contract_amount": "100", "led_scope_split_amount": "100"},
            ),
            GridRow(
                row_id="c1",
                record_id=1,
                level=0,
                cells={"led_contract_amount": "200", "led_scope_split_amount": "200"},
            ),
        ]
        f = build_footer_row(
            rows, visible_columns(ViewMode.CONTRACT_LEDGER), ViewMode.CONTRACT_LEDGER
        )
        self.assertIsNotNone(f)
        self.assertEqual(f.cells.get("led_contract_amount"), "300.00")
        self.assertEqual(f.cells.get("led_scope_split_amount"), "300.00")

    def test_project_info_area_columns_summed(self):
        # 条7(owner): 项目信息视角面积列在合计行求和(总面积)。
        from costflow.views.grid_columns import ViewMode, visible_columns
        from costflow.views.presenter import build_footer_row

        cols = visible_columns(ViewMode.PROJECT_INFO)
        self.assertTrue([c for c in cols if c.is_amount])  # 面积列已标 is_amount
        k = "project_info_building_area"
        rows = [
            GridRow(row_id="p0", record_id=-1, level=0, cells={k: "1000"}),
            GridRow(row_id="p1", record_id=-1, level=0, cells={k: "2000"}),
        ]
        f = build_footer_row(rows, cols, ViewMode.PROJECT_INFO)
        self.assertIsNotNone(f)
        self.assertEqual(f.cells.get(k), "3,000.00")  # _fmt_amount 千分位

    def test_project_info_area_sum_columns_are_named_ordered_and_grouped(self):
        from costflow.views.grid_columns import G_PROJECT_INFO_SUMMARY, ViewMode, visible_columns

        cols = visible_columns(ViewMode.PROJECT_INFO)
        by_key = {c.key: c for c in cols}
        ordered_keys = [c.key for c in cols]
        expected = [
            "project_info_building_area",
            "project_info_main_building_area",
            "project_info_adu_building_area",
            "project_info_living_area",
        ]

        self.assertEqual(
            [by_key[key].label for key in expected],
            [
                "主屋+ADU建筑面积求和",
                "主屋建筑面积求和",
                "ADU建筑面积求和",
                "生活面积求和",
            ],
        )
        self.assertTrue(all(by_key[key].group_id == G_PROJECT_INFO_SUMMARY for key in expected))
        start = ordered_keys.index("project_info_building_area")
        self.assertEqual(ordered_keys[start : start + len(expected)], expected)

    def test_export_appends_footer_row(self):
        g = Grid()
        self.addCleanup(g.deleteLater)
        keys = [c.key for c in g._model.columns()]
        g.set_rows([GridRow(row_id="r0", record_id=0, level=0, cells={keys[0]: "A"})])
        footer = GridRow(
            row_id="__totals__",
            record_id=-1,
            level=0,
            is_group=True,
            cells={keys[0]: "合计", keys[1]: "999.00"},
            cell_bold={keys[1]},
        )
        g.set_footer_row(footer)
        snap = g.export_snapshot("x", language="zh")
        last = snap.rows[-1]  # 末行 = 合计行
        self.assertEqual(last[0].value, "合计（当前筛选）")
        self.assertEqual(last[1].value, "999.00")
        self.assertTrue(last[1].bold)
        self.assertEqual(len(snap.rows), 2)  # 1 数据行 + 1 合计行

    def test_footer_band_pinned_and_self_heals_alignment(self):
        # 条7(owner 要"钉住"): 合计行用底部 pinned 浮层(不滚到底也可见); 列宽自愈镜像主视图真实宽
        # → 横滚也不错位(根治"合计金额跑到别的列")。
        from PyQt6.QtCore import Qt

        from costflow.views.grid_columns import ViewMode, visible_columns
        from costflow.views.presenter import build_footer_row

        g = Grid()
        self.addCleanup(g.deleteLater)
        cols = visible_columns(ViewMode.CONTRACT_LEDGER)
        amt = next(c.key for c in cols if c.is_amount)
        ci = [c.key for c in cols].index(amt)
        data = [
            GridRow(
                row_id=f"led-{i}",
                record_id=-1,
                level=0,
                cells={cols[0].key: f"C{i}", amt: str(1000 * (i + 1))},
            )
            for i in range(3)
        ]
        footer = build_footer_row(data, cols, ViewMode.CONTRACT_LEDGER)
        g.apply_state(rows=data, footer=footer, mode=ViewMode.CONTRACT_LEDGER)
        # 合计在 pinned 浮层(钉住), 主表只剩数据行(不内嵌、不滚到底也可见)。
        self.assertEqual(g._model.rowCount(), 3)
        self.assertEqual(g._footer_model.rowCount(), 1)
        self.assertFalse(g._footer_view.isHidden())
        fm = g._footer_model
        self.assertEqual(fm.data(fm.index(0, ci), Qt.ItemDataRole.DisplayRole), "6,000.00")
        # ★自愈: 制造合计带某列宽 ≠ 主视图(漏同步), _update_footer_geometry 强制纠正回主视图真实宽。
        g.setColumnWidth(ci, 333)
        g._footer_view.setColumnWidth(ci, 99)  # 人为错位
        g._update_footer_geometry()
        self.assertEqual(g._footer_view.columnWidth(ci), 333)  # 已镜像主视图真实宽

    def test_footer_band_exported(self):
        # 钉住浮层的合计行仍导出(从 _footer_model 取, 在正确列)。
        from costflow.views.grid_columns import ViewMode, visible_columns
        from costflow.views.presenter import build_footer_row

        g = Grid()
        self.addCleanup(g.deleteLater)
        cols = visible_columns(ViewMode.CONTRACT_LEDGER)
        amt = next(c.key for c in cols if c.is_amount)
        ci = [c.key for c in cols].index(amt)
        data = [
            GridRow(row_id="led-0", record_id=-1, level=0, cells={cols[0].key: "C0", amt: "6000"})
        ]
        footer = build_footer_row(data, cols, ViewMode.CONTRACT_LEDGER)
        g.apply_state(rows=data, footer=footer, mode=ViewMode.CONTRACT_LEDGER)
        snap = g.export_snapshot("x")
        self.assertEqual(snap.rows[-1][0].value, "合计（当前筛选）")
        self.assertEqual(snap.rows[-1][ci].value, "6,000.00")

    def test_footer_band_respects_explicit_export_language(self):
        from costflow.views.grid_columns import ViewMode, visible_columns
        from costflow.views.presenter import build_footer_row

        g = Grid()
        self.addCleanup(g.deleteLater)
        cols = visible_columns(ViewMode.CONTRACT_LEDGER)
        amt = next(c.key for c in cols if c.is_amount)
        data = [
            GridRow(row_id="led-0", record_id=-1, level=0, cells={cols[0].key: "C0", amt: "6000"})
        ]
        footer = build_footer_row(data, cols, ViewMode.CONTRACT_LEDGER)
        g.apply_state(rows=data, footer=footer, mode=ViewMode.CONTRACT_LEDGER)

        snap = g.export_snapshot("x", language="en")

        self.assertEqual(snap.rows[-1][0].value, "Total (Current Filter)")


if __name__ == "__main__":
    unittest.main()

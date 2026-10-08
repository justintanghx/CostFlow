"""冻结列「单控件原地绘制」(owner 2026-06-20): 退役历代「双表叠加」, 改为**同一个表格**里把最左
N 个可见列在 paintEvent 固定 x 重画 → 没有第二个控件的几何要同步 → 「白裂缝」由构造消除(此前反复
7-8 次都是两套独立几何 1px 对不齐)。

本测试守护单控件不变量(headless 可断言):
- 表头冻结列 = 最左 N 个**可见**列(隐藏/列集后不冒中间列);
- 命中测试把固定冻结带内的点映射回正确冻结格——**横滚后仍命中用户看到的那一列**(关键: 原地绘制后,
  屏幕该处下方其实是滚走的别列, 不映射就点错);
- 冻结格的编辑器矩形固定在最左、不随横滚漂移;
- 取消冻结清空; 冻结不反隐藏/不清零主列。
另含一个离屏渲染冒烟: 冻结区右缘的品牌绿分隔线确实被画出(= 冻结区原地绘制生效)。
"""

import unittest

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QStyledItemDelegate

from costflow.views.grid import FROZEN_DIVIDER_COLOR, Grid, GridRow, paint_frozen_columns
from costflow.views.grid_columns import ViewMode

_app = QApplication.instance() or QApplication([])


def _cc_rows():
    return [
        GridRow(
            "cc-06-00-0000",
            -1,
            0,
            is_group=True,
            cells={"cc_code": "06-00-0000 X"},
            cost_code_level=1,
        ),
        GridRow(
            "cc-06-11-0010",
            -1,
            0,
            is_group=True,
            cells={"cc_code": "06-11-0010 Z"},
            cost_code_level=3,
        ),
        GridRow("1-L1", 1, 1, cells={"flow_detail": "f1"}, cost_code_level=4),
    ]


def _visible_keys(g):
    cols = g._model.columns()
    return [cols[i].key for i in range(len(cols)) if not g.isColumnHidden(i)]


class FrozenSingleControlTest(unittest.TestCase):
    def setUp(self):
        self.g = Grid()
        self.g.set_view_mode(ViewMode.COST_CODE)
        self.g.set_rows(_cc_rows())
        self.g.apply_column_level(3)  # 列集 3: 隐藏一部分列, 留若干列
        # 给所有可见列一个较宽固定宽 → 必定可横向滚动(才测得到「横滚后冻结」)。
        for i in self.g._visible_logical_columns():
            self.g.setColumnWidth(i, 140)
        self.g.resize(560, 220)
        self.g.show()
        _app.processEvents()

    def tearDown(self):
        self.g.close()
        self.g.deleteLater()
        _app.processEvents()

    def _scroll_to_right(self):
        bar = self.g.horizontalScrollBar()
        bar.setValue(bar.maximum())
        _app.processEvents()

    # ── 单控件不变量 ──────────────────────────────────────────────────────
    def test_header_frozen_cols_are_leftmost_visible(self):
        self.g.set_frozen_count(2)
        vis = self.g._visible_logical_columns()
        self.assertEqual(self.g._header._frozen_cols, vis[:2])  # 最左 2 个可见列

    def test_freeze_does_not_unhide_main_columns(self):
        before = _visible_keys(self.g)
        self.g.set_frozen_count(1)
        self.assertEqual(_visible_keys(self.g), before)  # 冻结绝不反隐藏主列

    def test_freeze_does_not_zero_columns(self):
        vis = self.g._visible_logical_columns()
        before = [self.g.columnWidth(i) for i in vis]
        self.g.set_frozen_count(2)
        self.assertEqual([self.g.columnWidth(i) for i in vis], before)  # 不清零任何列宽

    def test_freeze_at_current_counts_visible_not_logical(self):
        vis = self.g._visible_logical_columns()
        self._scroll_to_right()
        self.assertGreater(self.g.horizontalScrollBar().value(), 0)
        self.g.setCurrentIndex(self.g._model.index(0, vis[2]))
        self.assertEqual(self.g.freeze_at_current(), 3)  # 按可见列计数
        self.assertEqual(self.g.horizontalScrollBar().value(), 0)
        frozen_width = sum(self.g.columnWidth(column) for column in vis[:3])
        self.assertEqual(self.g.columnViewportPosition(vis[3]), frozen_width)

    def test_unfreeze_clears(self):
        self.g.set_frozen_count(2)
        self.g.set_frozen_count(0)
        self.assertEqual(self.g._frozen_count, 0)
        self.assertEqual(self.g._header._frozen_cols, [])

    def test_frozen_survives_apply_state_refresh(self):
        self.g.set_frozen_count(2)
        self.g.horizontalScrollBar().setValue(80)
        before = self.g.horizontalScrollBar().value()
        self.assertGreater(before, 0)
        before_anchor = self.g._capture_frozen_scroll_anchor()["anchor_key"]
        self.g.apply_state(rows=_cc_rows(), mode=ViewMode.COST_CODE, frozen_count=2)
        vis = self.g._visible_logical_columns()
        self.assertEqual(self.g._header._frozen_cols, vis[:2])
        self.assertEqual(
            self.g._capture_frozen_scroll_anchor()["anchor_key"],
            before_anchor,
        )
        self.assertLessEqual(self.g.horizontalScrollBar().value(), before)

    def test_same_schema_authoritative_refresh_preserves_frozen_column_anchor(self):
        self.g.set_frozen_count(2)
        self.g.horizontalScrollBar().setValue(80)
        before = self.g.horizontalScrollBar().value()
        self.assertGreater(before, 0)

        self.g.apply_authoritative_rows(
            rows=_cc_rows(),
            mode=ViewMode.COST_CODE,
            frozen_count=2,
        )

        self.assertEqual(self.g.horizontalScrollBar().value(), before)
        self.assertEqual(
            self.g._footer_view.horizontalScrollBar().value(),
            before,
        )

    def test_frozen_cell_rect_fixed_under_hscroll(self):
        vis = self.g._visible_logical_columns()
        self.g.set_frozen_count(2)
        idx0 = self.g._model.index(0, vis[0])
        r0 = self.g.frozen_cell_rect(idx0)
        self.assertIsNotNone(r0)
        self.assertEqual(r0.left(), 0)  # 最左冻结列固定从 x=0 起
        self._scroll_to_right()
        r1 = self.g.frozen_cell_rect(idx0)
        self.assertEqual(r1.left(), 0)  # 横滚后冻结格 x 不变(原地)
        # 对照: 非冻结列的 visualRect 横滚后 x 变(确有横滚发生)。
        non = self.g._model.index(0, vis[3])
        self.assertIsNone(self.g.frozen_cell_rect(non))  # 非冻结列无固定 rect

    def test_horizontal_scroll_preserves_pixels_beside_frozen_strip(self):
        vis = self.g._visible_logical_columns()
        self.g.set_frozen_count(2)
        divider = sum(self.g.columnWidth(column) for column in vis[:2])

        # The frozen strip clips the partly scrolled column; dragging must not
        # jump to the next complete column.
        self.g.horizontalScrollBar().setValue(37)
        _app.processEvents()
        self.assertEqual(self.g.horizontalScrollBar().value(), 37)
        self.assertEqual(self.g._footer_view.horizontalScrollBar().value(), 37)

        # The terminal pixel aligns the last edge without a trailing blank strip.
        self._scroll_to_right()
        last = vis[-1]
        last_left = self.g.columnViewportPosition(last)
        self.assertGreaterEqual(last_left, divider)
        self.assertLessEqual(last_left + self.g.columnWidth(last), self.g.viewport().width())
        self.assertEqual(last_left + self.g.columnWidth(last), self.g.viewport().width())

    def test_overwide_final_column_has_a_terminal_stop_for_its_right_edge(self):
        vis = self.g._visible_logical_columns()
        self.g.set_frozen_count(2)
        divider = sum(self.g.columnWidth(column) for column in vis[:2])
        pane_width = self.g.viewport().width() - divider
        last = vis[-1]
        self.g.setColumnWidth(last, pane_width + 240)
        self.g._rebuild_frozen_scroll_plan()

        self._scroll_to_right()

        self.assertIn(
            self.g.horizontalScrollBar().value(),
            self.g._frozen_scroll_boundaries,
        )
        self.assertLessEqual(
            self.g.columnViewportPosition(last) + self.g.columnWidth(last),
            self.g.viewport().width(),
        )

    def test_indexat_maps_frozen_strip_after_scroll(self):
        vis = self.g._visible_logical_columns()
        self.g.set_frozen_count(2)
        self._scroll_to_right()
        w0 = self.g.columnWidth(vis[0])
        y = self.g.rowViewportPosition(0) + 3
        ix = self.g.indexAt(QPoint(max(1, w0 // 2), y))
        self.assertTrue(ix.isValid())
        # ★关键: 命中最左冻结列(用户看到的), 而非被滚到该屏幕位置的别列。
        self.assertEqual(ix.column(), vis[0])
        self.assertEqual(ix.row(), 0)

    def test_frozen_overlay_forwards_click_double_click_and_context(self):
        self.g.set_frozen_count(1)
        overlay = self.g._frozen_view
        index = self.g._model.index(2, self.g._visible_logical_columns()[0])
        clicks = []
        doubles = []
        contexts = []
        self.g.rowClicked.connect(lambda row_id, key: clicks.append((row_id, key)))
        self.g.rowDoubleClicked.connect(lambda row_id, key: doubles.append((row_id, key)))
        self.g.contextRequest.connect(lambda row_id, key, _pos: contexts.append((row_id, key)))

        overlay.clicked.emit(index)
        overlay.doubleClicked.emit(index)
        self.g._on_frozen_context(overlay.visualRect(index).center())

        expected = ("1-L1", "cc_code")
        self.assertEqual(clicks, [expected])
        self.assertEqual(doubles, [expected])
        self.assertEqual(contexts, [expected])

    def test_render_paints_frozen_divider(self):
        self.g.set_frozen_count(2)
        self._scroll_to_right()
        vp = self.g.viewport()
        if vp.width() <= 0 or vp.height() <= 0:
            self.skipTest("offscreen viewport has no size")
        img = QImage(vp.size(), QImage.Format.Format_ARGB32)
        img.fill(0xFFFFFFFF)
        vp.render(img)
        fw = sum(self.g.columnWidth(c) for c in self.g._frozen_logical_columns())
        target = QColor(FROZEN_DIVIDER_COLOR)
        found = False
        for x in (fw - 2, fw - 1, fw):
            if not (0 <= x < img.width()):
                continue
            for y in range(0, min(img.height(), 80)):
                c = QColor(img.pixel(x, y))
                if (
                    abs(c.red() - target.red()) < 50
                    and abs(c.green() - target.green()) < 50
                    and abs(c.blue() - target.blue()) < 50
                ):
                    found = True
                    break
            if found:
                break
        self.assertTrue(found, "冻结区右缘绿色分隔线未画出 → 冻结区可能没原地绘制")

    def test_span_origin_above_viewport_is_still_painted_once(self):
        """Scrolling into a merged block must not blank its frozen column."""

        class RecordingDelegate(QStyledItemDelegate):
            def __init__(self, parent=None):
                super().__init__(parent)
                self.painted = []

            def paint(self, painter, option, index):
                self.painted.append((index.row(), index.column(), option.rect.top()))
                super().paint(painter, option, index)

        rows = [
            GridRow(
                row_id=f"span-{row}",
                record_id=row,
                level=0,
                cells={"cc_code": "06-00-0000" if row == 0 else "", "flow_detail": str(row)},
                merge_group="shared-span",
                shared_columns={"cc_code"},
            )
            for row in range(24)
        ]
        self.g.set_rows(rows)
        self.g.set_frozen_count(1)
        delegate = RecordingDelegate(self.g)
        self.g.setItemDelegate(delegate)
        self.g.verticalScrollBar().setValue(self.g.verticalScrollBar().maximum())
        _app.processEvents()
        delegate.painted.clear()

        paint_frozen_columns(self.g, self.g._frozen_logical_columns(), 0)

        frozen_column = self.g._frozen_logical_columns()[0]
        span_paints = [item for item in delegate.painted if item[:2] == (0, frozen_column)]
        self.assertEqual(len(span_paints), 1)

    def test_frozen_merged_hit_and_editor_use_visible_subject_cell_after_scroll(self):
        from PyQt6.QtWidgets import QLineEdit, QStyleOptionViewItem

        rows = [GridRow(f"merged-{row}", row, 0, merge_group="subject", shared_columns={"cc_code"},
                        cells={"cc_code": "06-11-0010" if row == 0 else "", "flow_detail": str(row)})
                for row in range(1300)]
        self.g.set_rows(rows)
        self.g.set_frozen_count(1)
        for zoom in (1.0, 1.5, 2.0):
            with self.subTest(zoom=zoom):
                self.g.set_zoom(zoom)
                self.g.horizontalScrollBar().setValue(37)
                self.g.verticalScrollBar().setValue(800 * self.g.rowHeight(0))
                _app.processEvents()
                column = self.g._visible_logical_columns()[0]
                point = QPoint(min(30, self.g.columnWidth(column) // 2), 40)
                index = self.g.indexAt(point)
                self.assertEqual((index.row(), index.column()), (0, column))
                rectangle = self.g.frozen_cell_rect(index)
                self.assertTrue(rectangle.contains(point))
                self.assertEqual(rectangle.left(), 0)
                self.assertGreaterEqual(rectangle.top(), 0)
                editor = QLineEdit(self.g.viewport())
                option = QStyleOptionViewItem()
                option.rect = self.g.visualRect(index)
                self.g.itemDelegate().updateEditorGeometry(editor, option, index)
                self.assertGreaterEqual(editor.geometry().top(), 0)
                self.assertGreaterEqual(editor.geometry().left(), 0)
                self.assertLessEqual(editor.geometry().bottom(), self.g.viewport().height())
                editor.deleteLater()
        # A filtered publication rebuilds the merged cell around only its new rows.
        self.g.apply_authoritative_rows(rows=rows[600:920], mode=ViewMode.COST_CODE, frozen_count=1)
        _app.processEvents()
        index = self.g.indexAt(QPoint(30, 40))
        self.assertEqual(index.row(), 0)
        self.assertEqual(self.g.grid_model().rows()[index.row()].row_id, "merged-600")


class FrozenFooterTest(unittest.TestCase):
    """合计行条用 _FrozenPaintTableView 原地画冻结列(退役 _frozen_footer_view 叠加)。"""

    def _grid(self):
        g = Grid()
        g.set_view_mode(ViewMode.COST_CODE)
        g.set_rows(_cc_rows())
        return g

    def test_footer_provider_returns_leftmost_when_frozen(self):
        g = self._grid()
        g.set_frozen_count(2)
        self.assertEqual(list(g._footer_view._frozen_provider()), g._frozen_logical_columns())

    def test_footer_provider_empty_when_unfrozen(self):
        g = self._grid()
        self.assertEqual(list(g._footer_view._frozen_provider()), [])

    def test_footer_has_only_one_visible_frozen_render_surface(self):
        """冻结 footer 只能由自身原地重画；旧双表 overlay 不得再次盖到它上面。"""
        g = self._grid()
        footer = GridRow(
            row_id="__totals__",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"cc_code": "合计", "bg_amount": "1,800.00"},
        )
        g.apply_state(
            rows=_cc_rows(),
            footer=footer,
            mode=ViewMode.COST_CODE,
            frozen_count=2,
        )
        g.resize(560, 220)
        g.show()
        _app.processEvents()

        self.assertTrue(g._footer_view.isVisible())
        self.assertEqual(g._footer_model.rowCount(), 1)
        # _footer_view 已经是 _FrozenPaintTableView；再显示旧
        # _frozen_footer_view 会形成两套独立列宽/滚动几何并遮盖真实合计值。
        legacy_overlay = getattr(g, "_frozen_footer_view", None)
        self.assertTrue(legacy_overlay is None or legacy_overlay.isHidden())
        g.close()
        g.deleteLater()
        _app.processEvents()


class FrozenPaintTableViewCountModeTest(unittest.TestCase):
    """指标分析等复用的 `_FrozenPaintTableView`(count 模式, 退役 FrozenColumns overlay): 自管冻结数 +
    原地绘制 + 命中映射 + 表头(FreezeAwareHeaderView)冻结同步。"""

    def _view(self):
        from PyQt6.QtGui import QStandardItem, QStandardItemModel

        from costflow.views.grid import FreezeAwareHeaderView, _FrozenPaintTableView

        v = _FrozenPaintTableView()
        v.setHorizontalHeader(FreezeAwareHeaderView(Qt.Orientation.Horizontal, v))
        m = QStandardItemModel(6, 8)
        for r in range(6):
            for c in range(8):
                m.setItem(r, c, QStandardItem(f"r{r}c{c}"))
        v.setModel(m)
        for c in range(8):
            v.setColumnWidth(c, 120)  # 宽列 → 必可横滚
        v.resize(480, 200)
        v.show()
        _app.processEvents()
        return v

    def test_set_count_and_freeze_at_current(self):
        v = self._view()
        v.set_frozen_count(2)
        self.assertEqual(v.frozen_count(), 2)
        v.setCurrentIndex(v.model().index(0, 2))
        self.assertEqual(v.freeze_at_current(), 3)
        v.close()
        v.deleteLater()

    def test_header_frozen_cols_synced(self):
        v = self._view()
        v.set_frozen_count(2)
        self.assertEqual(v.horizontalHeader()._frozen_cols, [0, 1])
        v.close()
        v.deleteLater()

    def test_indexat_and_rect_fixed_after_scroll(self):
        v = self._view()
        v.set_frozen_count(2)
        bar = v.horizontalScrollBar()
        bar.setValue(bar.maximum())
        _app.processEvents()
        r0 = v.frozen_cell_rect(v.model().index(0, 0))
        self.assertIsNotNone(r0)
        self.assertEqual(r0.left(), 0)  # 冻结格固定从 x=0 起
        y = v.rowViewportPosition(0) + 3
        ix = v.indexAt(QPoint(60, y))  # 点最左冻结列中部
        self.assertTrue(ix.isValid())
        self.assertEqual(ix.column(), 0)  # 横滚后仍命中冻结列 0(非滚到该位的别列)
        v.close()
        v.deleteLater()

    def test_count_mode_scroll_keeps_pixels_and_reaches_exact_last_edge(self):
        v = self._view()
        v.set_frozen_count(2)
        divider = v.columnWidth(0) + v.columnWidth(1)
        v.horizontalScrollBar().setValue(37)
        _app.processEvents()
        self.assertEqual(v.horizontalScrollBar().value(), 37)
        self.assertEqual(v.indexAt(QPoint(30, 10)).column(), 0)
        self.assertEqual(v.columnViewportPosition(2), divider - 37)
        v.horizontalScrollBar().setValue(v.horizontalScrollBar().maximum())
        self.assertEqual(v.columnViewportPosition(7) + v.columnWidth(7), v.viewport().width())
        v.close()
        v.deleteLater()

    def test_count_mode_merged_cell_keeps_its_origin_after_vertical_scroll(self):
        v = self._view()
        v.setSpan(0, 0, 6, 1)
        v.set_frozen_count(2)
        v.horizontalScrollBar().setValue(37)
        v.verticalScrollBar().setValue(v.verticalScrollBar().maximum())
        _app.processEvents()
        point = QPoint(30, 10)
        index = v.indexAt(point)
        self.assertEqual((index.row(), index.column()), (0, 0))
        self.assertTrue(v.frozen_cell_rect(index).contains(point))
        v.close()
        v.deleteLater()


class FrozenScrollModeTest(unittest.TestCase):
    """横滚 per-pixel(根治「半截断开列」), 合计带同 px 跟随。单控件下仍保留这两条几何前提。"""

    def test_scroll_modes_are_per_pixel(self):
        g = Grid()
        ppx = QAbstractItemView.ScrollMode.ScrollPerPixel
        self.assertEqual(g.horizontalScrollMode(), ppx)
        self.assertEqual(g.verticalScrollMode(), ppx)
        self.assertEqual(g._footer_view.horizontalScrollMode(), ppx)

    def test_footer_hscroll_tracks_main_in_pixels(self):
        g = Grid()
        g.set_view_mode(ViewMode.COST_CODE)
        g.set_rows(_cc_rows())
        g.horizontalScrollBar().setValue(80)
        self.assertEqual(
            g._footer_view.horizontalScrollBar().value(),
            g.horizontalScrollBar().value(),
        )


def test_frozen_merged_double_click_edits_only_the_subject_origin(qtbot):
    from PyQt6.QtWidgets import QLineEdit

    from costflow.views.grid_columns import GridColumn

    grid = Grid()
    qtbot.addWidget(grid)
    field = "subject_unincurred_remark"
    rows = [GridRow(f"subject-{row}", row, 0, merge_group="subject", shared_columns={field},
                    cells={field: "old" if row == 0 else "", "flow_detail": str(row)}) for row in range(1300)]
    grid.apply_state(rows=rows, matrix_columns=[GridColumn(field, "Pending note", "note", width=180, editable=True),
                                                GridColumn("flow_detail", "Detail", "detail", width=1200)], frozen_count=1)
    grid.resize(560, 250)
    grid.show()
    grid.horizontalScrollBar().setValue(37)
    grid.verticalScrollBar().setValue(800 * grid.rowHeight(0))
    _app.processEvents()
    changes = []
    grid.cellEdited.connect(lambda *args: changes.append(args))
    point = QPoint(30, 40)
    qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
    qtbot.mouseDClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
    qtbot.waitUntil(lambda: any(editor.isVisible() for editor in grid.findChildren(QLineEdit)))
    editor = next(editor for editor in grid.findChildren(QLineEdit) if editor.isVisible())
    assert editor.geometry().intersects(grid.viewport().rect())
    editor.setText("new note")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: bool(changes))
    assert changes == [("subject-0", field, "old", "new note")]
    assert all(row.cells[field] == "" for row in grid.grid_model().rows()[1:])


def test_scrollbar_arrow_clicks_step_both_axes_with_frozen_columns(qtbot):
    from PyQt6.QtWidgets import QStyle, QStyleOptionSlider

    from costflow.views.shell.theme import _scrollbars

    grid = Grid()
    qtbot.addWidget(grid)
    grid.setStyleSheet(_scrollbars())
    grid.set_view_mode(ViewMode.FLOW)
    grid.set_rows([GridRow(f"row-{row}", row, 0, cells={"request_no": str(row)}) for row in range(1300)])
    grid.resize(560, 250)
    grid.set_frozen_count(1)
    grid.show()
    _app.processEvents()
    for bar in (grid.horizontalScrollBar(), grid.verticalScrollBar()):
        assert bar.maximum() > 0
        bar.setValue(0)
        for control, increasing in ((QStyle.SubControl.SC_ScrollBarAddLine, True), (QStyle.SubControl.SC_ScrollBarSubLine, False)):
            before = bar.value()
            option = QStyleOptionSlider()
            option.initFrom(bar)
            option.orientation = bar.orientation()
            option.minimum, option.maximum = bar.minimum(), bar.maximum()
            option.sliderPosition, option.sliderValue = bar.sliderPosition(), bar.value()
            option.singleStep, option.pageStep = bar.singleStep(), bar.pageStep()
            option.upsideDown = bar.invertedAppearance()
            if option.orientation == Qt.Orientation.Horizontal:
                option.state |= QStyle.StateFlag.State_Horizontal
            rect = bar.style().subControlRect(QStyle.ComplexControl.CC_ScrollBar, option, control, bar)
            assert not rect.isEmpty() and bar.rect().contains(rect.center())
            qtbot.mouseClick(bar, Qt.MouseButton.LeftButton, pos=rect.center())
            assert bar.value() > before if increasing else bar.value() < before


if __name__ == "__main__":
    unittest.main()

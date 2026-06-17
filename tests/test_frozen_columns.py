"""大改造III: 冻结列 Excel 化根治。

owner 报障: 科目视角冻结左侧 1 列, 冻结区却显示中间的列(待发生成本/流程详情), 且冻结后
列集/隐藏列被清掉。根因 = ①_sync_frozen_view 里 setColumnHidden(i,False) 反隐藏全部主列;
②冻结按逻辑列 0..n-1 而非「可见列」取, 隐藏/列集后冒出中间列。
修法(Excel 语义): 冻结左侧 N 列 = 前 N 个「可见」列; overlay 只显这几列; 绝不反隐藏主视图;
任何列可见性变化后重 _sync_frozen_view。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import Grid, GridRow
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


def _frozen_visible_keys(g):
    cols = g._model.columns()
    return [cols[i].key for i in range(len(cols)) if not g._frozen_view.isColumnHidden(i)]


class FrozenColumnsTest(unittest.TestCase):
    def setUp(self):
        self.g = Grid()
        self.g.set_view_mode(ViewMode.COST_CODE)
        self.g.set_rows(_cc_rows())
        self.g.apply_column_level(3)  # 列集 3: 隐藏一部分列, 留 ~18 列

    def test_freeze_does_not_unhide_main_columns(self):
        before = _visible_keys(self.g)
        self.g.set_frozen_count(1)
        after = _visible_keys(self.g)
        self.assertEqual(before, after)  # ★旧 bug: 冻结把主视图反隐藏成全部列

    def test_frozen_overlay_is_leftmost_n_visible(self):
        self.g.set_frozen_count(2)
        self.assertEqual(_frozen_visible_keys(self.g), _visible_keys(self.g)[:2])

    def test_no_middle_columns_in_frozen(self):
        self.g.set_frozen_count(1)
        froz = _frozen_visible_keys(self.g)
        self.assertEqual(len(froz), 1)
        self.assertEqual(froz[0], _visible_keys(self.g)[0])  # 最左列, 不是中间列

    def test_frozen_survives_apply_state_refresh(self):
        self.g.set_frozen_count(2)
        self.g.apply_state(rows=_cc_rows(), mode=ViewMode.COST_CODE, frozen_count=2)
        # ★旧 bug: 刷新后 overlay 冒出全部列; 修后仍恰好最左 2 个可见列。
        self.assertEqual(_frozen_visible_keys(self.g), _visible_keys(self.g)[:2])

    def test_freeze_at_current_counts_visible_not_logical(self):
        vis = self.g._visible_logical_columns()
        # 选中第 3 个「可见」列(其逻辑索引可能远大于 2, 因前面有列集隐藏的列)。
        self.g.setCurrentIndex(self.g._model.index(0, vis[2]))
        self.assertEqual(self.g.freeze_at_current(), 3)  # 冻结数 = 可见列计数, 不是逻辑列+1

    def test_freeze_zero_hides_overlay(self):
        self.g.set_frozen_count(2)
        self.g.set_frozen_count(0)
        self.assertTrue(self.g._frozen_view.isHidden())

    # ── owner 报「冻结列错乱」第3次: overlay 列宽 ≠ 主视图列宽 → 主列从冻结区冒出。守住三处自愈。 ──
    def _froz(self):
        return self.g._frozen_logical_columns()

    def test_overlay_widths_match_main_after_main_resize(self):
        self.g.set_frozen_count(2)
        c0 = self._froz()[0]
        self.g.setColumnWidth(c0, 333)  # 改主视图某冻结列宽
        # overlay 该列宽 + 几何宽都要跟上(否则错位)。
        self.assertEqual(self.g._frozen_view.columnWidth(c0), 333)
        geo_w = self.g._frozen_view.geometry().width()
        self.assertEqual(geo_w, sum(self.g.columnWidth(i) for i in self._froz()))

    def test_update_geometry_self_heals_width_drift(self):
        self.g.set_frozen_count(2)
        c0 = self._froz()[0]
        main_w = self.g.columnWidth(c0)
        # 模拟「漏同步」: 直接把 overlay 该列改窄但不让它回写主视图(blockSignals 屏蔽镜像),
        # 制造 overlay 列宽 ≠ 主视图列宽 的错位态。
        self.g._frozen_header.blockSignals(True)
        self.g._frozen_view.setColumnWidth(c0, 12)
        self.g._frozen_header.blockSignals(False)
        self.assertNotEqual(self.g._frozen_view.columnWidth(c0), main_w)  # 确已错位
        self.g._update_frozen_geometry()  # 自愈: 强制 overlay 列宽 = 主视图列宽
        self.assertEqual(self.g._frozen_view.columnWidth(c0), main_w)

    def test_frozen_header_resize_mirrors_to_main(self):
        self.g.set_frozen_count(2)
        c0 = self._froz()[0]
        # 用户拖冻结区(overlay)列分隔线 → 主视图列宽同步, 两边一致。
        self.g._on_frozen_section_resized(c0, self.g.columnWidth(c0), 277)
        self.assertEqual(self.g.columnWidth(c0), 277)
        self.assertEqual(self.g._frozen_view.columnWidth(c0), 277)

    def test_freeze_does_not_zero_main_columns(self):
        """owner「冻结后右边整片空白」根治: 冻结不得把非冻结列宽清零(主视图仍可横向滚动)。

        根因(本批回归): overlay 隐藏非冻结列发 sectionResized(idx,old,0), 镜像回主把主列宽清零。"""
        vis = self.g._visible_logical_columns()
        self.assertGreater(len(vis), 3)
        for i in vis:  # 给所有可见列一个非零宽, 模拟真实数据态
            self.g.setColumnWidth(i, 120)
        before = [self.g.columnWidth(i) for i in vis]
        self.g.set_frozen_count(2)
        after = [self.g.columnWidth(i) for i in vis]
        self.assertEqual(before, after)  # ★非冻结列宽不得被清零
        self.assertTrue(all(self.g.columnWidth(i) > 0 for i in vis[2:]))

    def test_frozen_header_size0_not_mirrored(self):
        # 隐藏非冻结列时 overlay 发 sectionResized(idx,old,0); 该 0 绝不能镜像回主视图。
        self.g.set_frozen_count(2)
        non_froz = self.g._visible_logical_columns()[3]
        self.g.setColumnWidth(non_froz, 99)
        self.g._on_frozen_section_resized(non_froz, 99, 0)  # 模拟隐藏触发的 size=0
        self.assertEqual(self.g.columnWidth(non_froz), 99)  # 主视图列宽不受影响

    # ── owner 2026-06-16「切视角/调列宽/横滚 偶尔错乱, 要 Excel 那样顺滑」: 横滚 z-order 自愈 +
    #    延后核对(布局定型后再摆正), 不再「切完视角第一眼错位」。──
    def test_hscroll_reraises_frozen_overlay(self):
        self.g.set_frozen_count(2)
        self.assertFalse(self.g._frozen_view.isHidden())
        called = []
        self.g._frozen_view.raise_ = lambda: called.append(True)
        self.g._on_hscroll(40)  # 横滚 → 把冻结 overlay 重提到最上(永远盖住主视图最左列)
        self.assertTrue(called)

    def test_hscroll_noop_when_not_frozen(self):
        called = []
        self.g._frozen_view.raise_ = lambda: called.append(True)
        self.g._on_hscroll(40)  # 未冻结 → 不动 overlay
        self.assertFalse(called)

    def test_deferred_reconcile_realigns_after_width_drift(self):
        self.g.set_frozen_count(2)
        c0 = self._froz()[0]
        main_w = self.g.columnWidth(c0)
        # 制造 overlay 列宽 ≠ 主视图(屏蔽镜像) = 切视角/调列宽时序错位的等价态。
        self.g._frozen_header.blockSignals(True)
        self.g._frozen_view.setColumnWidth(c0, 12)
        self.g._frozen_header.blockSignals(False)
        self.assertNotEqual(self.g._frozen_view.columnWidth(c0), main_w)
        self.g._reconcile_frozen_overlays()  # 延后核对落地 → 一次摆正
        self.assertEqual(self.g._frozen_view.columnWidth(c0), main_w)

    def test_schedule_frozen_reconcile_dedupes(self):
        self.g._frozen_reconcile_pending = False
        self.g._schedule_frozen_reconcile()
        self.assertTrue(self.g._frozen_reconcile_pending)  # 排队一次
        self.g._schedule_frozen_reconcile()  # 重复调用不重复排队
        self.assertTrue(self.g._frozen_reconcile_pending)
        self.g._reconcile_frozen_overlays()  # 落地后清标志, 可再排队
        self.assertFalse(self.g._frozen_reconcile_pending)

    # ── 条7: 冻结时合计行也钉住冻结列(否则横滚后合计行错位, owner「合计跑到识别CostCode列下」)。──
    def _set_footer(self):
        from costflow.views.grid import GridRow

        cols = self.g._model.columns()
        vis = self.g._visible_logical_columns()
        self.g.set_footer_row(
            GridRow(
                row_id="__totals__",
                record_id=-1,
                level=0,
                is_group=True,
                cells={cols[vis[0]].key: "合计", cols[vis[1]].key: "1.00"},
            )
        )
        return vis

    def test_frozen_footer_overlay_pins_frozen_columns(self):
        vis = self._set_footer()
        self.g.set_frozen_count(2)
        ffv = self.g._frozen_footer_view
        self.assertFalse(ffv.isHidden())  # 冻结+有合计行 → overlay 显示
        self.assertFalse(ffv.isColumnHidden(vis[0]))  # 只显最左 2 个可见列
        self.assertFalse(ffv.isColumnHidden(vis[1]))
        self.assertTrue(ffv.isColumnHidden(vis[2]))

    def test_frozen_footer_overlay_hidden_when_unfrozen(self):
        self._set_footer()
        self.g.set_frozen_count(2)
        self.g.set_frozen_count(0)  # 取消冻结 → overlay 隐藏
        self.assertTrue(self.g._frozen_footer_view.isHidden())

    def test_frozen_footer_overlay_hidden_without_footer(self):
        self.g.set_frozen_count(2)  # 冻结但没有合计行 → overlay 不显
        self.assertTrue(self.g._frozen_footer_view.isHidden())


class FrozenScrollModeTest(unittest.TestCase):
    """冻结列「空的断开列」根治(owner 2026-06-18): 横滚必须 per-pixel。

    旧默认 ScrollPerItem(整列跳) → 横滚/切视角后某列正好半压在冻结 overlay 右缘下 → 露出半截
    「空的断开列」、分组带糊白。改 per-pixel(与纵向、与 Qt 官方冻结列范式一致)主内容平滑滑动,
    overlay 右缘永远接续完整列。合计带横滚按主视图 px 跟随, 故也必须 per-pixel。
    """

    def test_scroll_modes_are_per_pixel(self):
        from PyQt6.QtWidgets import QAbstractItemView

        g = Grid()
        ppx = QAbstractItemView.ScrollMode.ScrollPerPixel
        self.assertEqual(g.horizontalScrollMode(), ppx)  # ★主视图横滚 per-pixel(根治断开列)
        self.assertEqual(g.verticalScrollMode(), ppx)
        self.assertEqual(g._footer_view.horizontalScrollMode(), ppx)  # 合计带同 px 跟随

    def test_footer_hscroll_tracks_main_in_pixels(self):
        g = Grid()
        g.set_view_mode(ViewMode.COST_CODE)
        g.set_rows(_cc_rows())
        g.horizontalScrollBar().setValue(80)
        # 同为 px → 合计带横滚值 == 主视图(不会被当 item 过滚错位)。
        self.assertEqual(g._footer_view.horizontalScrollBar().value(), 80)

    def test_frozen_overlay_vheader_default_matches_main(self):
        # 防御性: 冻结 overlay 纵向表头默认行高与主视图一致(22), 杜绝未显式定高的行漂移。
        g = Grid()
        self.assertEqual(g._frozen_view.verticalHeader().defaultSectionSize(), 22)


if __name__ == "__main__":
    unittest.main()

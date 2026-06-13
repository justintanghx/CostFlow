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


if __name__ == "__main__":
    unittest.main()

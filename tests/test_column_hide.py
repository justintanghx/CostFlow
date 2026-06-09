"""动态成本大改造 M8: 一键隐藏非关键列(流程/科目) — 列隐藏 + 全部切换逻辑(需求11)。"""

import unittest

from costflow.views.grid_columns import ViewMode, visible_columns


def _stub_window():
    from costflow.app.main_window import MainWindow

    w = MainWindow.__new__(MainWindow)
    w._v2_hidden_keys = set()
    w._v2_view_mode = ViewMode.FLOW
    w._v2_refresh_grid = lambda *a, **k: None
    w._v2_remember_hidden_keys_for_mode = lambda *a, **k: None
    w._v2_persist_hidden_keys = lambda *a, **k: None
    return w


class ColumnHideTest(unittest.TestCase):
    def test_set_grid_column_hidden_toggles(self):
        w = _stub_window()
        w._v2_set_grid_column_hidden("flow_type", True)
        self.assertIn("flow_type", w._v2_hidden_keys)
        w._v2_set_grid_column_hidden("flow_type", False)
        self.assertNotIn("flow_type", w._v2_hidden_keys)

    def test_toggle_all_hides_then_shows_keeping_first(self):
        w = _stub_window()
        keys = [c.key for c in visible_columns(ViewMode.FLOW, hidden_keys=set())]
        first, hideable = keys[0], keys[1:]
        self.assertTrue(hideable)  # 流程视角列数 > 1
        w._v2_toggle_all_columns_hidden(ViewMode.FLOW)
        self.assertTrue(all(k in w._v2_hidden_keys for k in hideable))  # 隐藏全部(除首列)
        self.assertNotIn(first, w._v2_hidden_keys)  # 首列保留, 不会整表空
        w._v2_toggle_all_columns_hidden(ViewMode.FLOW)
        self.assertFalse(any(k in w._v2_hidden_keys for k in hideable))  # 再点一下全部显示


if __name__ == "__main__":
    unittest.main()

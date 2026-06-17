"""UI 重构 Part1 · Phase6 —— 成本汇总顶部「指标卡条」。

验证: ①MetricCardStrip.set_cards 重建卡片 ②_v2_update_metric_strip 从 footer 口径取数(去 $/逗号)、
项目数=非分组行、仅成本汇总显示其余视角隐藏。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode
from costflow.views.shell.metric_cards import MetricCardStrip

_app = QApplication.instance() or QApplication([])


class MetricCardStripTest(unittest.TestCase):
    def test_set_cards_rebuilds(self):
        strip = MetricCardStrip()
        strip.set_cards([("A", "1", "#107C41"), ("B", "2", "#2F6FED")])
        self.assertEqual(len(strip._cards), 2)
        strip.set_cards([("X", "9", "#000000")])  # 重建覆盖
        self.assertEqual(len(strip._cards), 1)
        self.assertEqual(strip._cards[0].val.text(), "9")


def _footer():
    f = GridRow(row_id="__footer__", record_id=-1, level=0)
    f.cells.update(
        {
            "summary_budget_amount": "$1,000,000.00",
            "summary_dynamic_cost": "$900,000",
            "summary_incurred_cost": "600000",
            "summary_pending_cost": "$300,000.00",
            "summary_paid_amount": "$450,000",
        }
    )
    return f


def test_metric_strip_from_footer(loaded_window):
    w = loaded_window
    w._v2_view_mode = ViewMode.COST_SUMMARY
    rows = [GridRow(row_id=f"r{i}", record_id=-1, level=0) for i in range(3)]
    w._v2_update_metric_strip(rows, _footer())
    strip = w._v2_metric_strip
    assert strip is not None
    assert not strip.isHidden()  # 成本汇总 → 显示
    assert len(strip._cards) == 6
    assert strip._cards[0].val.text() == "3"  # 项目数 = 非分组行数
    assert "1,000,000" in strip._cards[1].val.text()  # 预算合计 解析 $/逗号
    assert "900,000" in strip._cards[2].val.text()  # 动态成本


def test_metric_strip_hidden_for_other_views(loaded_window):
    w = loaded_window
    w._v2_view_mode = ViewMode.FLOW
    w._v2_update_metric_strip([], None)
    assert w._v2_metric_strip.isHidden()  # 非成本汇总 → 隐藏


if __name__ == "__main__":
    unittest.main()

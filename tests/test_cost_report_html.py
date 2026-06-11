"""大改造III D-M1c: 成本报告 HTML 渲染(基础单快照版)。"""

import unittest

from costflow.services.cost_report_html import render_snapshot_summary_html
from costflow.services.cost_snapshot import build_cost_snapshot


def _snap():
    amounts = {
        "06-11-0010": {
            "budget": 100.0,
            "incurred": 60.0,
            "dynamic": 100.0,
            "has_budget": True,
            "desc": "钢筋",
        },
        "33-70-0000": {
            "budget": 50.0,
            "incurred": 70.0,
            "dynamic": 70.0,
            "has_budget": True,
            "desc": "电气",
        },
    }
    return build_cost_snapshot(
        "P1", "560 Madrone", amounts, author="alice@x.com", budget_version_id="V3"
    )


class RenderSnapshotHtmlTest(unittest.TestCase):
    def test_contains_header_totals_and_codes(self):
        html = render_snapshot_summary_html(_snap())
        self.assertIn("560 Madrone", html)
        self.assertIn("alice@x.com", html)
        self.assertIn("06-11-0010", html)
        self.assertIn("电气", html)
        # 合计动态 = 100+70 = 170
        self.assertIn("170.00", html)

    def test_overrun_warning_shown(self):
        html = render_snapshot_summary_html(_snap())
        # 33-70-0000 动态70 > 预算50 → 预警节出现
        self.assertIn("成本预警", html)
        self.assertIn("超支", html)
        self.assertIn("20.00", html)  # 超支额

    def test_no_overrun_clean_message(self):
        amounts = {"A": {"budget": 100.0, "dynamic": 80.0, "has_budget": True, "desc": "a"}}
        html = render_snapshot_summary_html(build_cost_snapshot("P", "x", amounts))
        self.assertIn("无科目超预算", html)
        self.assertNotIn("成本预警", html)

    def test_empty_snapshot_safe(self):
        html = render_snapshot_summary_html({})
        self.assertIn("成本报告", html)  # 不崩, 出空报告


if __name__ == "__main__":
    unittest.main()

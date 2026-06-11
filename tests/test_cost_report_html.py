"""大改造III D-M1c/D-M2d: 成本报告 HTML 渲染(基础单快照版 + 完整企业版式)。"""

import unittest

from costflow.services.cost_report_html import (
    render_dynamic_report_html,
    render_snapshot_summary_html,
)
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


def _proj(name, amounts, *, previous=None, history=None):
    return {
        "snapshot": build_cost_snapshot("P-" + name, name, amounts, author="bob@x.com"),
        "previous": previous,
        "history": history or [],
        "desc_by_l1": {"06-00-0000": "框架"},
    }


class RenderDynamicReportTest(unittest.TestCase):
    def _amounts(self):
        return {
            "06-11-0010": {
                "budget": 100.0,
                "incurred": 0.0,
                "dynamic": 130.0,
                "has_budget": True,
                "desc": "Framing Labor",
            },
            "33-70-0000": {
                "budget": 50.0,
                "incurred": 90.0,
                "dynamic": 90.0,
                "has_budget": True,
                "desc": "Electrical",
            },
        }

    def test_single_project_sections(self):
        report = {
            "title": "成本报告",
            "generated_by": "bob@x.com",
            "generated_at": "2024-06-11 14:30",
            "projects": [_proj("560 Madrone", self._amounts())],
        }
        html = render_dynamic_report_html(report)
        self.assertIn("560 Madrone", html)
        self.assertIn("bob@x.com", html)  # 编制人
        for section in [
            "项目信息",
            "成本总览",
            "动态成本 vs 预算",
            "上期对比",
            "成本预警",
            "关键明细",
            "历次拍照趋势",
        ]:
            self.assertIn(section, html)
        # 06-11(labor 130>100) + 33-70(90>50) 均超支 → 预警节
        self.assertIn("超预算", html)
        # 单项目不出多项目汇总
        self.assertNotIn("多项目汇总", html)

    def test_first_snapshot_no_previous_note(self):
        report = {"projects": [_proj("X", self._amounts(), previous=None)]}
        html = render_dynamic_report_html(report)
        self.assertIn("首次拍照", html)

    def test_previous_comparison(self):
        prev = build_cost_snapshot(
            "P-X",
            "X",
            {"06-11-0010": {"budget": 100.0, "dynamic": 100.0, "has_budget": True, "desc": "L"}},
        )
        report = {"projects": [_proj("X", self._amounts(), previous=prev)]}
        html = render_dynamic_report_html(report)
        self.assertIn("本次拍照", html)
        self.assertIn("上次拍照", html)

    def test_multi_project_summary(self):
        report = {
            "projects": [
                _proj("A", self._amounts()),
                _proj(
                    "B",
                    {
                        "06-11-0010": {
                            "budget": 200.0,
                            "dynamic": 150.0,
                            "has_budget": True,
                            "desc": "L",
                        }
                    },
                ),
            ]
        }
        html = render_dynamic_report_html(report)
        self.assertIn("多项目汇总", html)
        self.assertIn("项目报告 · A", html)
        self.assertIn("项目报告 · B", html)

    def test_empty_projects_safe(self):
        html = render_dynamic_report_html({"projects": []})
        self.assertIn("没有可生成报告的项目", html)


if __name__ == "__main__":
    unittest.main()

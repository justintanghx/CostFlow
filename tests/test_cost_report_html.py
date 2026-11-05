"""大改造III D-M1c/D-M2d: 成本报告 HTML 渲染(基础单快照版 + 完整企业版式)。"""

import unittest

import pytest

from costflow.services.cost_report_html import (
    render_dynamic_report_html,
    render_post_eval_html,
    render_snapshot_summary_html,
)
from costflow.services.cost_snapshot import build_cost_snapshot
from costflow.services.i18n import set_language


@pytest.fixture(autouse=True)
def _explicit_chinese_report_labels():
    from costflow.services.i18n import current_language

    previous = current_language()
    set_language("zh")
    try:
        yield
    finally:
        set_language(previous)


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
        # 合计动态 = 科目视角口径: 总已发生(60+70=130) + max(0, 总预算150 − 130) = 150(非各码动态之和170)。
        self.assertIn("150.00", html)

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

    def test_cost_code_is_combined_or_raw_yellow_when_unmatched(self):
        snap = _snap()
        html = render_snapshot_summary_html(
            snap,
            combined_by_code={"06-11-0010": "06-11-0010 Framing Labor"},
        )
        self.assertIn("06-11-0010 Framing Labor", html)
        self.assertIn("background:#FFF59D", html)
        self.assertIn("33-70-0000", html)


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
            "report_snapshot_meta": {
                "report_id": "report-1",
                "snapshot_version": "report_snapshot:abc",
            },
            "projects": [_proj("560 Madrone", self._amounts())],
        }
        html = render_dynamic_report_html(report)
        self.assertIn("560 Madrone", html)
        self.assertIn("bob@x.com", html)  # 编制人
        self.assertNotIn("report_snapshot:abc", html)
        self.assertIn("report-1", html)
        # 条20: 原「二预算」+「三动态对比」合并为一节 → 四节(项目信息/预算与动态对比/上期对比/预警)。
        for section in [
            "一、项目信息",
            "二、预算与动态成本对比",
            "三、与上期动态成本对比",
            "四、成本预警",
        ]:
            self.assertIn(section, html)
        # 合并节内容: 项目动态仍保留；费用类别只显示预算+已发生。
        self.assertIn("预算执行比例", html)
        self.assertIn("费用类别", html)
        self.assertIn("预算占比", html)  # 条20: 合并表的预算占比列
        self.assertIn("已发生占比", html)
        self.assertNotIn("动态占比", html)
        self.assertIn("费用类别没有分配依据，待发生、动态成本、超支和结余不可用。", html)
        self.assertIn("差异原因", html)
        self.assertIn("建面单方", html)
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


class RenderPostEvalTest(unittest.TestCase):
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

    def test_settlement_and_comment(self):
        proj = _proj("560 Madrone", self._amounts())
        proj["history"] = [
            {"captured_at": "1700000100", "total_dynamic": 200.0, "total_budget": 150.0},
            {"captured_at": "1700000200", "total_dynamic": 220.0, "total_budget": 150.0},
        ]
        html = render_post_eval_html({"generated_by": "bob@x.com", "projects": [proj]})
        self.assertIn("成本后评估", html)
        # 条21: 原「二预算」+「三动态对比(决算)」合并为一节 + 逐一二三级明细 + 总结分析。
        self.assertIn("一、项目信息", html)
        self.assertIn("二、预算与动态成本对比（决算）", html)
        self.assertIn("决算", html)
        self.assertIn("一/二/三级", html)  # 三级明细表表头
        self.assertIn("总结分析", html)
        self.assertIn("评估总结", html)
        # 总动态220>预算150 → 超支; 总结含超支
        self.assertIn("超支", html)
        # 历次2次 → 演变趋势文字(从200上升到220)
        self.assertIn("上升", html)

    def test_post_eval_empty_safe(self):
        html = render_post_eval_html({"projects": []})
        self.assertIn("没有可评估的项目", html)


class FeeCategoryTableTest(unittest.TestCase):
    def test_zero_total_shows_dash_not_fake_100pct(self):
        # 复核修: 全 0 金额时, 合计占比应「—」与各行一致, 不再硬编码 100%(自相矛盾)。
        from costflow.services.cost_report_html import _combined_fee_category_table

        html = _combined_fee_category_table(
            {"人工费": 0.0, "材料费": 0.0, "分包商费用": 0.0, "其他费用": 0.0},
            {"人工费": 0.0, "材料费": 0.0, "分包商费用": 0.0, "其他费用": 0.0},
        )
        self.assertNotIn("100.0%", html)
        self.assertIn("—", html)
        self.assertIn("已发生", html)
        self.assertNotIn("动态占比", html)
        self.assertIn("费用类别没有分配依据，待发生、动态成本、超支和结余不可用。", html)

    def test_nonzero_total_shows_100pct(self):
        from costflow.services.cost_report_html import _combined_fee_category_table

        # 条20/21: 预算列 60/40 → 人工占比 60% + 预算合计 100%。
        html = _combined_fee_category_table({"人工费": 60.0, "材料费": 40.0}, {})
        self.assertIn("100.0%", html)  # 预算 total>0 → 合计 100%
        self.assertIn("60.0%", html)  # 人工 60/100


class CostReportBatch2FixTest(unittest.TestCase):
    """修复批·条9: 费用类别饼图区分预算/已发生 + 后评估表修复。"""

    def test_fee_category_pies_are_budget_and_incurred(self):
        import costflow.services.cost_report_html as H

        titles = []
        orig = H.pie_png
        H.pie_png = lambda cat, title="费用类别构成", **kwargs: titles.append(title) or ""
        try:
            H._pies_side_by_side({"人工费": 100.0}, {"人工费": 80.0})
        finally:
            H.pie_png = orig
        self.assertIn("预算构成", titles)
        self.assertIn("已发生构成", titles)
        self.assertNotIn("动态成本构成", titles)

    def test_hierarchy_table_hides_both_empty_rows(self):
        from costflow.services.cost_report_html import _hierarchy_table

        snap = {
            "codes": [
                {"code": "06-11-0010", "budget": 100.0, "dynamic": 130.0, "desc": "KeepMe"},
                {"code": "07-24-0000", "budget": 0.0, "dynamic": 0.0, "desc": "DropMe"},
            ]
        }
        html = _hierarchy_table(snap, {}, 0.0)
        self.assertIn("KeepMe", html)
        self.assertNotIn("DropMe", html)  # 预算、动态都空 → 隐藏

    def test_hierarchy_table_has_summary_row(self):
        from costflow.services.cost_report_html import _hierarchy_table

        snap = {
            "codes": [
                {
                    "code": "06-11-0010",
                    "budget": 100.0,
                    "incurred": 130.0,
                    "dynamic": 130.0,
                    "desc": "L",
                }
            ]
        }
        html = _hierarchy_table(snap, {}, 0.0)
        self.assertIn("合计", html)
        self.assertIn("130.00", html)  # L1 总动态求和进合计行

    def test_l1_detail_table_has_summary_row(self):
        from costflow.services.cost_report_html import _l1_detail_table

        snap = {
            "codes": [
                {
                    "code": "06-11-0010",
                    "budget": 100.0,
                    "incurred": 130.0,
                    "dynamic": 130.0,
                    "desc": "L",
                }
            ]
        }
        html = _l1_detail_table(snap, {}, 0.0)
        self.assertIn("合计", html)


def test_snapshot_summary_supports_explicit_english_language():
    set_language("zh")
    try:
        html = render_snapshot_summary_html(_snap(), language="en")
    finally:
        set_language("zh")
    for text in (
        "Cost Report",
        "Snapshot Author",
        "Budget Version",
        "Project Total",
        "Subject Details",
    ):
        assert text in html
    assert "电气" in html


def test_dynamic_report_supports_explicit_english_language():
    set_language("zh")
    try:
        project = _proj(
            "项目A",
            {
                "06-11-0010": {
                    "budget": 100.0,
                    "dynamic": 130.0,
                    "has_budget": True,
                    "desc": "电气",
                }
            },
        )
        project["desc_by_l1"] = {"06-00-0000": "电气"}
        report = {
            "generated_by": "bob@x.com",
            "generated_at": "2024-06-11 14:30",
            "projects": [project],
        }
        html = render_dynamic_report_html(report, language="en")
    finally:
        set_language("zh")
    for text in (
        "Project Info",
        "Budget vs Dynamic Cost",
        "Compare with Previous Snapshot",
        "Cost Warning",
        "Prepared By",
        "Generated At",
    ):
        assert text in html
    assert "项目A" in html
    assert "电气" in html


def test_post_eval_supports_explicit_english_language():
    set_language("zh")
    try:
        proj = _proj(
            "项目B",
            {
                "06-11-0010": {
                    "budget": 100.0,
                    "dynamic": 130.0,
                    "has_budget": True,
                    "desc": "钢筋",
                }
            },
        )
        proj["history"] = [
            {"captured_at": "1700000100", "total_dynamic": 120.0, "total_budget": 100.0},
            {"captured_at": "1700000200", "total_dynamic": 130.0, "total_budget": 100.0},
        ]
        html = render_post_eval_html(
            {"generated_by": "bob@x.com", "projects": [proj]},
            language="en",
        )
    finally:
        set_language("zh")
    for text in (
        "Cost Post-Evaluation",
        "Project Info",
        "Budget vs Dynamic Cost (Final)",
        "Evaluation Summary",
        "Prepared By",
        "Generated At",
    ):
        assert text in html
    assert "项目B" in html
    assert "钢筋" in html


if __name__ == "__main__":
    unittest.main()

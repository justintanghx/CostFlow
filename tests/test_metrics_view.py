"""大改造III C2e: 指标分析三视角的列/行构建(建面矩阵 + 基准矩阵 + 合同竖表)。"""

import unittest

from costflow.services.indicator_views import (
    area_unit_rates_for_project,
    contract_unit_rates,
)
from costflow.views.metrics_view import (
    G_FIXED,
    build_benchmark_matrix,
    build_building_matrix,
    build_contract_table,
)


class BuildingMatrixTest(unittest.TestCase):
    def setUp(self):
        amounts_p1 = {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "钢筋"}}
        amounts_p2 = {"01-11-0010": {"budget": 200000.0, "dynamic": 180000.0, "desc": "钢筋"}}
        self.per_project = {
            "P1": area_unit_rates_for_project(
                amounts_p1, {"building_area": 2000, "living_area": 1800}
            ),
            "P2": area_unit_rates_for_project(
                amounts_p2, {"building_area": 1000, "living_area": 900}
            ),
        }

    def test_columns_and_groups(self):
        t = build_building_matrix(self.per_project, ["P1", "P2"], {"P1": "麦德龙", "P2": "云杉"})
        # 2 固定列 + 每项目 6 列 × 2 = 14
        self.assertEqual(len(t.columns), 2 + 6 * 2)
        self.assertEqual(t.columns[0].key, "mx_code")
        self.assertEqual(t.group_labels[G_FIXED], "")
        self.assertEqual(t.group_labels["mx_p::P1"], "麦德龙")
        self.assertEqual(t.group_labels["mx_p::P2"], "云杉")

    def test_row_values(self):
        t = build_building_matrix(self.per_project, ["P1", "P2"])
        self.assertEqual(len(t.rows), 2)  # 1 数据行 + 条7 合计行
        cells = t.rows[0].cells
        self.assertEqual(cells["mx_code"], "01-11-0010")
        self.assertEqual(cells["mx_desc"], "钢筋")
        self.assertEqual(cells["P1::budget"], "400,000.00")
        self.assertEqual(cells["P1::budget_per_building"], "200.00")  # 400000/2000
        self.assertEqual(cells["P2::budget_per_building"], "200.00")  # 200000/1000
        self.assertEqual(cells["P1::dynamic_per_building"], "180.00")  # 360000/2000
        # 条7: 合计行只合计绝对金额(预算/动态), 单方不合计。
        total = t.rows[-1]
        self.assertEqual(total.row_id, "__metric_total__")
        self.assertEqual(total.cells["P1::budget"], "400,000.00")  # 单行求和=本身
        self.assertNotIn("P1::budget_per_building", total.cells)  # 单方不进合计

    def test_hierarchy_footer_uses_l1_scope_once(self):
        per_project = {
            "P1": area_unit_rates_for_project(
                {
                    "01-00-0000": {"budget": 2000.0, "dynamic": 2100.0},
                    "01-10-0000": {"budget": 2000.0, "dynamic": 2000.0},
                    "01-10-0010": {"budget": 2000.0, "dynamic": 2000.0},
                },
                {"building_area": 1000.0, "living_area": 800.0},
            )
        }

        table = build_building_matrix(
            per_project,
            ["P1"],
            code_list=[
                ("01-00-0000", 1),
                ("01-10-0000", 2),
                ("01-10-0010", 3),
            ],
        )

        total = table.rows[-1]
        self.assertEqual(total.cells["P1::budget"], "2,000.00")
        self.assertEqual(total.cells["P1::dynamic"], "2,100.00")

    def test_code_column_shows_combined_keeps_bare_in_raw(self):
        # item6: 建面/基准矩阵 Code 列显 combined(与科目视角一致); 裸码留 raw_cells 供编辑/定位。
        combined = {"01-11-0010": "01-11-0010 Rebar"}
        tb = build_building_matrix(self.per_project, ["P1"], combined_by_code=combined)
        self.assertEqual(tb.rows[0].cells["mx_code"], "01-11-0010 Rebar")
        self.assertEqual(tb.rows[0].raw_cells["cost_code"], "01-11-0010")
        self.assertNotIn("mx_code", tb.rows[0].cell_backgrounds)
        amounts = {"P1": {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0}}}
        areas = {"P1": {"建筑面积": 2000.0}}
        tk = build_benchmark_matrix(amounts, areas, ["P1"], combined_by_code=combined)
        self.assertEqual(tk.rows[0].cells["mx_code"], "01-11-0010 Rebar")
        self.assertEqual(tk.rows[0].raw_cells["cost_code"], "01-11-0010")
        self.assertNotIn("mx_code", tk.rows[0].cell_backgrounds)

    def test_missing_english_description_keeps_raw_code_and_marks_yellow(self):
        from costflow import ui_colors

        building = build_building_matrix(self.per_project, ["P1"], combined_by_code={})
        self.assertEqual(building.rows[0].cells["mx_code"], "01-11-0010")
        self.assertEqual(
            building.rows[0].cell_backgrounds["mx_code"],
            ui_colors.RECOGNITION_UNMATCHED,
        )

        amounts = {"P1": self.per_project["P1"]}
        benchmark = build_benchmark_matrix(
            amounts,
            {"P1": {"building_area": 2000}},
            ["P1"],
            combined_by_code={},
        )
        self.assertEqual(
            benchmark.rows[0].cell_backgrounds["mx_code"],
            ui_colors.RECOGNITION_UNMATCHED,
        )

    def test_empty_project_group_hidden(self):
        # item#11: 全空(预算+动态都 0)的项目组自动隐藏, 不出该项目列。
        from costflow.services.indicator_views import area_unit_rates_for_project

        per_project = dict(self.per_project)
        per_project["P3"] = area_unit_rates_for_project(
            {"01-11-0010": {"budget": 0.0, "dynamic": 0.0, "desc": "钢筋"}},
            {"building_area": 500},
        )
        t = build_building_matrix(per_project, ["P1", "P2", "P3"], {"P3": "空项目"})
        # P3 全空 → 不出列组; 仍是 2 固定 + 6×2。
        self.assertEqual(len(t.columns), 2 + 6 * 2)
        self.assertNotIn("mx_p::P3", t.group_labels)
        self.assertIn("mx_p::P1", t.group_labels)

    def test_all_empty_falls_back_to_show_all(self):
        # 全部项目都空 → 退回显示所有(避免只剩固定列、看不出项目)。
        from costflow.services.indicator_views import area_unit_rates_for_project

        empty = {
            pid: area_unit_rates_for_project(
                {"01-11-0010": {"budget": 0.0, "dynamic": 0.0}}, {"building_area": 100}
            )
            for pid in ("P1", "P2")
        }
        t = build_building_matrix(empty, ["P1", "P2"])
        self.assertIn("mx_p::P1", t.group_labels)
        self.assertIn("mx_p::P2", t.group_labels)

    def test_full_code_list_and_level_coloring(self):
        # owner req④: 给 code_list(科目释义全表) → 一行一码含无数据码; 行底色按级别(科目视角同口径)。
        from costflow.cost_code import LEVEL_BG

        code_list = [("01-00-0000", 1), ("01-11-0000", 2), ("01-11-0010", 3), ("99-99-9999", 3)]
        t = build_building_matrix(self.per_project, ["P1"], code_list=code_list)
        data = [r for r in t.rows if r.row_id != "__metric_total__"]  # 条7: 排除合计行
        codes = [r.cells["mx_code"] for r in data]
        self.assertEqual(codes, ["01-00-0000", "01-11-0000", "01-11-0010", "99-99-9999"])
        by_code = {r.cells["mx_code"]: r for r in data}
        self.assertEqual(by_code["01-00-0000"].background, LEVEL_BG[1])  # L1 深蓝
        self.assertEqual(by_code["01-11-0010"].background, LEVEL_BG[3])  # L3 浅
        # 无数据的码也出行(单方列空), 不丢。
        self.assertEqual(by_code["99-99-9999"].cells["P1::budget"], "")

    def test_metrics_groups_stay_keyed_by_hidden_project_uid(self):
        per_project = {
            "project-uid": area_unit_rates_for_project(
                {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "閽㈢瓔"}},
                {"building_area": 2000, "living_area": 1800},
            )
        }
        t = build_building_matrix(
            per_project,
            ["project-uid"],
            {"project-uid": "100 Main St"},
        )
        self.assertIn("mx_p::project-uid", t.group_labels)
        self.assertNotIn("mx_p::S0999", t.group_labels)
        self.assertTrue(any(col.group_id == "mx_p::project-uid" for col in t.columns))


class BenchmarkMatrixTest(unittest.TestCase):
    def test_per_row_benchmark_and_division(self):
        amounts = {
            "P1": {
                "01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "钢筋"},
                "07-00-0000": {"budget": 80000.0, "dynamic": 80000.0, "desc": "外墙"},
            }
        }
        areas = {"P1": {"building_area": 2000, "exterior_wall_area": 4000}}
        # 逐码不同基准: 钢筋用建筑面积, 外墙用外墙面积。
        bench = {"01-11-0010": "建筑面积", "07-00-0000": "外墙面积"}
        t = build_benchmark_matrix(amounts, areas, ["P1"], benchmark_by_code=bench)
        # 固定 3 列(含基准指标) + 每项目 5 列
        self.assertEqual(len(t.columns), 3 + 5)
        self.assertEqual(t.columns[2].key, "mx_benchmark")
        by_code = {r.cells["mx_code"]: r.cells for r in t.rows}
        self.assertEqual(by_code["01-11-0010"]["mx_benchmark"], "建筑面积")
        self.assertEqual(by_code["01-11-0010"]["P1::qty"], "2,000.00")
        self.assertEqual(by_code["01-11-0010"]["P1::budget_per_benchmark"], "200.00")  # 400000/2000
        self.assertEqual(by_code["07-00-0000"]["mx_benchmark"], "外墙面积")
        self.assertEqual(by_code["07-00-0000"]["P1::qty"], "4,000.00")
        self.assertEqual(by_code["07-00-0000"]["P1::budget_per_benchmark"], "20.00")  # 80000/4000

    def test_default_benchmark_when_unset(self):
        amounts = {"P1": {"01-11-0010": {"budget": 100000.0, "dynamic": 0.0, "desc": "x"}}}
        areas = {"P1": {"building_area": 1000}}
        t = build_benchmark_matrix(amounts, areas, ["P1"], default_benchmark="建筑面积")
        self.assertEqual(t.rows[0].cells["mx_benchmark"], "建筑面积")
        self.assertEqual(t.rows[0].cells["P1::budget_per_benchmark"], "100.00")
        self.assertIn("mx_benchmark", t.rows[0].editable_override)


class MeasureToggleKeysTest(unittest.TestCase):
    """owner 2026-06-12 验收答复②: 预算/动态/全部 列切换 —— visible_measure_keys 纯函数。"""

    def test_building_budget_dynamic_all(self):
        from costflow.views.metrics_view import visible_measure_keys

        t = build_building_matrix(
            {"P1": {"01-11-0010": {"budget": 1, "dynamic": 1}}},
            ["P1"],
            code_list=[("01-11-0010", 3)],
        )
        cols = t.columns
        self.assertEqual(visible_measure_keys(cols, "all"), {c.key for c in cols})  # 全部=所有列
        budget = visible_measure_keys(cols, "budget")
        self.assertEqual(
            budget,
            {
                "mx_code",
                "mx_desc",
                "P1::budget",
                "P1::budget_per_building",
                "P1::budget_per_living",
            },
        )
        dynamic = visible_measure_keys(cols, "dynamic")
        self.assertEqual(
            dynamic,
            {
                "mx_code",
                "mx_desc",
                "P1::dynamic",
                "P1::dynamic_per_building",
                "P1::dynamic_per_living",
            },
        )

    def test_benchmark_qty_always_shown(self):
        from costflow.views.metrics_view import visible_measure_keys

        t = build_benchmark_matrix(
            {"P1": {"01-11-0010": {"budget": 1, "dynamic": 1}}},
            {"P1": {"building_area": 100}},
            ["P1"],
            code_list=[("01-11-0010", 3)],
        )
        cols = t.columns
        budget = visible_measure_keys(cols, "budget")
        # 固定 3 列(含基准指标) + 基准工程量(恒显) + 2 预算列。
        self.assertEqual(
            budget,
            {
                "mx_code",
                "mx_desc",
                "mx_benchmark",
                "P1::qty",
                "P1::budget",
                "P1::budget_per_benchmark",
            },
        )
        dynamic = visible_measure_keys(cols, "dynamic")
        self.assertIn("P1::qty", dynamic)  # 基准工程量预算/动态都要
        self.assertIn("P1::dynamic", dynamic)
        self.assertIn("P1::dynamic_per_benchmark", dynamic)
        self.assertNotIn("P1::budget", dynamic)


class ContractTableTest(unittest.TestCase):
    def test_14_columns_and_row_mapping(self):
        contracts = [
            {
                "id": "C1",
                "name": "框架合同",
                "vendor_name": "甲方",
                "signed_date": "2024-03-01",
                "remark": "首期",
                "amount": 400000.0,
                "fallback_project_id": "P1",
                "lines": [{"code": "01-11-0010", "amount": 400000.0, "project_id": "P1"}],
            }
        ]
        rates = contract_unit_rates(
            contracts,
            {"P1": {"building_area": 2000, "living_area": 1800}},
            {"P1": "麦德龙"},
            {"01-11-0010": "钢筋"},
        )
        t = build_contract_table(rates)
        self.assertEqual(len(t.columns), 15)
        self.assertEqual(len(t.rows), 2)  # 1 数据行 + 条7 合计行
        self.assertEqual(t.rows[-1].row_id, "__metric_total__")
        self.assertEqual(t.rows[-1].cells["mc_amount"], "400,000.00")  # 只合计合同拆分金额
        self.assertNotIn("mc_per_building", t.rows[-1].cells)  # 单方不进合计
        row = t.rows[0]
        self.assertEqual(row.cells["mc_seq"], "1")
        self.assertEqual(row.cells["mc_scope"], "框架合同")
        self.assertEqual(row.cells["mc_code"], "01-11-0010")
        from costflow import ui_colors

        self.assertEqual(
            row.cell_backgrounds["mc_code"],
            ui_colors.RECOGNITION_UNMATCHED,
        )
        self.assertEqual(row.cells["mc_amount"], "400,000.00")
        self.assertEqual(row.cells["mc_per_building"], "200.00")
        self.assertEqual(row.cells["mc_project"], "麦德龙")
        self.assertEqual(row.cells["mc_remark"], "首期")
        # 备注/指标名称可编辑, 行携合同/项目 id 供回写。
        self.assertIn("mc_remark", row.editable_override)
        self.assertIn("mc_benchmark", row.editable_override)
        self.assertEqual(row.raw_cells["contract_id"], "C1")
        self.assertEqual(row.raw_cells["project_id"], "P1")


if __name__ == "__main__":
    unittest.main()

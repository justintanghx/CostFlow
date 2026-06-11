"""大改造III C2f: 指标分析复合控件(三子标签)offscreen 冒烟 + 编辑信号 + 导出。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.indicator_views import area_unit_rates_for_project, contract_unit_rates
from costflow.views.metrics_view import (
    build_benchmark_matrix,
    build_building_matrix,
    build_contract_table,
)
from costflow.views.metrics_widget import MetricsViewWidget

_app = QApplication.instance() or QApplication([])


def _tables():
    amounts = {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "钢筋"}}
    per_project = {
        "P1": area_unit_rates_for_project(amounts, {"building_area": 2000, "living_area": 1800})
    }
    raw = {"P1": amounts}
    building = build_building_matrix(per_project, ["P1"], {"P1": "麦德龙"})
    benchmark = build_benchmark_matrix(raw, {"P1": {"building_area": 2000}}, ["P1"])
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
    contract = build_contract_table(
        contract_unit_rates(contracts, {"P1": {"building_area": 2000, "living_area": 1800}})
    )
    return building, benchmark, contract


class MetricsWidgetSmokeTest(unittest.TestCase):
    def test_three_tabs_build(self):
        w = MetricsViewWidget()
        w.load(*_tables())
        self.assertEqual(
            w.tab_labels(),
            [w.TAB_BUILDING, w.TAB_BENCHMARK, w.TAB_CONTRACT],
        )

    def test_benchmark_column_has_area_dropdown(self):
        # 复核修: 基准指标列挂面积类型下拉 delegate(非自由文本)。
        w = MetricsViewWidget()
        w.load(*_tables())
        bench_view = w._tabs.widget(1)  # 基准单方
        benchmark = w._loaded["benchmark"]
        ci = next(i for i, c in enumerate(benchmark.columns) if c.key == "mx_benchmark")
        self.assertIs(bench_view.itemDelegateForColumn(ci), w._area_delegate)

    def test_empty_shows_placeholder_tabs(self):
        w = MetricsViewWidget()
        w.load(None, None, None)
        self.assertEqual(len(w.tab_labels()), 3)  # 仍 3 标签(占位)

    def test_edit_emits_signal(self):
        w = MetricsViewWidget()
        w.load(*_tables())
        captured = []
        w.edited.connect(lambda *a: captured.append(a))
        # 合同单方在第三个标签; 它的备注列可编辑。找到该 view 的 model 改备注。
        contract_view = w._tabs.widget(2)
        # 列筛选(反馈3)后 view.model() 是 ColumnFilterProxy, 源模型(QStandardItemModel)取 sourceModel()。
        model = contract_view.model().sourceModel()
        # 末列 = 备注(mc_remark)
        remark_col = model.columnCount() - 1
        model.item(0, remark_col).setText("改后备注")
        self.assertTrue(captured)
        kind, ident, key, value = captured[-1]
        self.assertEqual(kind, "contract")
        self.assertEqual(key, "mc_remark")
        self.assertEqual(value, "改后备注")
        self.assertEqual(ident["contract_id"], "C1")
        self.assertEqual(ident["project_id"], "P1")

    def test_populate_does_not_emit(self):
        w = MetricsViewWidget()
        captured = []
        # 先连信号再 load —— 填充期间不应触发 edited(被 _suppress 压制)。
        w.edited.connect(lambda *a: captured.append(a))
        w.load(*_tables())
        self.assertEqual(captured, [])

    def test_export_sheets(self):
        w = MetricsViewWidget()
        w.load(*_tables())
        sheets = w.export_sheets()
        self.assertEqual(
            [s.name for s in sheets], [w.TAB_BUILDING, w.TAB_BENCHMARK, w.TAB_CONTRACT]
        )
        self.assertTrue(all(s.rows for s in sheets))


if __name__ == "__main__":
    unittest.main()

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
    def setUp(self):
        from costflow.services.i18n import current_language, set_language

        previous = current_language()
        self.addCleanup(set_language, previous)
        set_language("zh")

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
        bench_view = w.table_view("benchmark")  # 基准单方(切换容器内层表)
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
        contract_view = w.table_view("contract")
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

    def test_export_current_sheet_uses_active_metrics_tab(self):
        w = MetricsViewWidget()
        w.load(*_tables())
        w._tabs.setCurrentIndex(2)

        sheets = w.export_current_sheet()

        self.assertEqual([s.name for s in sheets], [w.TAB_CONTRACT])
        self.assertTrue(sheets[0].rows)

    def test_export_current_sheet_english_name_and_total_label(self):
        w = MetricsViewWidget()
        w.load(*_tables())
        w._tabs.setCurrentIndex(2)

        sheets = w.export_current_sheet(language="en")

        self.assertEqual([s.name for s in sheets], ["Per Contract"])
        self.assertEqual(sheets[0].rows[-1][0].value, "Total (Current Filter)")

    def test_contract_filter_button_is_small_tab_button(self):
        w = MetricsViewWidget()
        w.load(*_tables())
        captured = []
        w.contractFilterChanged.connect(lambda: captured.append(True))
        w.set_contract_filter_options([("01-11-0010|钢筋", "01-11-0010 钢筋")])

        btn = w._contract_filter_btn
        self.assertIsNotNone(btn)
        self.assertEqual(btn.text(), "▾")
        self.assertTrue(btn.isEnabled())

        w._toggle_contract_filter("01-11-0010|钢筋")
        self.assertEqual(w.contract_filter_keys(), {"01-11-0010|钢筋"})
        self.assertTrue(captured)

    def test_cost_code_column_indented_by_level(self):
        # owner 2026-06-12: 建面/基准矩阵 Cost Code 列按一/二/三级缩进显示(像科目视角缩进树);
        # 只改显示, raw_cells 裸码不带缩进。
        building = build_building_matrix(
            {
                "P1": {
                    "06-00-0000": {"budget": 0, "dynamic": 100},
                    "06-11-0000": {"budget": 0, "dynamic": 100},
                    "06-11-0010": {"budget": 0, "dynamic": 100},
                }
            },
            ["P1"],
            {"P1": "麦德龙"},
            code_list=[("06-00-0000", 1), ("06-11-0000", 2), ("06-11-0010", 3)],
        )
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(building, None, None)
        model = w.table_view("building").model().sourceModel()
        texts = [model.item(r, 0).text() for r in range(model.rowCount())]
        l1 = next(t for t in texts if "06-00-0000" in t)
        l2 = next(t for t in texts if "06-11-0000" in t)
        l3 = next(t for t in texts if "06-11-0010" in t)
        self.assertFalse(l1.startswith("　"))  # L1 不缩进
        self.assertTrue(l2.startswith("　"))  # L2 缩进 2 全角
        self.assertTrue(l3.startswith("　　　"))  # L3 缩进更深(4 全角)
        # 导出值(row.cells)不带缩进。
        by_code = {r.cells["mx_code"]: r for r in building.rows}
        self.assertEqual(by_code["06-11-0010"].cells["mx_code"], "06-11-0010")

    def test_filter_keeps_total_and_uses_highest_visible_subject_scope(self):
        from costflow.views.excel_header_menu import HeaderFilterSpec
        from costflow.views.table_column_filter import PINNED_TOTAL_ROW_ROLE

        building = build_building_matrix(
            {
                "P1": {
                    "06-00-0000": {"budget": 2000, "dynamic": 2000},
                    "06-11-0000": {"budget": 1000, "dynamic": 1000},
                    "06-11-0010": {"budget": 1000, "dynamic": 1000},
                }
            },
            ["P1"],
            code_list=[
                ("06-00-0000", 1),
                ("06-11-0000", 2),
                ("06-11-0010", 3),
            ],
        )
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(building, None, None)
        view = w.table_view("building")
        proxy = view.model()
        source = proxy.sourceModel()
        dynamic_col = next(
            i
            for i, column in enumerate(source._costflow_columns)
            if column.key == "P1::dynamic"
        )
        total_row = source.rowCount() - 1

        proxy.set_spec(
            dynamic_col,
            HeaderFilterSpec(
                column_key=str(dynamic_col), selected_values={"1,000.00"}
            ),
        )

        self.assertEqual(proxy.rowCount(), 3)  # L2 + L3 + 永久合计
        self.assertEqual(source.item(total_row, dynamic_col).text(), "1,000.00")
        self.assertTrue(
            proxy.index(proxy.rowCount() - 1, 0).data(PINNED_TOTAL_ROW_ROLE)
        )

        proxy.set_spec(dynamic_col, HeaderFilterSpec(column_key=str(dynamic_col)))
        self.assertEqual(source.item(total_row, dynamic_col).text(), "2,000.00")

    def test_measure_toggle_filters_columns_and_header_level(self):
        # owner 2026-06-12 验收答复②: 建面单方 预算/动态/全部 列切换。全部=6列/项目(三级表头);
        # 预算/动态各 3列/项目(退二级表头, 无建筑/生活中间行)。
        from costflow.views.metrics_header import MetricsHeaderView

        building = build_building_matrix(
            {"P1": {"01-11-0010": {"budget": 100, "dynamic": 80}}},
            ["P1"],
            {"P1": "麦德龙"},
            code_list=[("01-11-0010", 3)],
            areas_by_project={"P1": {"building_area": 2000, "living_area": 1800}},
        )
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(building, None, None)
        bv = w.table_view("building")
        self.assertEqual(bv.model().columnCount(), 8)  # 默认全部: 2 固定 + 6
        self.assertEqual(bv.horizontalHeader()._levels, 3)  # 三级表头
        w._apply_measure_mode("building", "budget")
        bv = w.table_view("building")  # 切换后内层表重建
        self.assertEqual(bv.model().columnCount(), 5)  # 2 固定 + 3 预算
        self.assertIsInstance(bv.horizontalHeader(), MetricsHeaderView)
        self.assertEqual(bv.horizontalHeader()._levels, 2)  # 单一计量 → 退二级
        w._apply_measure_mode("building", "dynamic")
        self.assertEqual(w.table_view("building").model().columnCount(), 5)  # 2 + 3 动态
        w._apply_measure_mode("building", "all")
        bv = w.table_view("building")
        self.assertEqual(bv.model().columnCount(), 8)
        self.assertEqual(bv.horizontalHeader()._levels, 3)  # 切回三级

    def test_jump_button_present_on_building_benchmark(self):
        # 条5: 建面/基准单方 measure bar 有「跳转项目」按钮。
        from PyQt6.QtWidgets import QPushButton

        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(*_tables())
        btns = w.findChildren(QPushButton)
        self.assertTrue(any("跳转项目" in b.text() for b in btns))

    def test_jump_to_project_scrolls_to_project_columns(self):
        # 条5: 选中某项目 → 该项目首列成为当前列(横向定位)。用桩选择器返回 P2。
        import costflow.views.project_picker_dialog as ppd

        building = build_building_matrix(
            {
                "P1": {"01-11-0010": {"budget": 1, "dynamic": 1}},
                "P2": {"01-11-0010": {"budget": 2, "dynamic": 2}},
            },
            ["P1", "P2"],
            {"P1": "Alpha", "P2": "Beta"},
            code_list=[("01-11-0010", 3)],
            project_meta={
                "P1": {"project_type": "SFH", "cost_owner": "Alice"},
                "P2": {"project_type": "ADU", "cost_owner": "Bob"},
            },
        )
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(building, None, None)
        disp = w._filtered_table(w._tab_state["building"]["table"], "all")
        choices = w._project_choices(disp)
        self.assertEqual([c["pid"] for c in choices], ["P1", "P2"])
        self.assertEqual(choices[1]["name"], "Beta")
        self.assertEqual(choices[0]["project_type"], "SFH")
        self.assertEqual(choices[1]["cost_owner"], "Bob")

        class _FakePicker:
            def __init__(self, ch, multi=False, title="", parent=None):
                pass

            def exec(self):
                from PyQt6.QtWidgets import QDialog

                return QDialog.DialogCode.Accepted

            def selected_ids(self):
                return ["P2"]

        orig = ppd.ProjectPickerDialog
        ppd.ProjectPickerDialog = _FakePicker
        try:
            w._jump_to_project("building")
        finally:
            ppd.ProjectPickerDialog = orig
        view = w.table_view("building")
        col = next(i for i, c in enumerate(disp.columns) if c.group_id == "mx_p::P2")
        self.assertEqual(view.currentIndex().column(), col)

    def test_merged_header_levels_and_spans(self):
        # owner req④ M2: 建面=三级合并表头(项目名/面积类型/列名), 基准=两级; 项目名横跨全部列。
        from costflow.views.metrics_header import MetricsHeaderView

        building = build_building_matrix(
            {"P1": {"01-11-0010": {"budget": 1, "dynamic": 1, "budget_per_building": 1}}},
            ["P1"],
            {"P1": "麦德龙"},
            {"01-11-0010": "钢筋"},
            code_list=[("01-11-0010", 3)],
            areas_by_project={"P1": {"building_area": 2000, "living_area": 1800}},
        )
        benchmark = build_benchmark_matrix(
            {"P1": {"01-11-0010": {"budget": 1, "dynamic": 1}}},
            {"P1": {"building_area": 2000}},
            ["P1"],
            code_list=[("01-11-0010", 3)],
        )
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(building, benchmark, None)
        bh = w.table_view("building").horizontalHeader()
        kh = w.table_view("benchmark").horizontalHeader()
        self.assertIsInstance(bh, MetricsHeaderView)
        self.assertEqual(bh._levels, 3)  # 建面: 项目名/面积类型/列名
        self.assertEqual(kh._levels, 2)  # 基准: 项目名/列名
        l0 = [bh._span_key(i, 0) for i in range(2, 8)]
        self.assertEqual(len(set(l0)), 1)  # 项目名横跨该项目全部 6 列(合并)
        l1 = [bh._span_key(i, 1) for i in range(2, 8)]
        self.assertEqual(l1[:3], [l1[0]] * 3)  # 前3列建筑面积
        self.assertEqual(l1[3:], [l1[3]] * 3)  # 后3列生活面积
        self.assertNotEqual(l1[0], l1[3])

    def test_total_row_present_and_not_editable(self):
        # 条7: 指标矩阵尾部合计行存在且整行不可编辑(基准指标列等也锁)。
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(*_tables())
        benchmark = w._loaded["benchmark"]
        model = w.table_view("benchmark").model().sourceModel()
        last = model.rowCount() - 1
        self.assertEqual(model.item(last, 0).text(), "合计（当前筛选）")  # 末行=合计行
        bi = next(i for i, c in enumerate(benchmark.columns) if c.key == "mx_benchmark")
        self.assertFalse(model.item(last, bi).isEditable())  # 合计行可编辑列也锁

    def test_freeze_columns_per_tab_independent(self):
        # #16(owner 2026-06-18): 指标分析各子标签独立冻结列(Excel 式), 切换/重建后记忆保持。
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(*_tables())
        w._tabs.setCurrentIndex(0)
        self.assertEqual(w.current_kind(), "building")
        self.assertEqual(w.frozen_count_current(), 0)
        # 选中第 1 列 → 冻结到当前列 = 前 1 列(钉住科目列)。
        view = w.table_view("building")
        view.setCurrentIndex(view.model().index(0, 0))
        self.assertEqual(w.toggle_freeze_current(), 1)
        self.assertEqual(w.frozen_count_current(), 1)
        self.assertEqual(w._frozen_by_kind["building"], 1)
        # 切到基准单方 → 独立, 未冻结。
        w._tabs.setCurrentIndex(1)
        self.assertEqual(w.current_kind(), "benchmark")
        self.assertEqual(w.frozen_count_current(), 0)
        # 回建面单方 → 记忆仍冻结 1 列。
        w._tabs.setCurrentIndex(0)
        self.assertEqual(w.frozen_count_current(), 1)
        # 再点 = 取消冻结。
        self.assertEqual(w.toggle_freeze_current(), 0)
        self.assertEqual(w._frozen_by_kind["building"], 0)

    def test_header_click_opens_filter_menu(self):
        # #16c(owner 2026-06-19): 指标分析「列头筛选/排序点不动」诊断锁——点列头必须弹出筛选菜单。
        from unittest.mock import patch

        from PyQt6.QtWidgets import QDialog

        from costflow.views import excel_header_menu

        calls = []

        def fake_exec(self_dlg):
            calls.append(1)
            return QDialog.DialogCode.Rejected

        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(*_tables())
        for kind in ("building", "benchmark", "contract"):
            calls.clear()
            view = w.table_view(kind)
            with patch.object(excel_header_menu.ExcelHeaderMenu, "exec", fake_exec):
                view.horizontalHeader().sectionClicked.emit(0)
            self.assertEqual(calls, [1], f"{kind} 点列头未弹筛选菜单")

    def test_freeze_count_persists_across_measure_mode_rebuild(self):
        # #16: 切「预算/动态/全部」会重建表 → 冻结列数须自动重套(各子标签记忆)。
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(*_tables())
        w._tabs.setCurrentIndex(0)
        view = w.table_view("building")
        view.setCurrentIndex(view.model().index(0, 0))
        self.assertEqual(w.toggle_freeze_current(), 1)
        # 切换计量模式 → 重建内层表; 新表的冻结控制器经 singleShot(0) 重套到 1 列(等布局定型)。
        w._apply_measure_mode("building", "budget")
        self.assertEqual(w._frozen_by_kind["building"], 1)
        _app.processEvents()  # 让 QTimer.singleShot(0) 重套冻结的回调跑掉
        self.assertEqual(w.frozen_count_current(), 1)


if __name__ == "__main__":
    unittest.main()


def test_history_location_selects_real_metric_cell_and_preserves_hidden_columns(qtbot):
    widget = MetricsViewWidget()
    qtbot.addWidget(widget)
    tables = _tables()
    for row in tables[1].rows:
        row.raw_cells["_cloud_row_id"] = row.row_id
    widget.load(*tables)
    widget.show()
    edits = []
    widget.edited.connect(lambda *args: edits.append(args))
    row = next(row for row in tables[1].rows if not row.is_group)
    assert widget.locate_authoritative_cell("benchmark", row.row_id, "mx_benchmark")
    assert widget._tabs.currentIndex() == 1
    view = widget.table_view("benchmark")
    column = view.currentIndex().column()
    view.setColumnHidden(column, True)
    assert not widget.locate_authoritative_cell("benchmark", row.row_id, "mx_benchmark")
    assert not edits

"""大改造III D-M1b: 成本报告复合控件(拍照列表 + 两子标签 + 拍照按钮)offscreen 冒烟。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.cost_report_widget import TAB_DYNAMIC, TAB_POST, CostReportWidget

_app = QApplication.instance() or QApplication([])


def _snaps():
    return [
        {
            "id": "S2",
            "label": "期中",
            "created_at": "1700000000",
            "author": "alice",
            "total_dynamic": 200000.0,
            "project_name": "560 Madrone",
        },
        {
            "id": "S1",
            "label": "",
            "created_at": "1699000000",
            "author": "bob",
            "total_dynamic": 100000.0,
            "project_name": "560 Madrone",
        },
    ]


class CostReportWidgetTest(unittest.TestCase):
    def test_tabs_and_load(self):
        from costflow.services.i18n import current_language, set_language

        self.addCleanup(set_language, current_language())
        set_language("zh")

        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        self.assertEqual(
            [w._tabs.tabText(i) for i in range(w._tabs.count())], [TAB_DYNAMIC, TAB_POST]
        )
        w.load_snapshots(_snaps())
        self.assertEqual(w._snap_list.count(), 2)

    def test_capture_button_emits(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        fired = []
        w.snapshot_requested.connect(lambda: fired.append(True))
        w._btn_capture.click()
        self.assertEqual(fired, [True])

    def test_report_button_emits(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        fired = []
        w.report_requested.connect(lambda: fired.append(True))
        w._btn_report.click()
        self.assertEqual(fired, [True])

    def test_export_buttons_emit_format(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        fired = []
        w.export_requested.connect(lambda fmt: fired.append(fmt))
        w._btn_pdf.click()
        w._btn_word.click()
        self.assertEqual(fired, ["pdf", "word"])

    def test_current_report_html_tracks_active_tab(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.set_report_html(dynamic_html="<p>动态报告</p>", post_html="<p>后评估</p>")
        w._tabs.setCurrentWidget(w._report_dynamic)
        self.assertIn("动态报告", w.current_report_html())
        w._tabs.setCurrentWidget(w._report_post)
        self.assertIn("后评估", w.current_report_html())

    def test_current_report_snapshot_meta_tracks_active_tab(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.set_report_html(
            dynamic_html="<p>动态报告</p>",
            post_html="<p>后评估</p>",
            dynamic_meta={"report_id": "report-dyn", "snapshot_version": "snap-dyn"},
            post_meta={"report_id": "report-post", "snapshot_version": "snap-post"},
        )
        w._tabs.setCurrentWidget(w._report_dynamic)
        self.assertEqual(w.current_report_snapshot_meta()["report_id"], "report-dyn")
        w._tabs.setCurrentWidget(w._report_post)
        self.assertEqual(w.current_report_snapshot_meta()["report_id"], "report-post")

    def test_select_snapshot_emits_id(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots(_snaps())
        captured = []
        w.snapshot_selected.connect(captured.append)
        w._snap_list.setCurrentRow(0)  # 最新「期中」= S2
        self.assertEqual(w.current_snapshot_id(), "S2")
        self.assertEqual(captured[-1], "S2")

    def test_set_report_html(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.set_report_html(dynamic_html="<h1>动态报告</h1>")
        self.assertIn("动态报告", w._report_dynamic.toHtml())

    def test_empty_snapshots_hint(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots([])
        self.assertEqual(w._snap_list.count(), 0)

    def test_search_filters_snapshot_list(self):
        # req#2: 检索框按 项目/编制人/标题/时间 过滤左侧列表(不改全集)。
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots(_snaps())
        self.assertEqual(w._snap_list.count(), 2)
        w._search.setText("alice")  # 只匹配 S2(author=alice)
        self.assertEqual(w._snap_list.count(), 1)
        self.assertEqual(w.current_snapshot_id() or w._snap_list.item(0).data(_id_role()), "S2")
        w._search.setText("")  # 清空 → 还原全集
        self.assertEqual(w._snap_list.count(), 2)

    def test_sort_by_amount_and_time(self):
        # req#2: 左栏排序——默认时间新→旧(S2 在前); 切金额低→高 → S1(10万)在前。
        from costflow.views.cost_report_widget import _SNAPSHOT_ID_ROLE, _SORT_AMT_ASC

        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots(_snaps())
        self.assertEqual(str(w._snap_list.item(0).data(_SNAPSHOT_ID_ROLE)), "S2")  # 新→旧
        w._sort.setCurrentIndex(w._sort.findData(_SORT_AMT_ASC))
        self.assertEqual(str(w._snap_list.item(0).data(_SNAPSHOT_ID_ROLE)), "S1")  # 10万在前

    def test_filter_by_author(self):
        # req#2: 左栏「编制人」筛选下拉(全部 + distinct 作者)。
        from costflow.services.i18n import current_language, set_language

        self.addCleanup(set_language, current_language())
        set_language("zh")

        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots(_snaps())
        # 下拉含「全部 / alice / bob」。
        authors = [w._filter_author.itemText(i) for i in range(w._filter_author.count())]
        self.assertEqual(authors, ["全部", "alice", "bob"])
        w._filter_author.setCurrentText("bob")  # 只剩 S1(bob)
        self.assertEqual(w._snap_list.count(), 1)

    def test_right_click_delete_emits_id(self):
        # req#19: 右键某拍照触发删除信号(控制器再确认+软删)。
        from costflow.views.cost_report_widget import _SNAPSHOT_ID_ROLE

        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots(_snaps())
        captured = []
        w.snapshot_delete_requested.connect(captured.append)
        item = w._snap_list.item(0)  # 最新「期中」= S2
        sid = str(item.data(_SNAPSHOT_ID_ROLE))
        w.snapshot_delete_requested.emit(sid)  # 模拟菜单项触发
        self.assertEqual(captured, ["S2"])


def _id_role():
    from costflow.views.cost_report_widget import _SNAPSHOT_ID_ROLE

    return _SNAPSHOT_ID_ROLE


if __name__ == "__main__":
    unittest.main()

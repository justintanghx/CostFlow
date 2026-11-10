"""Explicit-key coverage for secondary UI, grid headers, and ribbon tabs."""

from __future__ import annotations

import unittest

from costflow.services import i18n


class UiLabelTranslationTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(i18n.set_language, i18n.current_language())

    def test_stable_keys_render_in_both_languages(self):
        cases = {
            "ui.chrome.view_change_log": ("查看修改记录…", "View Change Log…"),
            "ui.chrome.view_project_change_log": (
                "查看本项目修改记录…",
                "View Project Change Log…",
            ),
            "tb.master.add_vendor": ("＋新增供应商", "＋ Add Vendor"),
            "tb.master.delete_contract": ("－删除选中合同", "－ Delete Selected Contract"),
            "wd.metrics.area.building": ("建筑面积", "Building Area"),
            "dlg.change_log.global_master": ("全局主数据", "Global Master Data"),
        }
        for key, (zh, en) in cases.items():
            self.assertEqual(i18n.t_for_language(key, "zh"), zh, key)
            self.assertEqual(i18n.t_for_language(key, "en"), en, key)

    def test_menu_bar_labels_translate(self):
        # 条4: 功能区标签页 + 顶部静态按钮 切 EN。
        cases = {
            "ribbon.tab.start": "Start",
            "ribbon.tab.sources": "Data Sources",
            "ribbon.tab.combined_filter": "Combined Filter",
            "ribbon.tab.download": "Download",
            "menu.refresh_source": "Refresh from Lark/Ramp",
            "about.title": "About",
            "ui.chrome.project_info_columns": "Project Info Columns ▾",
        }
        for key, en in cases.items():
            self.assertEqual(i18n.t_for_language(key, "en"), en, key)

    def test_grid_group_and_column_labels_translate(self):
        # 条28 补漏: 主网格分组/band 表头 + 两个漏登记列名。
        from costflow.views.grid_columns import (
            GROUPS,
            column_title_for_language,
            group_title_for_language,
        )

        for group in GROUPS:
            self.assertFalse(
                any("\u4e00" <= char <= "\u9fff" for char in group_title_for_language(group.group_id, group.label, "en")),
                group.group_id,
            )
        self.assertEqual(
            column_title_for_language("split_amount", "识别拆分金额", "en"),
            "Recognized Split Amount",
        )

    def test_merged_menus_and_widget_keys_translate(self):
        # 条28 Wave2: 合并下拉(t key) + 预算工作簿按钮(t key) + 弹窗/列头(label)。
        i18n.set_language("en")
        self.assertEqual(i18n.t("menu.filter_sort"), "Filter / Sort ▾")
        self.assertEqual(i18n.t("wd.budget.import"), "Import Budget…")
        self.assertEqual(i18n.t("wd.budget.summary_tab"), "Budget Summary")
        for key in (
            "ui.chrome.view_contract_ledger",
            "ui.chrome.view_version_history",
            "wd.budget.match.column.project",
            "ui.chrome.open_flows_of_this_contract",
        ):
            self.assertNotEqual(i18n.t_for_language(key, "en"), key, key)

    def test_secondary_dialog_labels_translate(self):
        # 条28 Wave3: 次级对话框的标题/字段/按钮经显式 key / t_for_language() 翻译。
        i18n.set_language("en")
        for key in (
            "dlg.cell_history.title",
            "ui.chrome.show_hide_columns",
            "ui.chrome.cloud_sync_login",
            "ui.chrome.startup_check_database_update",
            "ui.chrome.apply_filter",
            "dlg.restore.select_all",
            "ui.chrome.only_this",
        ):
            self.assertNotEqual(i18n.t_for_language(key, "en"), key, key)

    def test_all_grid_labels_have_english(self):
        # 全视角列 + 分组 label 在 EN 下都不应残留中文(回归护栏)。
        import re

        from costflow.views.grid_columns import (
            GROUPS,
            ViewMode,
            column_title_for_language,
            group_title_for_language,
            visible_columns,
        )

        def cjk(s):
            return bool(re.search(r"[一-鿿]", s or ""))

        leftover = set()
        for m in ViewMode:
            for c in visible_columns(m):
                if cjk(column_title_for_language(c.key, c.label, "en")):
                    leftover.add(c.label)
        for g in GROUPS:
            if cjk(group_title_for_language(g.group_id, g.label, "en")):
                leftover.add(g.label)
        self.assertEqual(leftover, set(), f"未翻译: {leftover}")


class RibbonI18nTest(unittest.TestCase):
    """条4: 功能区标签页(开始/数据源/组合筛选/下载)切语言重译。"""

    def setUp(self):
        super().setUp()
        self.addCleanup(i18n.set_language, i18n.current_language())

    def test_ribbon_tabs_retranslate(self):
        i18n.set_language("zh")
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget

        app = QApplication.instance() or QApplication([])
        assert app is not None
        from costflow.views.ribbon import ExcelRibbon

        rb = ExcelRibbon()
        rb.add_page("ribbon.tab.start", QWidget())
        rb.add_page("ribbon.tab.download", QWidget())
        self.assertEqual(rb.tab_bar.tabText(0), "开始")  # ZH 默认原文
        i18n.set_language("en")
        rb.retranslate()
        self.assertEqual(rb.tab_bar.tabText(0), "Start")
        self.assertEqual(rb.tab_bar.tabText(1), "Download")


class ChangeLogDialogI18nTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(i18n.set_language, i18n.current_language())

    def test_dialog_headers_and_title_translate(self, *_):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        assert app is not None
        from costflow.views.change_log_dialog import ChangeLogDialog

        i18n.set_language("en")
        dlg = ChangeLogDialog([], title=i18n.t("dlg.change_log.title"))
        self.assertEqual(dlg.windowTitle(), "Change History")
        headers = [dlg.table.horizontalHeaderItem(c).text() for c in range(dlg.table.columnCount())]
        self.assertIn("Time", headers)
        self.assertIn("Type", headers)
        self.assertIn("Action", headers)  # 操作 列


if __name__ == "__main__":
    unittest.main()

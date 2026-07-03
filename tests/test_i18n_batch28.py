"""条28 本批新增 UI 文字的中英翻译(修改记录弹窗 / 主数据按钮 / 新右键 / 指标面积列)。

机制: 硬编码中文经 i18n.label() 反查英文(EN 界面转, ZH 原样)。这些词条登记在
i18n_strings.UI_LABELS。本测试守住新词条翻得出 + ZH 原样 + 弹窗表头随语言。
"""

from __future__ import annotations

import unittest

from costflow.services import i18n


class UiLabelTranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("zh")  # 隔离: 复位全局语言, 不影响其它用例

    def test_new_labels_translate_to_english(self):
        i18n.set_language("en")
        cases = {
            "查看修改记录…": "View Change Log…",
            "查看本项目修改记录…": "View Project Change Log…",
            "＋新增供应商": "＋ Add Vendor",
            "－删除选中合同": "－ Delete Selected Contract",
            "导入工人名单…": "Import Worker Roster…",
            "建筑面积": "Building Area",
            "主屋+ADU建筑面积求和": "Main House + ADU Building Area Sum",
            "主屋建筑面积求和": "Main House Building Area Sum",
            "ADU建筑面积求和": "ADU Building Area Sum",
            "生活面积求和": "Living Area Sum",
            "恢复": "Restore",
            "全局主数据": "Global Master Data",
        }
        for zh, en in cases.items():
            self.assertEqual(i18n.label(zh), en, zh)

    def test_labels_passthrough_in_chinese(self):
        i18n.set_language("zh")
        self.assertEqual(i18n.label("查看修改记录…"), "查看修改记录…")
        self.assertEqual(i18n.label("建筑面积"), "建筑面积")

    def test_menu_bar_labels_translate(self):
        # 条4: 功能区标签页 + 顶部静态按钮 切 EN。
        i18n.set_language("en")
        cases = {
            "开始": "Start",
            "数据源": "Data Source",
            "组合筛选": "Combined Filter",
            "下载": "Download",
            "从 Lark/Ramp 更新数据源": "Refresh Data from Lark/Ramp",
            "软件信息": "About",
            "项目信息列 ▾": "Project Info Columns ▾",
        }
        for zh, en in cases.items():
            self.assertEqual(i18n.label(zh), en, zh)

    def test_grid_group_and_column_labels_translate(self):
        # 条28 补漏: 主网格分组/band 表头 + 两个漏登记列名。
        i18n.set_language("en")
        for zh in ("科目代码栏", "合同台账", "工人名单", "费用类别", "映射/超支"):
            self.assertNotEqual(i18n.label(zh), zh, zh)
        self.assertEqual(i18n.label("流程拆分金额"), "Flow Split Amount")

    def test_merged_menus_and_widget_keys_translate(self):
        # 条28 Wave2: 合并下拉(t key) + 预算工作簿按钮(t key) + 弹窗/列头(label)。
        i18n.set_language("en")
        self.assertEqual(i18n.t("menu.filter_sort"), "Filter / Sort ▾")
        self.assertEqual(i18n.t("menu.save_backup"), "Save / Backup ▾")
        self.assertEqual(i18n.t("wd.budget.import"), "Import Budget…")
        self.assertEqual(i18n.t("wd.budget.summary_tab"), "Budget Summary")
        for zh in ("查看合同台账", "户型", "查看版本历史…", "匹配项目", "打开该合同涉及流程…"):
            self.assertNotEqual(i18n.label(zh), zh, zh)

    def test_secondary_dialog_labels_translate(self):
        # 条28 Wave3: ~10 个次级对话框的标题/字段/按钮经 label() 翻译。
        i18n.set_language("en")
        for zh in (
            "单元格历史",
            "列显示 / 隐藏",
            "云端同步登录",
            "启动检查 — 数据库更新",
            "本地 AI 设置（Ollama）",
            "配置「列」级别显示的列",
            "确认项目预算匹配",
            "导入文件格式说明",
            "生成报告 — 选择分析版本",
            "筛选完成",
            "全选",
            "仅选此项",
        ):
            self.assertNotEqual(i18n.label(zh), zh, zh)

    def test_all_grid_labels_have_english(self):
        # 全视角列 + 分组 label 在 EN 下都不应残留中文(回归护栏)。
        import re

        from costflow.views.grid_columns import GROUPS, ViewMode, visible_columns

        i18n.set_language("en")

        def cjk(s):
            return bool(re.search(r"[一-鿿]", s or ""))

        leftover = set()
        for m in ViewMode:
            for c in visible_columns(m):
                if cjk(c.label) and i18n.label(c.label) == c.label:
                    leftover.add(c.label)
        for g in GROUPS:
            if cjk(g.label) and i18n.label(g.label) == g.label:
                leftover.add(g.label)
        self.assertEqual(leftover, set(), f"未翻译: {leftover}")


class RibbonI18nTest(unittest.TestCase):
    """条4: 功能区标签页(开始/数据源/组合筛选/下载)切语言重译。"""

    def tearDown(self):
        i18n.set_language("zh")

    def test_ribbon_tabs_retranslate(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget

        app = QApplication.instance() or QApplication([])
        assert app is not None
        from costflow.views.ribbon import ExcelRibbon

        rb = ExcelRibbon()
        rb.add_page("开始", QWidget())
        rb.add_page("下载", QWidget())
        self.assertEqual(rb.tab_bar.tabText(0), "开始")  # ZH 默认原文
        i18n.set_language("en")
        rb.retranslate()
        self.assertEqual(rb.tab_bar.tabText(0), "Start")
        self.assertEqual(rb.tab_bar.tabText(1), "Download")


class ChangeLogDialogI18nTest(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("zh")

    def test_dialog_headers_and_title_translate(self, *_):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        assert app is not None
        from costflow.views.change_log_dialog import ChangeLogDialog

        i18n.set_language("en")
        dlg = ChangeLogDialog([], title="修改记录")
        self.assertEqual(dlg.windowTitle(), "Change Log")
        headers = [dlg.table.horizontalHeaderItem(c).text() for c in range(dlg.table.columnCount())]
        self.assertIn("Time", headers)
        self.assertIn("Type", headers)
        self.assertIn("Action", headers)  # 操作 列


if __name__ == "__main__":
    unittest.main()

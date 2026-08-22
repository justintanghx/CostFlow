"""大改造III 第三验收批 Step 1b: 预算「手动汇总行」标志(schema v22)。

owner Q2 锁定口径:
  * 汇总行 = 导入时**自动检测**(``summary_row_manual=0``) → Total 行下面的明细行也计入逐码预算
    与合计(现状, 850 默认);
  * 用户在单表右键**手动指定**某行为汇总/Total 行(``summary_row_manual=1``) → Total 行下面的明细
    **不计入**, 科目视角预算(明细+合计)只统计该汇总行**及以上**。

落地三处:
  1. schema v22: ``cloud_project_budget_versions.summary_row_manual``(守卫式 ALTER, 旧库默认 0);
  2. ``BudgetSheetModel.set_summary_row`` 是用户手动操作 → 置 manual=1(再点同行清除→0); 持久化经
     ``update_current(summary_row_manual=...)``;
  3. ``_v2_load_project_budgets_by_code``: manual=1 时跳过 ``row_index > summary_row_index`` 的行。
合计行(footer)另由 ``_v2_budget_grand_total`` 锚定 ``budget_amount``(= 汇总行金额, 手动时即手动汇总行
金额, 由 ``summary_amount`` 计算并在每次改汇总行时持久化), 故自动随手动汇总行变化。
"""

import os
import tempfile
import unittest

from costflow.views.presenter import _code_budget_own


class BudgetFooterPresentationTest(unittest.TestCase):
    def test_footer_labels_source_and_authoritative_totals_without_concatenation(self):
        from costflow.services.i18n import current_language, set_language
        from costflow.views.budget_sheet import _budget_footer_text

        previous = current_language()
        try:
            set_language("zh")
            self.assertEqual(
                _budget_footer_text(1630774.02, 1630774.02),
                "源表总计 1,630,774.02 | 权威预算（明细重算）1,630,774.02",
            )
            self.assertIn(
                "源表总计与明细重算不一致",
                _budget_footer_text(1630774.02, 1600000.0),
            )
        finally:
            set_language(previous)


class SchemaAndDaoManualFlagTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        from costflow.db import open_db

        self.db = open_db(self.db_path)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def _columns(self):
        return [
            r["name"] for r in self.db.fetchall("PRAGMA table_info(cloud_project_budget_versions)")
        ]

    def _sample_version(self, vid="v1", manual=None):
        v = {
            "version_id": vid,
            "summary_row_index": 3,
            "snapshot": {"values": [["Cost Code", "预算金额"]]},
            "column_label_map": {"0": "cost_code", "1": "budget"},
            "recognized": {},
        }
        if manual is not None:
            v["summary_row_manual"] = manual
        return v

    def test_column_exists_on_fresh_db(self):
        self.assertIn("summary_row_manual", self._columns())

    def test_apply_v22_is_idempotent(self):
        # 守卫式 ALTER: 再次调用不报错、列仍在(模拟每次开库重跑)。
        self.db._apply_v22()
        self.db._apply_v22()
        self.assertIn("summary_row_manual", self._columns())

    def test_add_version_defaults_manual_to_zero(self):
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(self.db)
        dao.add_version("local", "P1", self._sample_version())  # 不传 manual
        cur = dao.current_for_project("local", "P1")
        self.assertEqual(int(cur["summary_row_manual"]), 0)

    def test_add_version_persists_manual_flag(self):
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(self.db)
        dao.add_version("local", "P1", self._sample_version(manual=1))
        cur = dao.current_for_project("local", "P1")
        self.assertEqual(int(cur["summary_row_manual"]), 1)

    def test_update_current_flips_manual_flag(self):
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(self.db)
        dao.add_version("local", "P1", self._sample_version())  # auto (0)
        self.assertEqual(int(dao.current_for_project("local", "P1")["summary_row_manual"]), 0)
        dao.update_current("local", "P1", summary_row_manual=True)
        self.assertEqual(int(dao.current_for_project("local", "P1")["summary_row_manual"]), 1)
        # 省略该参数 → 不改动(回归 update_current 既有「None=不改」语义)。
        dao.update_current("local", "P1", summary_row_index=5)
        self.assertEqual(int(dao.current_for_project("local", "P1")["summary_row_manual"]), 1)
        dao.update_current("local", "P1", summary_row_manual=False)
        self.assertEqual(int(dao.current_for_project("local", "P1")["summary_row_manual"]), 0)

    def test_parse_version_row_includes_manual(self):
        from costflow.db import ProjectBudgetVersionDAO
        from costflow.views.budget_sheet import parse_version_row

        dao = ProjectBudgetVersionDAO(self.db)
        dao.add_version("local", "P1", self._sample_version(manual=1))
        parsed = parse_version_row(dao.current_for_project("local", "P1"))
        self.assertEqual(parsed["summary_row_manual"], 1)


class LoaderManualCutoffTest(unittest.TestCase):
    """核心: 科目视角 loader 据手动汇总行裁剪其下明细。"""

    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        from costflow.db import open_db

        self.db = open_db(self.db_path)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def _stub_window(self, idx):
        from costflow.app.main_window import MainWindow

        w = MainWindow.__new__(MainWindow)
        w._costflow_db = self.db
        w._costflow_cost_codes = idx
        return w

    def _idx(self):
        from costflow.cost_code import CostCodeEntry, CostCodeIndex

        return CostCodeIndex(
            [
                CostCodeEntry("01-21-0010", "Erosion Labor", desc_zh="侵蚀控制人工"),
                CostCodeEntry("01-21-0020", "Erosion Material", desc_zh="侵蚀控制材料"),
                CostCodeEntry("01-99-0010", "Overhead", desc_zh="管理费"),
            ]
        )

    def _label_map(self):
        return {
            "0": "cost_code",
            "1": "item",
            "2": "quantity",
            "3": "unit",
            "4": "unit_price",
            "5": "budget",
            "6": "remark",
        }

    def _add_version(self, pid, *, manual):
        """两个 trade 码(r1/r2)在 Total 行(r3, 无码)之上, 一个加价码 Overhead(r4)在其下。"""
        from costflow.db import ProjectBudgetVersionDAO

        snapshot = {
            "values": [
                ["Cost Code", "清单项", "工程量", "单位", "单价", "预算金额", "备注"],  # r0 表头
                ["01-21-0010", "Erosion Labor", "", "", "", "1000", ""],  # r1 (上)
                ["01-21-0020", "Erosion Material", "", "", "", "2000", ""],  # r2 (上)
                ["", "Total", "", "", "", "3000", ""],  # r3 汇总行(无码, 不在 recognized)
                ["01-99-0010", "Overhead", "", "", "", "500", ""],  # r4 (汇总行之下的加价)
            ]
        }
        recognized = {
            "1": {"cost_code": "01-21-0010 Erosion Labor", "desc_zh": "侵蚀控制人工"},
            "2": {"cost_code": "01-21-0020 Erosion Material", "desc_zh": "侵蚀控制材料"},
            "4": {"cost_code": "01-99-0010 Overhead", "desc_zh": "管理费"},
        }
        ProjectBudgetVersionDAO(self.db).add_version(
            "local",
            pid,
            {
                "version_id": "v1",
                "header_row_number": 0,
                "summary_row_index": 3,  # Total 行(r3)
                "summary_row_manual": 1 if manual else 0,
                "snapshot": snapshot,
                "column_label_map": self._label_map(),
                "recognized": recognized,
            },
        )

    def test_auto_summary_includes_rows_below(self):
        # 自动检测(manual=0): Total 行下面的 Overhead 也计入(向后兼容, owner Q2 默认)。
        self._add_version("S0001", manual=False)
        by_code = self._stub_window(self._idx())._v2_load_project_budgets_by_code(["S0001"])
        self.assertIn("01-99-0010", by_code)
        self.assertEqual(_code_budget_own(by_code["01-99-0010"]), 500.0)
        self.assertEqual(_code_budget_own(by_code["01-21-0010"]), 1000.0)

    def test_manual_summary_excludes_rows_below(self):
        # 手动指定(manual=1): Total 行下面的 Overhead 不计入逐码预算(只统计汇总行及以上)。
        self._add_version("S0002", manual=True)
        by_code = self._stub_window(self._idx())._v2_load_project_budgets_by_code(["S0002"])
        self.assertNotIn("01-99-0010", by_code)  # 被裁掉, 不出现
        # 汇总行及以上的码照常。
        self.assertEqual(_code_budget_own(by_code["01-21-0010"]), 1000.0)
        self.assertEqual(_code_budget_own(by_code["01-21-0020"]), 2000.0)

    def test_manual_summary_excludes_breakdowns_below(self):
        # 科目行(带量价清单明细)在汇总行之上、其拆解行在汇总行之下 → 拆解行被裁, 只剩科目行本身。
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.db import ProjectBudgetVersionDAO

        idx = CostCodeIndex(
            [CostCodeEntry("11-31-0020", "Appliances Materials", desc_zh="家用电器材料")]
        )
        snapshot = {
            "values": [
                ["Cost Code", "清单项", "工程量", "单位", "单价", "预算金额", "备注"],  # r0
                ["11-31-0020", "Range", "1", "PCS", "8750", "8750", ""],  # r1 科目行(带量价)
                ["", "Total", "", "", "", "8750", ""],  # r2 手动汇总行
                ["", "Hood", "1", "PCS", "3281.25", "3281.25", ""],  # r3 拆解(汇总行之下)
                ["", "Fridge", "1", "PCS", "13125", "13125", ""],  # r4 拆解(汇总行之下)
            ]
        }
        combined = "11-31-0020 Appliances Materials"
        recognized = {
            "1": {"cost_code": combined, "desc_zh": "家用电器材料"},
            "3": {"cost_code": combined, "desc_zh": "家用电器材料"},
            "4": {"cost_code": combined, "desc_zh": "家用电器材料"},
        }
        ProjectBudgetVersionDAO(self.db).add_version(
            "local",
            "S0003",
            {
                "version_id": "v1",
                "header_row_number": 0,
                "summary_row_index": 2,
                "summary_row_manual": 1,
                "snapshot": snapshot,
                "column_label_map": self._label_map(),
                "recognized": recognized,
            },
        )
        rows = self._stub_window(idx)._v2_load_project_budgets_by_code(["S0003"])["11-31-0020"]
        self.assertEqual(len(rows), 1)  # 只剩 r1 科目行, 两条拆解被裁
        self.assertEqual(_code_budget_own(rows), 8750.0)


def test_model_set_summary_row_marks_manual(qapp):
    """BudgetSheetModel: 右键设汇总行 = 手动(manual True); 再点同行清除 = manual False; set_parsed 还原。"""
    from costflow.views.budget_sheet import BudgetSheetModel

    parsed = {
        "snapshot": {"values": [["Cost Code", "预算金额"], ["01-21-0010", "1000"]], "n_rows": 2},
        "column_label_map": {"0": "cost_code", "1": "budget"},
        "summary_row_index": -1,
        "summary_row_manual": 0,
    }
    m = BudgetSheetModel(parsed, editable=True)
    assert m.summary_row_manual() is False  # 初始(导入自动)
    m.set_summary_row(1)  # 用户右键设第 1 行为汇总行
    assert m.summary_row_index() == 1
    assert m.summary_row_manual() is True
    m.set_summary_row(1)  # 再点同行 → 清除
    assert m.summary_row_index() == -1
    assert m.summary_row_manual() is False
    # set_parsed 从 DB 还原一个手动汇总行 → manual True。
    m.set_parsed({**parsed, "summary_row_index": 1, "summary_row_manual": 1})
    assert m.summary_row_manual() is True


if __name__ == "__main__":
    unittest.main()

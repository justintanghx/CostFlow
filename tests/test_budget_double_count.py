"""大改造III 第三验收批 Step 1: 科目视角预算「只算科目行本身」(owner 2026-06-13 确认)。

预算表里一个科目行(有 Cost Code 的行)下面常跟几条无码的缩进明细拆解行(该科目金额的细分),
它们经识别继承了上面那行的码。旧实现把科目行 + 拆解行全部求和 → 同一笔预算被算两遍
(真实库 850/S0198 因此显示 341,607 而非 Excel 的 318,177; 例: 橱柜材料 12-30-0020 显 14,757.64
= 7,378.82 科目行 + 7,201.09 + 177.73 两条拆解, 应为 7,378.82)。

修复: 加载器 _v2_load_project_budgets_by_code 给每行打 ``is_breakdown``(Cost Code 单元格为空=拆解行);
presenter._budget_count_rows/_code_budget_own 求和时只数科目行, 拆解行只供展示/弹窗不再相加。
未标 ``is_breakdown`` 的老路径/老测试 → 全部当科目行, 行为不变(向后兼容)。
"""

import os
import tempfile
import unittest

from costflow.views.presenter import _budget_count_rows, _code_budget_own


class CodeBudgetOwnPureTest(unittest.TestCase):
    def test_anchor_only_when_anchor_has_amount(self):
        # 850 橱柜材料真实结构: 科目行 7,378.82 + 两条拆解 7,201.09 / 177.73。
        rows = [
            {"budget": "7378.82", "is_breakdown": False},
            {"budget": "7201.09", "is_breakdown": True},
            {"budget": "177.73", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 7378.82)
        self.assertEqual(len(_budget_count_rows(rows)), 1)

    def test_fallback_to_breakdown_when_anchor_blank(self):
        # 预算只挂在缩进明细行(科目行无金额) → 退回明细之和, 不丢预算。
        rows = [
            {"budget": "", "is_breakdown": False},
            {"budget": "100", "is_breakdown": True},
            {"budget": "50", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 150.0)
        self.assertEqual(len(_budget_count_rows(rows)), 3)

    def test_legacy_untagged_rows_sum_all(self):
        # 老路径/老测试 row 不带 is_breakdown → 全部当科目行 → 行为不变。
        rows = [{"budget": "100"}, {"budget": "50"}]
        self.assertEqual(_code_budget_own(rows), 150.0)

    def test_currency_symbols_and_commas(self):
        rows = [
            {"budget": "$7,378.82", "is_breakdown": False},
            {"budget": "$7,201.09", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 7378.82)


class LoaderBreakdownTagTest(unittest.TestCase):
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

    def test_loader_tags_breakdown_and_no_double_count(self):
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.db import ProjectBudgetVersionDAO

        idx = CostCodeIndex([CostCodeEntry("12-30-0020", "Cabinet Materials", desc_zh="橱柜材料")])
        snapshot = {
            "values": [
                [
                    "Cost Code",
                    "清单项",
                    "工程量",
                    "单位",
                    "单价",
                    "预算金额",
                    "备注",
                ],  # row0 header
                ["12-30-0020", "Cabinet Materials", "", "", "", "7378.82", ""],  # row1 科目行(锚)
                ["", "面板", "", "", "", "7201.09", ""],  # row2 拆解(无码, 继承)
                ["", "五金", "", "", "", "177.73", ""],  # row3 拆解(无码, 继承)
            ]
        }
        label_map = {
            "0": "cost_code",
            "1": "item",
            "2": "quantity",
            "3": "unit",
            "4": "unit_price",
            "5": "budget",
            "6": "remark",
        }
        combined = "12-30-0020 Cabinet Materials"
        recognized = {
            "1": {"cost_code": combined, "desc_zh": "橱柜材料"},
            "2": {"cost_code": combined, "desc_zh": "橱柜材料"},
            "3": {"cost_code": combined, "desc_zh": "橱柜材料"},
        }
        ProjectBudgetVersionDAO(self.db).add_version(
            "local",
            "S0001",
            {
                "version_id": "v1",
                "header_row_number": 1,
                "summary_row_index": -1,
                "snapshot": snapshot,
                "column_label_map": label_map,
                "recognized": recognized,
            },
        )
        w = self._stub_window(idx)
        rows = w._v2_load_project_budgets_by_code(["S0001"])["12-30-0020"]
        # 科目行未标拆解, 两条明细标拆解。
        self.assertEqual([r["is_breakdown"] for r in rows], [False, True, True])
        # 只算科目行本身 → 7,378.82 (非 14,757.64 双计)。
        self.assertEqual(_code_budget_own(rows), 7378.82)


if __name__ == "__main__":
    unittest.main()

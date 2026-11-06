"""Entered source anchors retain authority; uncoded breakdowns stay available.

Quantity/price and outline presentation never authorize adding a breakdown twice.
Only a missing anchor amount derives a value from the retained breakdown rows.
"""

import os
import tempfile
import unittest

from costflow.views.presenter import _budget_contrib_rows, _code_budget_own


class CodeBudgetOwnPureTest(unittest.TestCase):
    def test_subtotal_anchor_no_qty_price(self):
        # 形态2: 850 橱柜结构——科目行 7,378.82 无工程量/单价(纯小计), 下面两条拆解 7,201.09 / 177.73
        # 之和正好= 科目行 → 只计科目行, 不双计。
        rows = [
            {"budget": "7378.82", "is_breakdown": False},
            {"budget": "7201.09", "is_breakdown": True},
            {"budget": "177.73", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 7378.82)
        self.assertEqual(len(_budget_contrib_rows(rows)), 1)

    def test_line_item_quantity_and_price_do_not_double_count_breakdowns(self):
        # An entered 8,750 anchor stays authoritative despite quantity/price and retained breakdowns.
        rows = [
            {"budget": "$8,750", "quantity": "1", "unit_price": "$8,750", "is_breakdown": False},
            {
                "budget": "$3,281.25",
                "quantity": "1",
                "unit_price": "$3,281.25",
                "is_breakdown": True,
            },
            {
                "budget": "$1,312.50",
                "quantity": "1",
                "unit_price": "$1,312.50",
                "is_breakdown": True,
            },
            {
                "budget": "$1,093.75",
                "quantity": "1",
                "unit_price": "$1,093.75",
                "is_breakdown": True,
            },
            {"budget": "$0", "quantity": "", "unit_price": "$0", "is_breakdown": True},
            {"budget": "$13,125", "quantity": "1", "unit_price": "$13,125", "is_breakdown": True},
            {
                "budget": "$1,093.75",
                "quantity": "1",
                "unit_price": "$1,093.75",
                "is_breakdown": True,
            },
            {
                "budget": "$1,093.75",
                "quantity": "1",
                "unit_price": "$1,093.75",
                "is_breakdown": True,
            },
        ]
        self.assertEqual(_code_budget_own(rows), 8750.0)
        self.assertEqual(_budget_contrib_rows(rows), [rows[0]])
        self.assertEqual(len(rows), 8)

    def test_blank_header_anchor_uses_breakdowns(self):
        # 形态3: 科目行只是码头(无量价无金额), 预算全挂在拆解行上 → 计拆解行。
        rows = [
            {"budget": "", "is_breakdown": False},
            {"budget": "100", "quantity": "1", "unit_price": "100", "is_breakdown": True},
            {"budget": "50", "quantity": "1", "unit_price": "50", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 150.0)
        self.assertEqual(len(_budget_contrib_rows(rows)), 2)

    def test_legacy_untagged_rows_sum_all(self):
        # 老路径/老测试 row 不带 is_breakdown → 每行各自当纯小计行 → 全部计入(行为不变)。
        rows = [{"budget": "100"}, {"budget": "50"}]
        self.assertEqual(_code_budget_own(rows), 150.0)

    def test_single_anchor_no_breakdowns(self):
        # 单个科目行(纯小计, 无量价)无拆解 → 计自己。
        rows = [{"budget": "$1,500", "is_breakdown": False}]
        self.assertEqual(_code_budget_own(rows), 1500.0)

    def test_currency_symbols_and_commas(self):
        rows = [
            {"budget": "$7,378.82", "is_breakdown": False},
            {"budget": "$7,201.09", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 7378.82)

    def test_own_rolled_no_double_count(self):
        # owner 2026-06-13 求和身份证: 03-00-0000 自身 L1 小计 426k(本含 Basement, is_rolled 假) +
        # 归并进来的 Basement 312k(is_rolled 真) → 只算自身 426k(Basement 是它小计一部分, 当 breakdown
        # 不重复加, 防双计成 738k)。
        rows = [
            {"budget": "426000", "is_breakdown": False, "is_rolled": False},
            {"budget": "312150", "is_breakdown": False, "is_rolled": True},
        ]
        self.assertEqual(_code_budget_own(rows), 426000.0)

    def test_own_zero_falls_back_to_rolled(self):
        # 某二级码本身无小计行(own≈0), 预算全在归并进来的三级清单行上 → 退回归并行之和 = 72,000。
        rows = [
            {
                "budget": "40000",
                "quantity": "1",
                "unit_price": "40000",
                "is_breakdown": False,
                "is_rolled": True,
            },
            {
                "budget": "32000",
                "quantity": "1",
                "unit_price": "32000",
                "is_breakdown": False,
                "is_rolled": True,
            },
        ]
        self.assertEqual(_code_budget_own(rows), 72000.0)

    def test_legacy_no_is_rolled_unchanged(self):
        # 老路径不带 is_rolled → 全部当自身行 → 三态求和不变(纯小计 100 + 其拆解 50 → 只算 100)。
        rows = [
            {"budget": "100", "is_breakdown": False},
            {"budget": "50", "is_breakdown": True},
        ]
        self.assertEqual(_code_budget_own(rows), 100.0)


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

    def test_loader_retains_breakdowns_without_adding_them_to_entered_anchor(self):
        # Keep every source breakdown row; quantity/price do not change anchor authority.
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.db import ProjectBudgetVersionDAO

        idx = CostCodeIndex(
            [CostCodeEntry("11-31-0020", "Appliances Materials", desc_zh="家用电器材料")]
        )
        header = ["Cost Code", "清单项", "工程量", "单位", "单价", "预算金额", "备注"]
        appliances = [
            ("11-31-0020", "Appliances Materials", "1", "PCS", "8750", "8750"),  # 科目行(Range)
            ("", "", "1", "PCS", "3281.25", "3281.25"),  # Hood
            ("", "", "1", "PCS", "1312.50", "1312.50"),  # Dishwasher
            ("", "", "1", "PCS", "1093.75", "1093.75"),  # Microwave
            ("", "", "", "PCS", "0", "0"),  # Oven
            ("", "", "1", "PCS", "13125", "13125"),  # Fridge
            ("", "", "1", "PCS", "1093.75", "1093.75"),  # wine cooler
            ("", "", "1", "PCS", "1093.75", "1093.75"),  # Fireplace
        ]
        values = [header]
        recognized = {}
        for i, row in enumerate(appliances, start=1):
            values.append([row[0], row[1], row[2], row[3], row[4], row[5], ""])
            recognized[str(i)] = {
                "cost_code": "11-31-0020 Appliances Materials",
                "desc_zh": "家用电器材料",
            }
        snapshot = {"values": values}
        label_map = {
            "0": "cost_code",
            "1": "item",
            "2": "quantity",
            "3": "unit",
            "4": "unit_price",
            "5": "budget",
            "6": "remark",
        }
        ProjectBudgetVersionDAO(self.db).add_version(
            "local",
            "S0001",
            {
                "version_id": "v1",
                "header_row_number": 0,
                "summary_row_index": -1,
                "snapshot": snapshot,
                "column_label_map": label_map,
                "recognized": recognized,
            },
        )
        w = self._stub_window(idx)
        rows = w._v2_load_project_budgets_by_code(["S0001"])["11-31-0020"]
        self.assertEqual([r["is_breakdown"] for r in rows], [False] + [True] * 7)
        self.assertEqual(_code_budget_own(rows), 8750.0)

    def test_loader_subtotal_anchor_not_double_counted(self):
        # 真实 850 Cabinet 结构: 科目行 7,378.82 无量价(纯小计) + 两条拆解之和= 科目行 → 只算 7,378.82。
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.db import ProjectBudgetVersionDAO

        idx = CostCodeIndex([CostCodeEntry("12-30-0020", "Cabinet Materials", desc_zh="橱柜材料")])
        snapshot = {
            "values": [
                ["Cost Code", "清单项", "工程量", "单位", "单价", "预算金额", "备注"],
                ["12-30-0020", "Cabinet Materials", "", "", "", "7378.82", ""],  # 纯小计科目行
                ["", "", "1", "SET", "7201.09", "7201.09", ""],  # 拆解
                ["", "", "65", "SET", "2.50", "177.73", ""],  # 拆解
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
            "S0002",
            {
                "version_id": "v1",
                "header_row_number": 0,
                "summary_row_index": -1,
                "snapshot": snapshot,
                "column_label_map": label_map,
                "recognized": recognized,
            },
        )
        w = self._stub_window(idx)
        rows = w._v2_load_project_budgets_by_code(["S0002"])["12-30-0020"]
        self.assertEqual([r["is_breakdown"] for r in rows], [False, True, True])
        # 纯小计科目行无量价 → 只计 7,378.82(非 14,757.64 双计)。
        self.assertEqual(_code_budget_own(rows), 7378.82)

    def test_loader_marks_rolled_anchor_no_double_count(self):
        # owner 2026-06-13 求和身份证: 自创二级 03-30-0000 Basement 被识别归并到一级 03-00-0000
        # (cell 写明码 != 识别码) → loader 标 is_rolled; _code_budget_own 只算 03-00-0000 自身 L1
        # 小计(本含 Basement), Basement 当 breakdown 不重复加(防双计)。
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.db import ProjectBudgetVersionDAO

        idx = CostCodeIndex(
            [
                CostCodeEntry("03-00-0000", "Concrete", desc_zh="混凝土"),
                CostCodeEntry("03-31-0000", "Slab on grade", desc_zh="地坪"),
            ]
        )
        snapshot = {
            "values": [
                ["Cost Code", "清单项", "工程量", "单位", "单价", "预算金额", "备注"],
                ["03-00-0000", "Concrete", "", "", "", "1000", ""],  # L1 own 小计(本含 Basement)
                ["03-30-0000", "Basement", "", "", "", "600", ""],  # 自创二级 → 归并到 03-00-0000
                ["03-31-0000", "Slab on grade", "", "", "", "400", ""],  # 字典内二级(own)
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
        recognized = {
            "1": {"cost_code": "03-00-0000 Concrete", "desc_zh": "混凝土"},
            "2": {
                "cost_code": "03-00-0000 Concrete",
                "desc_zh": "混凝土",
            },  # Basement 归并到 03-00-0000
            "3": {"cost_code": "03-31-0000 Slab on grade", "desc_zh": "地坪"},
        }
        ProjectBudgetVersionDAO(self.db).add_version(
            "local",
            "S0003",
            {
                "version_id": "v1",
                "header_row_number": 0,
                "summary_row_index": -1,
                "snapshot": snapshot,
                "column_label_map": label_map,
                "recognized": recognized,
            },
        )
        w = self._stub_window(idx)
        by_code = w._v2_load_project_budgets_by_code(["S0003"])
        # L1 own 行 is_rolled=False, Basement 行(cell 03-30-0000 != 识别 03-00-0000) is_rolled=True。
        self.assertEqual([r["is_rolled"] for r in by_code["03-00-0000"]], [False, True])
        # 03-00-0000 逐码 = 自身 1000(不把 Basement 600 双计成 1600)。
        self.assertEqual(_code_budget_own(by_code["03-00-0000"]), 1000.0)
        self.assertEqual(_code_budget_own(by_code["03-31-0000"]), 400.0)


if __name__ == "__main__":
    unittest.main()

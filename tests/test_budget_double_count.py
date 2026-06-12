"""大改造III 第三验收批 Step 1(+ 06-13 订正): 科目视角逐码预算「按计入行三态求和」。

预算表里一个科目行(Cost Code 单元格非空)下面常跟几条无码的缩进明细拆解行(经识别继承了上面的码)。
旧实现把科目行 + 拆解行全部求和 → 同一笔预算被算两遍。第一轮(误)修成「只算科目行」, 但 owner
2026-06-13 订正: 那会漏掉真正的清单明细——560 Appliances 的 ``11-31-0020`` 第一行是 ``Range 1×$8,750``
(科目行, 带工程量/单价), 下面 7 行 Hood/Dishwasher/Fridge… 是同码的其它清单行(无码格), 8,750 + 这 7 行
= $29,750 才是该码预算。

最终口径(``presenter._budget_contrib_rows``)按科目行形态三选一:
  1. 科目行带「工程量/单价」(清单明细) → 科目行 + 它下面的拆解行都计(560 Appliances=29,750);
  2. 科目行无量价但有金额(纯小计行) → 只计科目行(850 Cabinet Materials=7,378.82, 不双计);
  3. 科目行无量价且无金额(码头占位) → 计它下面的拆解行(61 Irving 多码, 预算挂拆解行)。
``is_breakdown`` 未标(老路径/老测试) → 每行各自当纯小计行 → 全部计入(向后兼容)。
真实库验证: 850 完美 / 560 99.85% / 61 Irving 96.4%。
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

    def test_line_item_anchor_with_qty_price_adds_breakdowns(self):
        # 形态1: 560 Appliances——科目行 Range 1×$8,750(带工程量/单价)下面 7 行其它电器, 全部相加。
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
        self.assertEqual(_code_budget_own(rows), 29750.0)
        self.assertEqual(len(_budget_contrib_rows(rows)), 8)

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

    def test_loader_tags_breakdown_and_line_item_sum(self):
        # 真实 560 Appliances 结构: 科目行 Range 带量价 + 7 行其它电器(无码格, 继承), 合计 29,750。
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
        # 第一行是科目行(有码格), 其余 7 行是拆解行。
        self.assertEqual([r["is_breakdown"] for r in rows], [False] + [True] * 7)
        # 清单明细科目行(带量价) → 科目行 + 7 拆解行全部相加 = 29,750。
        self.assertEqual(_code_budget_own(rows), 29750.0)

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


if __name__ == "__main__":
    unittest.main()

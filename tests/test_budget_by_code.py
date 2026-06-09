"""动态成本大改造 M6b: _v2_load_project_budgets_by_code — 从项目预算工作簿按 Cost Code 取预算。"""

import os
import tempfile
import unittest


class BudgetByCodeLoaderTest(unittest.TestCase):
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

    def test_loader_extracts_per_code_rows(self):
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.db import ProjectBudgetVersionDAO

        idx = CostCodeIndex(
            [
                CostCodeEntry("04-42-0010", "Framing", desc_zh="框架"),
                CostCodeEntry("26-05-0010", "Electrical", desc_zh="电气"),
            ]
        )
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
                ],  # row 0 header
                ["04-42-0010", "基础", "10", "m3", "100", "1000", "无"],  # row 1
                ["26-05-0010", "电线", "20", "m", "5", "100", ""],  # row 2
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
            "1": {"cost_code": "04-42-0010 Framing", "desc_zh": "框架"},
            "2": {"cost_code": "26-05-0010 Electrical", "desc_zh": "电气"},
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
        result = w._v2_load_project_budgets_by_code(["S0001"])
        # combined 码已 peel 成裸码
        self.assertIn("04-42-0010", result)
        self.assertIn("26-05-0010", result)
        row = result["04-42-0010"][0]
        self.assertEqual(row["item"], "基础")
        self.assertEqual(row["quantity"], "10")
        self.assertEqual(row["unit"], "m3")
        self.assertEqual(row["budget"], "1000")
        self.assertEqual(row["remark"], "无")
        self.assertEqual(row["project_id"], "S0001")

    def test_loader_empty_when_no_version(self):
        from costflow.cost_code import CostCodeIndex

        w = self._stub_window(CostCodeIndex([]))
        self.assertEqual(w._v2_load_project_budgets_by_code(["S9999"]), {})


if __name__ == "__main__":
    unittest.main()

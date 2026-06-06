"""⑤ Payment 流程细分类型 — 从源表 M 列「Level」恢复 4 个 Payment 细分。

冻结的 transformer 会丢弃源表的 Level 列，把所有 payment 流程压成 "Payment Lark"。
这里在非冻结层按 Request No. 把 Level 还原成 6 类显示用的细分 flow_type。
"""

import os
import tempfile
import unittest

from openpyxl import Workbook

from costflow.constants import SOURCE_PAYMENT_LARK
from costflow.integrations.source_ingestion import (
    PAYMENT_LEVEL_TO_FLOW_TYPE,
    flow_rows_from_legacy_analysis,
    load_payment_level_map,
)
from costflow.schema import DISPLAY_FLOW_TYPES


def _write_payment_artifact(path: str, rows: list[tuple[str, str]]) -> None:
    """Build a minimal payment source workbook: col A=Request No., col M=Level."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Payment Request 2026"
    header = [""] * 13
    header[0] = "Request No."
    header[12] = "Level"  # column M
    ws.append(header)
    for request_no, level in rows:
        data = [""] * 13
        data[0] = request_no
        data[12] = level
        ws.append(data)
    wb.save(path)


class PaymentLevelMapTest(unittest.TestCase):
    def test_mapping_values_are_valid_display_flow_types(self):
        # Every mapped value must be one of the 6 user-facing categories.
        for value in PAYMENT_LEVEL_TO_FLOW_TYPE.values():
            self.assertIn(value, DISPLAY_FLOW_TYPES)

    def test_load_payment_level_map_reads_four_subtypes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            _write_payment_artifact(
                path,
                [
                    ("202601290019", "Entity Expense"),
                    ("202601290020", "Project Expense"),
                    ("202601290021", "Project Expense (Hard Cost)"),
                    ("202601290022", "Project Expense (Soft Cost)"),
                ],
            )
            level_map = load_payment_level_map(path)

        self.assertEqual(
            level_map,
            {
                "202601290019": "Payment - Entity Expense",
                "202601290020": "Payment - Project Expense",
                "202601290021": "Payment - Project Expense (Hard Cost)",
                "202601290022": "Payment - Project Expense (Soft Cost)",
            },
        )

    def test_load_payment_level_map_skips_unknown_or_blank_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            _write_payment_artifact(
                path,
                [
                    ("202601290019", "Entity Expense"),
                    ("202601290030", ""),  # blank Level
                    ("202601290031", "Something Else"),  # unknown Level
                ],
            )
            level_map = load_payment_level_map(path)

        self.assertEqual(level_map, {"202601290019": "Payment - Entity Expense"})

    def test_flow_rows_override_payment_flow_type_from_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            _write_payment_artifact(
                path,
                [
                    ("202601290019", "Entity Expense"),
                    ("202601290020", "Project Expense (Soft Cost)"),
                ],
            )
            raw_rows = [
                {"流程编号/时间": "202601290019"},
                {"流程编号/时间": "202601290020"},
                {"流程编号/时间": "202601290099"},  # no Level row → fallback
            ]
            rows = flow_rows_from_legacy_analysis(raw_rows, SOURCE_PAYMENT_LARK, path)

        by_req = {row["request_no"]: row["flow_type"] for row in rows}
        self.assertEqual(by_req["202601290019"], "Payment - Entity Expense")
        self.assertEqual(by_req["202601290020"], "Payment - Project Expense (Soft Cost)")
        # request_no with no Level entry keeps the coarse fallback.
        self.assertEqual(by_req["202601290099"], "Payment Lark")


if __name__ == "__main__":
    unittest.main()

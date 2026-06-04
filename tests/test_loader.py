import os
import tempfile
import unittest
from datetime import date

import pandas as pd
from openpyxl import Workbook

from costflow.db import CellStateDAO, Database, FlowTransactionDAO
from costflow.loader import (
    _clean,
    _is_empty_request_no,
    _parse_payment_date,
    load_flow_transactions,
    load_total_sheet,
    record_search_blob,
    stable_record_id_from_excel_row,
    stable_record_id_from_flow_row,
)
from costflow.schema import COLUMN_KEYS, COLUMNS, TOTAL_SHEET_NAME, Record, record_id_for_key


class LoaderHelperTest(unittest.TestCase):
    def _write_workbook(self, path, rows, *, headers=None):
        wb = Workbook()
        ws = wb.active
        ws.title = TOTAL_SHEET_NAME
        ws.append(headers or [header for _, header in COLUMNS])
        for values in rows:
            row = []
            for key in COLUMN_KEYS:
                row.append(values.get(key, ""))
            ws.append(row)
        wb.save(path)

    def test_clean_normalizes_empty_nan_and_integer_floats(self):
        self.assertEqual(_clean(None), "")
        self.assertEqual(_clean(float("nan")), "")
        self.assertEqual(_clean(pd.NA), "")
        self.assertEqual(_clean(1234.0), "1234")
        self.assertEqual(_clean("1234.0"), "1234")
        self.assertEqual(_clean("  text  "), "text")

    def test_parse_payment_date_extracts_first_yyyymmdd(self):
        self.assertEqual(_parse_payment_date("REQ-20260527-001"), date(2026, 5, 27))
        self.assertEqual(_parse_payment_date("2026/05/27 paid"), date(2026, 5, 27))
        self.assertIsNone(_parse_payment_date("20261340"))
        self.assertIsNone(_parse_payment_date("no date"))

    def test_is_empty_request_no_filters_legacy_noise(self):
        for value in ["", "0", "0.0", "0.00", "nan", "none", "null", "n/a", "na", None]:
            with self.subTest(value=value):
                self.assertTrue(_is_empty_request_no(value))
        self.assertFalse(_is_empty_request_no("REQ-001"))

    def test_record_search_blob_contains_key_fields_lowercase(self):
        rec = Record(
            record_id=1,
            excel_row=2,
            raw={},
            effective={
                "flow_type": "Speed Request1",
                "request_no": "REQ-001",
                "desc_reason": "Concrete Work",
                "sw_cost_code": "04-02-0010",
                "payee": "Vendor A",
                "amount": "100.00",
                "sw_project_addr": "2 Lowery Dr",
            },
        )

        blob = record_search_blob(rec)

        self.assertIn("speed request1", blob)
        self.assertIn("req-001", blob)
        self.assertIn("concrete work", blob)
        self.assertIn("04-02-0010", blob)
        self.assertIn("vendor a", blob)

    def test_load_total_sheet_skips_empty_request_numbers_and_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "LarkRamp.xlsx")
            self._write_workbook(
                path,
                [
                    {"flow_type": "Speed Request1", "request_no": "", "amount": "1"},
                    {"flow_type": "Speed Request1", "request_no": "0.0", "amount": "2"},
                    {
                        "flow_type": "Payment - Project Expense",
                        "request_no": "REQ-20260527-001",
                        "amount": "300",
                    },
                ],
            )

            result = load_total_sheet(path)

        self.assertEqual(len(result.records), 1)
        rec = result.records[0]
        self.assertEqual(rec.record_id, rec.excel_row)
        self.assertEqual(rec.excel_row, 4)
        self.assertEqual(rec.payment_date, date(2026, 5, 27))
        self.assertTrue(any("已跳过 2 行" in warning for warning in result.header_warnings))

    def test_load_total_sheet_copies_descriptor_values_and_preserves_sw_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "LarkRamp.xlsx")
            self._write_workbook(
                path,
                [
                    {
                        "flow_type": "Payment - Project Expense",
                        "request_no": "REQ-001",
                        "desc_cost_code": "04-02-0010",
                        "desc_project_addr": "Project A",
                        "amount": "300",
                    },
                    {
                        "flow_type": "Payment - Project Expense",
                        "request_no": "REQ-002",
                        "desc_cost_code": "04-02-0010",
                        "sw_cost_code": "99-99-9999",
                        "desc_project_addr": "Project A",
                        "sw_project_addr": "Manual Project",
                        "amount": "300",
                        "sw_split_amount": "111",
                    },
                ],
            )

            result = load_total_sheet(path)

        first, second = result.records
        self.assertEqual(first.get("sw_cost_code"), "04-02-0010")
        self.assertEqual(first.get("sw_project_addr"), "Project A")
        self.assertEqual(first.get("sw_split_amount"), "300")
        self.assertEqual(second.get("sw_cost_code"), "99-99-9999")
        self.assertEqual(second.get("sw_project_addr"), "Manual Project")
        self.assertEqual(second.get("sw_split_amount"), "111")

    def test_load_total_sheet_applies_database_overrides_after_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "LarkRamp.xlsx")
            db_path = os.path.join(tmp, "state.db")
            self._write_workbook(
                path,
                [
                    {"flow_type": "Speed Request1", "request_no": "0", "amount": "1"},
                    {
                        "flow_type": "Payment - Project Expense",
                        "request_no": "REQ-001",
                        "remark": "from workbook",
                    },
                ],
            )
            db = Database(db_path)
            try:
                CellStateDAO(db).upsert(3, "remark", "from override", source="user")
                result = load_total_sheet(path, db=db)
            finally:
                db.close()

        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].record_id, 3)
        self.assertEqual(result.records[0].get("remark"), "from override")

    def test_load_total_sheet_reports_header_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "LarkRamp.xlsx")
            headers = [header for _, header in COLUMNS]
            headers[1] = "Wrong Header"
            self._write_workbook(
                path,
                [
                    {"flow_type": "Payment - Project Expense", "request_no": "REQ-001"},
                ],
                headers=headers,
            )

            result = load_total_sheet(path)

        self.assertTrue(any("第 2 列表头不匹配" in warning for warning in result.header_warnings))

    def test_load_flow_transactions_applies_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "state.db")
            db = Database(db_path)
            try:
                FlowTransactionDAO(db).replace_source(
                    "ramp",
                    [
                        {
                            "record_key": "ramp:1",
                            "source_key": "ramp",
                            "source_row": 1,
                            "flow_type": "Ramp",
                            "request_no": "20260531",
                            "status": "Ramp",
                            "amount": "300",
                            "remark": "from db",
                            "imported_at": 1,
                            "updated_at": 1,
                        }
                    ],
                )
                CellStateDAO(db).upsert(
                    record_id_for_key("ramp:1"), "remark", "from override", source="user"
                )

                result = load_flow_transactions(db)
            finally:
                db.close()

        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].record_key, "ramp:1")
        self.assertEqual(result.records[0].get("remark"), "from override")
        # record_id is now the stable hash of record_key, not source_row.
        self.assertEqual(result.records[0].record_id, record_id_for_key("ramp:1"))

    def test_load_flow_transactions_lifts_recognition_into_derived(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "state.db"))
            try:
                dao = FlowTransactionDAO(db)
                dao.replace_source(
                    "ramp",
                    [
                        {
                            "record_key": "ramp:1",
                            "source_key": "ramp",
                            "source_row": 1,
                            "request_no": "20260531",
                            "amount": "300",
                            "imported_at": 1,
                            "updated_at": 1,
                        }
                    ],
                )
                dao.update_project_recognition(
                    "ramp:1",
                    project_id="S0009",
                    project_name="2049 Santa Cruz Ave",
                    state="ambiguous",
                    method="door",
                    score=0.9,
                )
                dao.update_vendor_recognition(
                    "ramp:1",
                    vendor_id="V001",
                    vendor_name="ABC Construction",
                    state="confirmed",
                    method="exact_name",
                    score=1.0,
                )
                result = load_flow_transactions(db)
            finally:
                db.close()

        derived = result.records[0].derived
        self.assertEqual(derived["recognized_project_name"], "2049 Santa Cruz Ave")
        self.assertEqual(derived["recognized_project_state"], "ambiguous")
        self.assertEqual(derived["recognized_vendor_name"], "ABC Construction")
        self.assertEqual(derived["recognized_vendor_state"], "confirmed")

    def test_stable_record_id_helpers(self):
        # No record_key → fall back to source_row, then to the load index.
        self.assertEqual(stable_record_id_from_flow_row({"source_row": 42}, fallback_index=0), 42)
        self.assertEqual(stable_record_id_from_flow_row({}, fallback_index=7), 7)
        self.assertEqual(stable_record_id_from_excel_row(99, fallback_index=0), 99)
        key_id = stable_record_id_from_flow_row({"record_key": "request_no:abc"}, fallback_index=7)
        self.assertNotEqual(key_id, 7)
        self.assertGreater(key_id, 0)

    def test_record_id_prefers_record_key_over_source_row(self):
        # The Q1 fix: record_key wins over source_row so the id never depends on
        # the per-source import position. A row keyed by request_no must hash to
        # the same id regardless of its source_row, and the explicit record_key
        # argument must match reading it off the row.
        a = stable_record_id_from_flow_row(
            {"source_row": 42, "record_key": "speed_lark:request:1001"}, fallback_index=0
        )
        b = stable_record_id_from_flow_row(
            {"source_row": 999, "record_key": "speed_lark:request:1001"}, fallback_index=0
        )
        self.assertEqual(a, b)
        self.assertNotEqual(a, 42)
        explicit = stable_record_id_from_flow_row(
            {"source_row": 42}, fallback_index=0, record_key="speed_lark:request:1001"
        )
        self.assertEqual(explicit, a)

    def test_record_id_no_cross_source_collision(self):
        # The exact bug: payment_lark and speed_lark share source_row ranges, so
        # source_row-based ids collided. record_key embeds source_key, so the two
        # sources' rows get distinct, positive, signed-64-bit ids.
        pay = stable_record_id_from_flow_row(
            {"source_row": 2, "record_key": "payment_lark:request:7"}, fallback_index=0
        )
        speed = stable_record_id_from_flow_row(
            {"source_row": 2, "record_key": "speed_lark:request:7"}, fallback_index=0
        )
        self.assertNotEqual(pay, speed)
        for rid in (pay, speed):
            self.assertGreater(rid, 0)
            self.assertLess(rid, 1 << 63)


if __name__ == "__main__":
    unittest.main()

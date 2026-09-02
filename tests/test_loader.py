import os
import tempfile
import unittest
from datetime import date

import pandas as pd
import pytest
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

pytestmark = pytest.mark.io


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

    def test_load_total_sheet_keeps_nonempty_rows_without_request_numbers(self):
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

        self.assertEqual(len(result.records), 3)
        self.assertEqual([rec.excel_row for rec in result.records], [2, 3, 4])
        self.assertEqual([rec.get("amount") for rec in result.records], ["1", "2", "300"])
        self.assertIsNone(result.records[0].payment_date)
        self.assertIsNone(result.records[1].payment_date)
        rec = result.records[2]
        self.assertEqual(rec.record_id, rec.excel_row)
        self.assertEqual(rec.excel_row, 4)
        self.assertEqual(rec.payment_date, date(2026, 5, 27))
        self.assertFalse(any("已跳过" in warning for warning in result.header_warnings))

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

    def test_load_total_sheet_applies_database_overrides_without_dropping_blank_ids(self):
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

        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.records[1].record_id, 3)
        self.assertEqual(result.records[1].get("remark"), "from override")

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

    def test_flow_loader_keeps_blank_request_and_ignores_historical_raw_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "state.db"))
            try:
                FlowTransactionDAO(db).replace_source(
                    "speed_lark",
                    [
                        {
                            "record_key": "speed_lark:fingerprint:blank-id",
                            "source_key": "speed_lark",
                            "source_row": 7,
                            "flow_type": "Speed Lark",
                            "request_no": "",
                            "status": "Rejected",
                            "sw_project_addr": "Raw Project",
                            "sw_cost_code": "01-00-0010",
                            "payee": "Raw Vendor",
                            "amount": "100",
                            "imported_at": 1,
                            "updated_at": 1,
                        }
                    ],
                )
                rid = record_id_for_key("speed_lark:fingerprint:blank-id")
                for column, value in (
                    ("sw_project_addr", "Changed Project"),
                    ("sw_cost_code", "99-99-9999"),
                    ("payee", "Changed Vendor"),
                ):
                    CellStateDAO(db).upsert(rid, column, value, source="user")
                CellStateDAO(db).upsert(rid, "amount", "125", source="user")

                result = load_flow_transactions(db)
            finally:
                db.close()

        self.assertEqual(len(result.records), 1)
        record = result.records[0]
        self.assertEqual(record.get("request_no"), "")
        self.assertEqual(record.get("sw_project_addr"), "Raw Project")
        self.assertEqual(record.get("sw_cost_code"), "01-00-0010")
        self.assertEqual(record.get("payee"), "Raw Vendor")
        self.assertEqual(record.raw["amount"], "100")
        self.assertEqual(record.get("amount"), "125")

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

    def test_vendor_recognition_override_from_cell_state_wins(self):
        # 全量上云 Part3-A: 识别供应商名称是 record 级识别, 存在 flow_transactions 的识别列里, 而那些列不上云
        # (源数据只同步原始列)。用户**手动改的**识别供应商额外写进 cell_state(recognized_vendor_id/name),
        # cell_state 走车道A同步。loader 加载时该覆盖盖过自动识别, 并把 state 标 user(冻结, 不再被重识别)。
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
                # 自动识别落到 ABC。
                dao.update_vendor_recognition(
                    "ramp:1",
                    vendor_id="V001",
                    vendor_name="ABC Construction",
                    state="confirmed",
                    method="exact_name",
                    score=1.0,
                )
                # 用户手动改成另一标准供应商(编辑时已解析好 id+name 一并入 cell_state)。
                rid = record_id_for_key("ramp:1")
                CellStateDAO(db).upsert(rid, "recognized_vendor_id", "V999", source="user")
                CellStateDAO(db).upsert(
                    rid, "recognized_vendor_name", "Manual Vendor Co", source="user"
                )
                result = load_flow_transactions(db)
            finally:
                db.close()

        derived = result.records[0].derived
        self.assertEqual(derived["recognized_vendor_id"], "V999")
        self.assertEqual(derived["recognized_vendor_name"], "Manual Vendor Co")
        self.assertEqual(derived["recognized_vendor_state"], "user")

    def test_vendor_recognition_override_can_clear_to_freeform_name(self):
        # 用户输入的名字不匹配任何标准供应商 → 存字面名、id 空; loader 套用后 id 为空、名为字面值。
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
                dao.update_vendor_recognition(
                    "ramp:1",
                    vendor_id="V001",
                    vendor_name="ABC Construction",
                    state="confirmed",
                    method="exact_name",
                    score=1.0,
                )
                rid = record_id_for_key("ramp:1")
                CellStateDAO(db).upsert(rid, "recognized_vendor_id", "", source="user")
                CellStateDAO(db).upsert(
                    rid, "recognized_vendor_name", "Some Freeform Guy", source="user"
                )
                result = load_flow_transactions(db)
            finally:
                db.close()

        derived = result.records[0].derived
        self.assertEqual(derived["recognized_vendor_id"], "")
        self.assertEqual(derived["recognized_vendor_name"], "Some Freeform Guy")
        self.assertEqual(derived["recognized_vendor_state"], "user")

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

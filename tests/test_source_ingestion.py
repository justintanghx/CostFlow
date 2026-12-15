import csv
import json
import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from openpyxl import Workbook

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK
from costflow.db import Database
from costflow.integrations import legacy_lark_ramp_transformer
from costflow.integrations import source_ingestion as si
from costflow.integrations.source_ingestion import (
    flow_rows_from_legacy_analysis,
    load_lark_attachment_map,
    transform_artifact_to_flow_rows,
)


def test_payment_versions_keep_their_own_level_and_attachments_after_reordering(tmp_path):
    from datetime import datetime

    from costflow.integrations.lark_identity import raw_values, source_versions

    for reverse in (False, True):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Payment Request 2026"
        sheet.append(["Request No.", "Status", "Level", "Confirm Total Amount", "Submitted at",
                      "Completed at", "Invoice/Receipt Attachments"])
        rows = [["versioned-payment", "Under Review", "Entity Expense", "100",
                 datetime(2025, 9, 4, 6, 30), None, "1 attachment"],
                ["versioned-payment", "Approved", "Project Expense (Soft Cost)", "100",
                 datetime(2025, 9, 4, 6, 30), datetime(2025, 12, 24, 0, 52), None]]
        for row in reversed(rows) if reverse else rows:
            sheet.append(row)
            if row[1] == "Under Review":
                sheet.cell(sheet.max_row, 7).hyperlink = "https://example.invalid/old-version-only"
        path = tmp_path / f"versions-{reverse}.xlsx"
        workbook.save(path)
        original = path.read_bytes()
        selected, = transform_artifact_to_flow_rows(SOURCE_PAYMENT_LARK, str(path))
        assert selected["status"] == "Approved"
        assert selected["flow_type"] == "Payment - Project Expense (Soft Cost)"
        assert not selected["url"] and selected["attachment_count"] in ("", "0")
        assert raw_values(selected)["__lark_source_times"]["completed_at"] == "2025-12-24T00:52:00"
        previous = next(row for row in source_versions(selected) if row["status"] == "Under Review")
        assert previous["flow_type"] == "Payment - Entity Expense"
        assert previous["url"] == "https://example.invalid/old-version-only"
        assert path.read_bytes() == original


def test_speed_latest_version_does_not_inherit_older_attachment(tmp_path):
    from costflow.integrations.lark_identity import source_versions

    workbook = Workbook()
    workbook.remove(workbook.active)
    for name in si.SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]:
        sheet = workbook.create_sheet(name)
        sheet.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
    sheet = workbook["Construction Cost Request"]
    sheet["CW1"], sheet["CX1"] = "Submitted at", "Completed at"
    for position, status in ((2, "Under Review"), (3, "Approved")):
        sheet.cell(position, 1).value = "speed-versions"
        sheet.cell(position, 2).value = status
        sheet.cell(position, 14).value = "100"
        sheet.cell(position, 20).value = "Source Payee"
        sheet[f"CW{position}"] = "2025-09-04 06:30"
    sheet["CX3"] = "2025-12-24 00:52"
    sheet["AA2"] = "1 attachment"
    sheet["AA2"].hyperlink = "https://example.invalid/older-speed-version"
    path = tmp_path / "speed-versions.xlsx"
    workbook.save(path)
    original = path.read_bytes()
    selected, = transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, str(path))
    assert selected["status"] == "Approved" and selected["amount"] == "100"
    assert not selected["url"] and selected["attachment_count"] in ("", "0")
    old = next(row for row in source_versions(selected) if row["status"] == "Under Review")
    assert old["url"] == "https://example.invalid/older-speed-version"
    assert path.read_bytes() == original


def test_payment_hard_cost_export_item_reasons_reach_each_amount_leaf(tmp_path, monkeypatch):
    """Actual export headers; private source values are not stored in this fixture."""
    from decimal import Decimal

    from costflow.cost_code import CostCodeIndex
    from costflow.project_map import ProjectIndex
    from costflow.schema import Record
    from costflow.services import budget_recognition
    from costflow.split_engine import SplitEngine

    prefix = "Payment Details (Project Expense - Hard Cost)"
    amounts = ["0", *(["1000"] * 30), "27881.36"]
    reasons = [f"For Payment - item {chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(32)]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Payment Request 2026"
    sheet.append(["Request No.", "Status", "Level", "Confirm Total Amount", prefix + "-Project",
                  prefix + "-Cost Code", prefix + "-Reason for payment", prefix + "-Amount"])
    sheet.append(["test-payment-32", "Under Review", "Project Expense (Hard Cost)", "57881.36",
                  "|".join(["12345 Example Avenue"] * 32), None, "|".join(reasons), "|".join(amounts)])
    path = tmp_path / "payment.xlsx"
    workbook.save(path)
    before = path.read_bytes()
    source, = transform_artifact_to_flow_rows(SOURCE_PAYMENT_LARK, str(path))
    assert source["desc_details"] == "" and source["desc_reason"].split("|") == reasons
    assert source["sw_cost_code"] == ""
    seen = []
    original = budget_recognition.recognize_split_cost_code

    def observe(raw, detail, index, **kwargs):
        seen.append((raw, detail))
        return original(raw, detail, index, **kwargs)

    monkeypatch.setattr(budget_recognition, "recognize_split_cost_code", observe)
    record = Record(record_id=1, excel_row=2, raw=dict(source), effective=dict(source))
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    rows = engine.auto_split(record)
    parents = {row.parent_row_id for row in rows if row.parent_row_id}
    leaves = [row for row in rows if row.row_id not in parents]
    assert [Decimal(str(row.split_amount)) for row in leaves] == [Decimal(value) for value in amounts]
    assert sum(Decimal(str(row.split_amount)) for row in leaves) == Decimal("57881.36")
    assert seen == [("", detail) for detail in reasons]
    seen.clear()
    for leaf in leaves:
        engine._recognize_cost_code_row(leaf, record)
    assert seen == [("", detail) for detail in reasons]
    assert record.raw == source and record.effective == source and path.read_bytes() == before


class SourceIngestionTest(unittest.TestCase):
    def test_nonempty_lark_rows_without_request_number_use_fingerprint_identity(self):
        raw_rows = [
            {},
            {
                "流程状态": "Rejected",
                "流程描述PROJECT": "Unknown Project",
                "流程收款人": "Vendor Without Request Number",
                "流程金额": "25.00",
            },
        ]

        for source_key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP):
            with self.subTest(source_key=source_key):
                rows = flow_rows_from_legacy_analysis(
                    raw_rows,
                    source_key,
                    "fixture.csv",
                    attachment_map_override={},
                )

                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["request_no"], "")
                self.assertTrue(
                    rows[0]["record_key"].startswith(f"{source_key}:fingerprint:")
                )
                self.assertEqual(rows[0]["status"], "Rejected")
                self.assertEqual(rows[0]["desc_project"], "Unknown Project")

    def test_legacy_transformer_analyzes_without_output_workbook(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Construction Cost Request"
            ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            ws.append(["REQ-A", "Approved"] + [""] * 127)
            wb.save(path)

            rows = legacy_lark_ramp_transformer.analyze_workbook(path)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["流程编号/时间"], "REQ-A")
        self.assertEqual(rows[0]["流程状态"], "Approved")

    def test_speed_workbook_does_not_send_the_whole_file_to_frozen_transformer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name in [
                "Construction Cost Request",
                "Construction Cost Request（1）",
                "Construction Cost Request（1）（2）",
            ]:
                ws = wb.create_sheet(sheet_name)
                ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            wb.save(path)

            with patch(
                "costflow.integrations.source_ingestion.legacy_lark_ramp_transformer.analyze_workbook",
            ) as analyze:
                rows = transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

        analyze.assert_not_called()
        self.assertEqual(rows, [])

    def test_speed_workbook_missing_construction_sheets_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "single_sheet_speed.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Construction Cost Request（1）"
            ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            ws.append(["REQ-B", "Approved"] + [""] * 127)
            wb.save(path)

            with self.assertRaisesRegex(RuntimeError, "全部数据表"):
                transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

    def test_speed_workbook_imports_all_three_construction_sheets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name, request_no in [
                ("Construction Cost Request", "REQ-A"),
                ("Construction Cost Request（1）", "REQ-B"),
                ("Construction Cost Request（1）（2）", "REQ-C"),
            ]:
                ws = wb.create_sheet(sheet_name)
                ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
                ws.append([request_no, "Approved"] + [""] * 127)
            wb.save(path)

            rows = transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

        self.assertEqual({row["request_no"] for row in rows}, {"REQ-A", "REQ-B", "REQ-C"})
        self.assertEqual({row["source_key"] for row in rows}, {SOURCE_SPEED_LARK})

    def test_speed_workbook_keeps_nonempty_row_without_request_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name in (
                "Construction Cost Request",
                "Construction Cost Request（1）",
                "Construction Cost Request（1）（2）",
            ):
                ws = wb.create_sheet(sheet_name)
                ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            first = wb["Construction Cost Request"]
            first.append([""] * 129)
            first["B3"] = "Rejected"
            first["L3"] = "Unknown Project"
            first["T3"] = 25
            wb.save(path)

            rows = transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["request_no"], "")
        self.assertTrue(rows[0]["record_key"].startswith("speed_lark:fingerprint:"))
        self.assertEqual(rows[0]["status"], "Rejected")
        self.assertEqual(rows[0]["desc_project"], "Unknown Project")

    def test_speed_streaming_adapter_matches_frozen_three_sheet_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)

            first = wb.create_sheet("Construction Cost Request")
            first.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            first["J1"] = "Payment Company"
            first["A2"] = "REQ-A"
            first["B2"] = "Approved"
            first["J2"] = "Speed"
            first["K2"] = "Framing work"
            first["L2"] = "1049 Woodland AVE Menlo Park CA 95025"
            first["N2"] = 25
            first["T2"] = 100
            first["W2"] = "Materials"
            first["AA2"] = "1 attachment"
            first["AA2"].hyperlink = "https://example.test/speed-a"
            first["A3"] = "REQ-A-NOURL"
            first["B3"] = "Approved"
            first["AA3"] = "4 attachments"
            first["Z3"] = "wrong fallback count"
            first["AW3"] = 0

            second = wb.create_sheet("Construction Cost Request（1）")
            second.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            second["C1"] = "Cost Code Detail"
            second["D1"] = "Cost Code Level 3"
            second["E1"] = "Cost Code Level 2"
            second["F1"] = "Cost Code Level 1"
            second["J1"] = "Payment Company"
            second["A2"] = "REQ-B"
            second["B2"] = "Approved"
            second["C2"] = "06-11-0010 Framing Labor"
            second["J2"] = "Speed"
            second["K2"] = "Labor"
            second["L2"] = "1049 Woodland AVE Menlo Park CA 95025"
            second["P2"] = 50
            second["W2"] = 200
            second["AH2"] = "Labor details"
            second["AL2"] = "2 attachments"
            second["AL2"].hyperlink = "https://example.test/speed-b"
            second["A3"] = "REQ-B-NOURL"
            second["B3"] = "Approved"
            second["AL3"] = "5 attachments"
            second["AK3"] = "wrong fallback count"
            second["AV3"] = 0

            third = wb.create_sheet("Construction Cost Request（1）（2）")
            third.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            third["C1"] = "Payment Details-Hard Cost Cost Code"
            third["D1"] = "Cost Code Level 3"
            third["E1"] = "Cost Code Level 2"
            third["F1"] = "Cost Code Level 1"
            third["G1"] = "Payment Details-Cost Code Level 3"
            third["H1"] = "Payment Details-Cost Code Level 2"
            third["I1"] = "Payment Details-Cost Code Level 1"
            third["J1"] = "Payment Company"
            third["M1"] = "Payment Details-Amount"
            third["A2"] = "REQ-C"
            third["B2"] = "Paid"
            third["C2"] = "07-40-0000 Roofing"
            third["J2"] = "Speed"
            third["K2"] = "Roofing"
            third["M2"] = 300
            third["S2"] = 75
            third["Z2"] = 300
            third["AK2"] = "Roofing details"
            third["AP2"] = "3 attachments"
            third["AP2"].hyperlink = "https://example.test/speed-c"
            third["BH2"] = "1049 Woodland AVE Menlo Park CA 95025"
            third["A3"] = "REQ-C-NOURL"
            third["B3"] = "Paid"
            third["AP3"] = "6 attachments"
            third["AO3"] = "wrong fallback count"
            wb.save(path)
            wb.close()

            expected = legacy_lark_ramp_transformer.analyze_workbook(path)
            actual, attachments = si.analyze_speed_lark_workbook_streaming(
                path,
                compatible_extra_sheets={},
            )

        self.assertEqual(actual, expected)
        self.assertEqual(
            {key: value.get("url") for key, value in attachments.items()},
            {
                "REQ-A": "https://example.test/speed-a",
                "REQ-A-NOURL": None,
                "REQ-B": "https://example.test/speed-b",
                "REQ-B-NOURL": None,
                "REQ-C": "https://example.test/speed-c",
                "REQ-C-NOURL": None,
            },
        )

    def test_speed_workbook_imports_compatible_future_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name, request_no, marker in [
                ("Construction Cost Request", "REQ-A", "H3"),
                ("Construction Cost Request（1）", "REQ-B", "Cost Code Detail"),
                (
                    "Construction Cost Request（1）（2）",
                    "REQ-C",
                    "Payment Details-Hard Cost Cost Code",
                ),
                ("Construction Cost Request（1）（3）", "REQ-D", "H3"),
            ]:
                ws = wb.create_sheet(sheet_name)
                ws.append(
                    ["Request No.", "Status", marker]
                    + [f"H{i}" for i in range(4, 130)]
                )
                ws.append([request_no, "Approved"] + [""] * 127)
            wb.save(path)

            rows = transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

        self.assertEqual(
            {row["request_no"] for row in rows},
            {"REQ-A", "REQ-B", "REQ-C", "REQ-D"},
        )

    def test_speed_workbook_rejects_unknown_future_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name, request_no in [
                ("Construction Cost Request", "REQ-A"),
                ("Construction Cost Request（1）", "REQ-B"),
                ("Construction Cost Request（1）（2）", "REQ-C"),
            ]:
                ws = wb.create_sheet(sheet_name)
                ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
                ws.append([request_no, "Approved"] + [""] * 127)
            extra = wb.create_sheet("New future table")
            extra.append(["Unknown", "Schema"])
            extra.append(["value", "value"])
            wb.save(path)

            with self.assertRaisesRegex(RuntimeError, "无法安全识别的新工作表"):
                transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

    def test_speed_workbook_rejects_duplicate_whole_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name in [
                "Construction Cost Request",
                "Construction Cost Request（1）",
                "Construction Cost Request（1）（2）",
            ]:
                ws = wb.create_sheet(sheet_name)
                ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
                ws.append(["REQ-SAME", "Approved"] + [""] * 127)
            wb.save(path)

            with self.assertRaisesRegex(RuntimeError, "内容完全重复"):
                transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

    def test_duplicate_request_numbers_preserve_one_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Construction Cost Request"
            ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            ws.append(["REQ-A", "Approved"] + [""] * 127)
            ws.append(["REQ-A", "Approved"] + [""] * 127)
            for sheet_name in [
                "Construction Cost Request（1）",
                "Construction Cost Request（1）（2）",
            ]:
                extra_ws = wb.create_sheet(sheet_name)
                extra_ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
            wb.save(path)

            rows = transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["record_key"], "speed_lark:request:req-a")
        self.assertEqual(rows[0]["status"], "Approved")

    def test_ramp_zip_imports_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "ramp.csv")
            with open(csv_path, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "Transaction Date,Intacct Project,Has Receipt,Receipts Link,Memo,"
                    "Intacct Category,Cost Code ID,Cost Code,User,Card Last 4,Merchant Name,Amount\n"
                )
                f.write(
                    "2026-05-31,789 Pine Ave,Yes,http://receipt,Material,"
                    "Supplies,04-02-0010,Concrete,Alice,1234,Store,300\n"
                )
            zip_path = os.path.join(tmp, "ramp.zip")
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.write(csv_path, "ramp.csv")

            rows = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                zip_path,
                form_key="other_ramp",
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_key"], SOURCE_RAMP)
        self.assertEqual(rows[0]["flow_type"], "Ramp")
        self.assertEqual(rows[0]["request_no"], "20260531")

    def test_ramp_cost_code_alias_and_column_order_produce_same_canonical_row(self):
        transaction_id = "ramp.11111111-2222-4333-8444-555555555555"
        receipt_url = "https://app.ramp.com/transactions/list/11111111-2222-4333-8444-555555555555"
        first_headers = [
            "Merchant Name",
            "Transaction Date",
            "Amount",
            "User",
            "Card Last 4",
            "Memo",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
        ]
        first_values = [
            "Store",
            "05/31/26",
            "300.00",
            "Alice",
            "1234",
            "Material",
            "789 Pine Ave",
            "Yes",
            receipt_url,
            "Supplies",
            "04-02-0010",
            "Concrete",
        ]
        second_headers = [
            "Sage Intacct Cost Code ID",
            "Sage Intacct Cost Code",
            "Amount",
            "Receipts Link",
            "Merchant Name",
            "Card Last 4",
            "Intacct Category",
            "Transaction Date",
            "Memo",
            "User",
            "Has Receipt",
            "Intacct Project",
            "External ID",
        ]
        second_values = [
            "04-02-0010",
            "Concrete",
            "300.00",
            receipt_url,
            "Store",
            "1234",
            "Supplies",
            "05/31/26",
            "Material",
            "Alice",
            "Yes",
            "789 Pine Ave",
            transaction_id,
        ]

        with tempfile.TemporaryDirectory() as tmp:
            first_path = os.path.join(tmp, "first.csv")
            second_path = os.path.join(tmp, "second.csv")
            for path, headers, values in (
                (first_path, first_headers, first_values),
                (second_path, second_headers, second_values),
            ):
                with open(path, "w", encoding="utf-8", newline="") as stream:
                    stream.write(",".join(headers) + "\n")
                    stream.write(",".join(values) + "\n")

            first = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                first_path,
                form_key="other_ramp",
            )[0]
            second = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                second_path,
                form_key="construction_ramp",
            )[0]

        self.assertEqual(first["canonical_fingerprint"], second["canonical_fingerprint"])
        self.assertTrue(first["record_key_provisional"])
        self.assertTrue(second["record_key_provisional"])
        self.assertEqual(first["desc_cost_code"], "04-02-0010 Concrete")
        self.assertEqual(first["desc_cost_code"], second["desc_cost_code"])
        self.assertEqual(first["sw_cost_code"], second["sw_cost_code"])

    def test_ramp_zip_normalizes_each_table_before_combining_rows(self):
        first_headers = [
            "Merchant Name",
            "Transaction Date",
            "Amount",
            "User",
            "Card Last 4",
            "Memo",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
        ]
        second_headers = [
            "Cost Code",
            "Amount",
            "Merchant Name",
            "Cost Code ID",
            "Receipts Link",
            "Transaction Date",
            "Intacct Project",
            "Memo",
            "Has Receipt",
            "User",
            "Intacct Category",
            "Card Last 4",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            first_path = os.path.join(tmp, "first.csv")
            second_path = os.path.join(tmp, "second.csv")
            with open(first_path, "w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(first_headers)
                writer.writerow(
                    [
                        "Store A",
                        "05/31/26",
                        "10",
                        "Alice",
                        "1111",
                        "First",
                        "Project A",
                        "Yes",
                        "https://example.test/a",
                        "Supplies",
                        "01-01",
                        "Concrete",
                    ]
                )
            with open(second_path, "w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(second_headers)
                writer.writerow(
                    [
                        "Steel",
                        "20",
                        "Store B",
                        "02-02",
                        "https://example.test/b",
                        "06/01/26",
                        "Project B",
                        "Second",
                        "No",
                        "Bob",
                        "Materials",
                        "2222",
                    ]
                )
            zip_path = os.path.join(tmp, "ramp.zip")
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.write(first_path, "a/first.csv")
                archive.write(second_path, "b/second.csv")

            rows = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                zip_path,
                form_key="other_ramp",
            )

        self.assertEqual(len(rows), 2)
        by_amount = {row["amount"]: row for row in rows}
        self.assertEqual(by_amount["10"]["desc_cost_code"], "01-01 Concrete")
        self.assertEqual(by_amount["20"]["desc_cost_code"], "02-02 Steel")
        self.assertEqual(by_amount["20"]["payee"], "Store B")

    def test_ramp_identical_rows_preserve_multiset_occurrences(self):
        headers = [
            "Transaction Date",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Memo",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
            "User",
            "Card Last 4",
            "Merchant Name",
            "Amount",
        ]
        values = [
            "2026-05-31",
            "Project A",
            "Yes",
            "https://example.test/repeated",
            "Same",
            "Supplies",
            "01-01",
            "Concrete",
            "Alice",
            "1111",
            "Store",
            "10.00",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "duplicates.csv")
            with open(path, "w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows([values, values, values])

            rows = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                path,
                form_key="other_ramp",
            )

        self.assertEqual(len(rows), 3)
        self.assertEqual(len({row["record_key"] for row in rows}), 3)
        self.assertEqual({row["occurrence_ordinal"] for row in rows}, {0})
        self.assertEqual(
            {row["provisional_occurrence_ordinal"] for row in rows},
            {1, 2, 3},
        )
        self.assertEqual({row["record_key_provisional"] for row in rows}, {True})
        self.assertEqual(len({row["line_fingerprint"] for row in rows}), 1)
        self.assertEqual(len({row["source_content_hash"] for row in rows}), 1)

    def test_ramp_alias_conflict_and_duplicate_header_fail_closed(self):
        base_headers = [
            "Transaction Date",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Memo",
            "Intacct Category",
            "Cost Code ID",
            "Sage Intacct Cost Code ID",
            "Cost Code",
            "User",
            "Card Last 4",
            "Merchant Name",
            "Amount",
        ]
        values = [
            "2026-05-31",
            "Project A",
            "Yes",
            "https://example.test/r",
            "Memo",
            "Supplies",
            "01-01",
            "02-02",
            "Concrete",
            "Alice",
            "1111",
            "Store",
            "10",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            conflict_path = os.path.join(tmp, "conflict.csv")
            duplicate_path = os.path.join(tmp, "duplicate.csv")
            for path, headers in (
                (conflict_path, base_headers),
                (duplicate_path, [*base_headers[:-1], "Merchant Name"]),
            ):
                with open(path, "w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(headers)
                    writer.writerow(values)

            with self.assertRaisesRegex(ValueError, "conflicting aliases"):
                transform_artifact_to_flow_rows(
                    SOURCE_RAMP,
                    conflict_path,
                    form_key="other_ramp",
                )
            with self.assertRaisesRegex(ValueError, "duplicate headers"):
                transform_artifact_to_flow_rows(
                    SOURCE_RAMP,
                    duplicate_path,
                    form_key="other_ramp",
                )

    def test_ramp_raw_provenance_is_not_part_of_record_identity(self):
        headers = [
            "Transaction Date",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Memo",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
            "User",
            "Card Last 4",
            "Merchant Name",
            "Amount",
        ]
        values = [
            "2026-05-31",
            "Project A",
            "Yes",
            "https://example.test/r",
            "Memo",
            "Supplies",
            "01-01",
            "Concrete",
            "Alice",
            "1111",
            "Store",
            "10",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            paths = [os.path.join(tmp, name) for name in ("one.csv", "renamed.csv")]
            for path in paths:
                with open(path, "w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(headers)
                    writer.writerow(values)
            first = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                paths[0],
                form_key="other_ramp",
            )[0]
            second = transform_artifact_to_flow_rows(
                SOURCE_RAMP,
                paths[1],
                form_key="other_ramp",
            )[0]

        self.assertEqual(first["record_key"], second["record_key"])
        self.assertEqual(first["source_content_hash"], second["source_content_hash"])
        first_raw = json.loads(first["raw_json"])
        second_raw = json.loads(second["raw_json"])
        self.assertNotEqual(
            first_raw["provenance"]["source_name"], second_raw["provenance"]["source_name"]
        )

    def test_payment_workbook_keeps_nonempty_row_without_request_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(
                [
                    "Request No.",
                    "Status",
                    "Level",
                    "Payment Details-project",
                    "Invoice/Receipt Attachments",
                    "Payment Details-Reason for payment",
                    "Cost Code",
                    "Payment Company",
                    "Confirm Total Amount",
                    "Payment Details-Amount",
                ]
            )
            ws.append([""] * 10)
            ws.append(
                [
                    "",
                    "Recalled",
                    "Project Expense (Soft Cost)",
                    "Unknown Project",
                    "",
                    "Retain source row",
                    "01-00-0010",
                    "Speed LLC",
                    25,
                    25,
                ]
            )
            wb.save(path)

            rows = transform_artifact_to_flow_rows(SOURCE_PAYMENT_LARK, path)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["request_no"], "")
        self.assertTrue(rows[0]["record_key"].startswith("payment_lark:fingerprint:"))
        self.assertEqual(rows[0]["status"], "Recalled")
        self.assertEqual(rows[0]["desc_project"], "Unknown Project")
        self.assertEqual(
            rows[0]["flow_type"], "Payment - Project Expense (Soft Cost)"
        )

    def test_payment_formula_attachment_url_is_backfilled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(["Request No.", "Level", "Invoice/Receipt Attachments"])
            ws.append(
                [
                    "202602130135",
                    "Entity Expense",
                    '==HYPERLINK("https://example.com/invoice.pdf","2 attachment(s)")',
                ]
            )
            wb.save(path)

            with patch(
                "costflow.integrations.source_ingestion.legacy_lark_ramp_transformer.analyze_workbook",
                return_value=[
                    {
                        "流程编号/时间": "202602130135",
                        "流程状态": "Under Review",
                        "流程是否有附件": "",
                        "流程附件URL": "",
                        "流程附件数量": "",
                    }
                ],
            ):
                rows = transform_artifact_to_flow_rows(SOURCE_PAYMENT_LARK, path)

        self.assertEqual(rows[0]["url"], "https://example.com/invoice.pdf")
        self.assertEqual(rows[0]["has_attachment"], "Yes")
        self.assertEqual(rows[0]["attachment_count"], "2")

    def test_download_mixin_lazily_resolves_missing_payment_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(["Request No.", "Level", "Invoice/Receipt Attachments"])
            ws.append(
                [
                    "202602130136",
                    "Entity Expense",
                    '==HYPERLINK("https://example.com/lazy.pdf","2 attachment(s)")',
                ]
            )
            wb.save(path)

            from costflow.app.controllers.download_controller import DownloadMixin

            class Stub(DownloadMixin):
                _costflow_db = None

            record = {
                "record_key": "payment_lark:request:202602130136",
                "source_key": SOURCE_PAYMENT_LARK,
                "source_artifact_path": path,
                "process_id": "202602130136",
                "link": "",
                "has_attachment": "无",
                "attachment_count": "2 attachment(s)",
            }

            url = Stub()._v2_resolve_record_link(record)

        self.assertEqual(url, "https://example.com/lazy.pdf")
        self.assertEqual(record["link"], "https://example.com/lazy.pdf")
        self.assertEqual(record["has_attachment"], "Yes")
        self.assertEqual(record["attachment_count"], 2)

    def test_download_mixin_resolves_payment_link_from_cloud_record_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(["Request No.", "Level", "Invoice/Receipt Attachments"])
            ws.append(
                [
                    "202602130137",
                    "Entity Expense",
                    '==HYPERLINK("https://example.com/v2.pdf","1 attachment(s)")',
                ]
            )
            wb.save(path)

            from costflow.app.controllers.download_controller import DownloadMixin

            class Stub(DownloadMixin):
                _costflow_db = None

            class V2Record:
                record_key = "payment_lark:request:202602130137"

                def __init__(self):
                    self.effective = {
                        "source_key": SOURCE_PAYMENT_LARK,
                        "source_artifact_path": path,
                        "request_no": "202602130137",
                        "url": "",
                        "attachment_count": "1 attachment(s)",
                    }

                def get(self, key, default=""):
                    return self.effective.get(key, default)

            record = V2Record()
            url = Stub()._v2_resolve_record_link(record)

            self.assertEqual(url, "https://example.com/v2.pdf")
            self.assertEqual(record.effective["url"], "https://example.com/v2.pdf")
            self.assertEqual(record.effective["has_attachment"], "Yes")
            self.assertEqual(record.effective["attachment_count"], "1")

    def test_build_worker_data_lazily_resolves_payment_links_before_batch_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(["Request No.", "Level", "Invoice/Receipt Attachments"])
            ws.append(
                [
                    "202602130138",
                    "Entity Expense",
                    '==HYPERLINK("https://example.com/batch.pdf","1 attachment(s)")',
                ]
            )
            wb.save(path)

            from costflow.app.controllers.download_controller import DownloadMixin

            class Combo:
                def currentData(self):
                    return "direct"

            class Stub(DownloadMixin):
                def __init__(self):
                    self._costflow_db = None
                    self.cmb_save_mode = Combo()

            record = {
                "record_key": "payment_lark:request:202602130138",
                "source_key": SOURCE_PAYMENT_LARK,
                "source_artifact_path": path,
                "process_id": "202602130138",
                "link": "",
                "attachment_count": "1 attachment(s)",
            }
            worker_data = Stub().build_worker_data([record])

            self.assertEqual(len(worker_data), 1)
            self.assertEqual(worker_data[0]["link"], "https://example.com/batch.pdf")

    def test_lark_attachment_count_text_is_normalized_and_marks_attached(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(["Request No.", "Level", "Invoice/Receipt Attachments"])
            ws.append(["202601300073", "Project Expense", "1 attachment(s)"])
            wb.save(path)

            with patch(
                "costflow.integrations.source_ingestion.legacy_lark_ramp_transformer.analyze_workbook",
                return_value=[
                    {
                        "流程编号/时间": "202601300073",
                        "流程状态": "Approved",
                        "流程是否有附件": "无",
                        "流程附件URL": "",
                        "流程附件数量": "1 attachment(s)",
                    }
                ],
            ):
                rows = transform_artifact_to_flow_rows(SOURCE_PAYMENT_LARK, path)

        self.assertEqual(rows[0]["has_attachment"], "Yes")
        self.assertEqual(rows[0]["attachment_count"], "1")

    def test_payment_internal_attachment_reference_backfills_count_to_flow_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "payment.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "Payment Request 2026"
            ws.append(["Request No.", "Level", "Invoice/Receipt Attachments"])
            ws.append(
                [
                    "202601300074",
                    "Project Expense",
                    "=HYPERLINK(\"#'Attachment Source'!$B\"&ROW("
                    "'Attachment Source'!$B2),'Attachment Source'!$B2)",
                ]
            )
            ref = wb.create_sheet("Attachment Source")
            ref["B2"] = "3 attachment(s)"
            wb.save(path)

            with patch(
                "costflow.integrations.source_ingestion.legacy_lark_ramp_transformer.analyze_workbook",
                return_value=[
                    {
                        "流程编号/时间": "202601300074",
                        "流程状态": "Approved",
                        "流程是否有附件": "无",
                        "流程附件URL": "",
                        "流程附件数量": "",
                    }
                ],
            ):
                rows = transform_artifact_to_flow_rows(SOURCE_PAYMENT_LARK, path)

        self.assertEqual(rows[0]["has_attachment"], "Yes")
        self.assertEqual(rows[0]["attachment_count"], "3")

    def test_lark_internal_attachment_reference_reads_display_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "speed.xlsx")
            wb = Workbook()
            wb.remove(wb.active)
            for sheet_name in [
                "Construction Cost Request",
                "Construction Cost Request（1）",
                "Construction Cost Request（1）（2）",
            ]:
                ws = wb.create_sheet(sheet_name)
                ws.append(["Request No.", "Status", "Invoice/Receipt Attachments"])
            ws = wb["Construction Cost Request"]
            ws.append(
                [
                    "REQ-COUNT",
                    "Approved",
                    "=HYPERLINK(\"#'Construction Cost Request'!$AP$2\","
                    "'Construction Cost Request'!$AP$2)",
                ]
            )
            ws["AP2"] = "2 attachment(s)"
            wb.save(path)

            attachments = load_lark_attachment_map(SOURCE_SPEED_LARK, path)

        self.assertEqual(attachments["REQ-COUNT"]["attachment_count"], "2")
        self.assertEqual(attachments["REQ-COUNT"].get("url") or "", "")


def test_ingest_source_artifact_uses_import_adapter_without_local_authority_writes(
    tmp_path, monkeypatch
):
    db = Database(str(tmp_path / "t-api.db"))
    rows = [
        {
            "record_key": "speed_lark:REQ-1",
            "source_key": SOURCE_SPEED_LARK,
            "request_no": "REQ-1",
            "amount": "100",
            "payee": "Vendor A",
            "source_row": 1,
            "updated_at": "1.0",
            "imported_at": "1.0",
        },
        {
            "record_key": "speed_lark:REQ-2",
            "source_key": SOURCE_SPEED_LARK,
            "request_no": "REQ-2",
            "amount": "200",
            "payee": "Vendor B",
            "source_row": 2,
            "updated_at": "1.0",
            "imported_at": "1.0",
        },
    ]
    captured = {}

    class _FakeAdapter:
        def import_file(self, **kwargs):
            captured.update(kwargs)
            return {"rows_imported": 2}

    monkeypatch.setattr(si, "transform_artifact_to_flow_rows", lambda *_args: rows)

    report = si.ingest_source_artifact(
        SOURCE_SPEED_LARK,
        str(tmp_path / "speed.xlsx"),
        db,
        import_adapter=_FakeAdapter(),
    )

    assert report.ok
    assert report.rows_imported == 2
    assert captured["source_key"] == SOURCE_SPEED_LARK
    assert captured["file_path"] == str(tmp_path / "speed.xlsx")
    assert db.fetchone("SELECT COUNT(*) AS n FROM flow_transactions")["n"] == 0
    assert (
        db.fetchone(
            "SELECT COUNT(*) AS n FROM data_source_meta WHERE source_key=?", (SOURCE_SPEED_LARK,)
        )["n"]
        == 0
    )
    db.close()


if __name__ == "__main__":
    unittest.main()

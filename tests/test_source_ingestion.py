import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from openpyxl import Workbook

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK
from costflow.integrations import legacy_lark_ramp_transformer
from costflow.integrations.source_ingestion import (
    load_lark_attachment_map,
    transform_artifact_to_flow_rows,
)


class SourceIngestionTest(unittest.TestCase):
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

    def test_direct_excel_path_is_sent_to_transformer_without_staging(self):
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
                return_value=[],
            ) as analyze:
                transform_artifact_to_flow_rows(SOURCE_SPEED_LARK, path)

        analyze.assert_called_once_with(path)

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

    def test_duplicate_request_numbers_get_distinct_record_keys(self):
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

        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["record_key"] for row in rows}), 2)
        self.assertTrue(any(":dup:" in row["record_key"] for row in rows))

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

            rows = transform_artifact_to_flow_rows(SOURCE_RAMP, zip_path)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_key"], SOURCE_RAMP)
        self.assertEqual(rows[0]["flow_type"], "Ramp")
        self.assertEqual(rows[0]["request_no"], "20260531")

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
                    '=HYPERLINK("https://example.com/invoice.pdf","invoice")',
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
        self.assertEqual(rows[0]["attachment_count"], "")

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


if __name__ == "__main__":
    unittest.main()

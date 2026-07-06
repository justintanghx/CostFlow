import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from openpyxl import Workbook

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK
from costflow.db import Database, FlowTransactionDAO, SettingsDAO
from costflow.integrations import legacy_lark_ramp_transformer
from costflow.integrations import source_ingestion as si
from costflow.integrations.source_ingestion import (
    load_lark_attachment_map,
    transform_artifact_to_flow_rows,
)
from costflow.services.source_change_service import SOURCE_ROW_ENTITY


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

    def test_download_mixin_resolves_payment_link_from_db_metadata_for_v2_record(self):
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

            db = Database(os.path.join(tmp, "costflow.db"))
            row = {key: "" for key in FlowTransactionDAO.COLUMNS}
            row.update(
                {
                    "record_key": "payment_lark:request:202602130137",
                    "source_key": SOURCE_PAYMENT_LARK,
                    "flow_type": "Payment - Entity Expense",
                    "request_no": "202602130137",
                    "has_attachment": "Yes",
                    "attachment_count": "1 attachment(s)",
                    "source_artifact_path": path,
                }
            )
            FlowTransactionDAO(db).replace_source(SOURCE_PAYMENT_LARK, [row])

            from costflow.app.controllers.download_controller import DownloadMixin

            class Stub(DownloadMixin):
                def __init__(self, db):
                    self._costflow_db = db

            class V2Record:
                record_key = "payment_lark:request:202602130137"

                def __init__(self):
                    self.effective = {
                        "request_no": "202602130137",
                        "url": "",
                        "attachment_count": "1 attachment(s)",
                    }

                def get(self, key, default=""):
                    return self.effective.get(key, default)

            record = V2Record()
            url = Stub(db)._v2_resolve_record_link(record)

            self.assertEqual(url, "https://example.com/v2.pdf")
            self.assertEqual(record.effective["url"], "https://example.com/v2.pdf")
            self.assertEqual(record.effective["has_attachment"], "Yes")
            self.assertEqual(record.effective["attachment_count"], "1")
            db.close()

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

            db = Database(os.path.join(tmp, "costflow.db"))
            row = {key: "" for key in FlowTransactionDAO.COLUMNS}
            row.update(
                {
                    "record_key": "payment_lark:request:202602130138",
                    "source_key": SOURCE_PAYMENT_LARK,
                    "flow_type": "Payment - Entity Expense",
                    "request_no": "202602130138",
                    "has_attachment": "Yes",
                    "attachment_count": "1 attachment(s)",
                    "source_artifact_path": path,
                }
            )
            FlowTransactionDAO(db).replace_source(SOURCE_PAYMENT_LARK, [row])

            from costflow.app.controllers.download_controller import DownloadMixin

            class Combo:
                def currentData(self):
                    return "direct"

            class Stub(DownloadMixin):
                def __init__(self, db):
                    self._costflow_db = db
                    self.cmb_save_mode = Combo()

            record = {
                "record_key": "payment_lark:request:202602130138",
                "process_id": "202602130138",
                "link": "",
                "attachment_count": "1 attachment(s)",
            }
            worker_data = Stub(db).build_worker_data([record])

            self.assertEqual(len(worker_data), 1)
            self.assertEqual(worker_data[0]["link"], "https://example.com/batch.pdf")
            db.close()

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


def test_ingest_source_artifact_stages_source_row_deltas_from_explicit_import(
    tmp_path, monkeypatch
):
    db = Database(str(tmp_path / "t.db"))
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
    SettingsDAO(db).set("sync.source_row_delta_enabled", "1")
    monkeypatch.setattr(si, "_IDENTITY_MIGRATE", False)
    monkeypatch.setattr(si, "_CONFLICT_DIAGNOSE", False)
    monkeypatch.setattr(si, "transform_artifact_to_flow_rows", lambda *_args: rows)

    report = si.ingest_source_artifact(SOURCE_SPEED_LARK, str(tmp_path / "speed.xlsx"), db)

    assert report.ok
    assert report.rows_imported == 2
    assert report.source_rows_queued == 2
    assert db.fetchone("SELECT COUNT(*) AS n FROM flow_transactions")["n"] == 2
    assert db.fetchone("SELECT COUNT(*) AS n FROM cloud_source_rows")["n"] == 2
    queued = db.fetchall(
        "SELECT entity_type, entity_key, payload_json FROM sync_queue ORDER BY entity_key"
    )
    assert [row["entity_type"] for row in queued] == [SOURCE_ROW_ENTITY, SOURCE_ROW_ENTITY]
    assert [row["entity_key"] for row in queued] == [
        "speed_lark:speed_lark:REQ-1",
        "speed_lark:speed_lark:REQ-2",
    ]
    assert all('"outbox_created_by": "user_action"' in row["payload_json"] for row in queued)
    db.close()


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
        def import_rows(self, **kwargs):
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
    assert captured["rows"][0]["record_key"] == "speed_lark:REQ-1"
    assert db.fetchone("SELECT COUNT(*) AS n FROM flow_transactions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM cloud_source_rows")["n"] == 0
    assert (
        db.fetchone(
            "SELECT COUNT(*) AS n FROM data_source_meta WHERE source_key=?", (SOURCE_SPEED_LARK,)
        )["n"]
        == 0
    )
    db.close()


if __name__ == "__main__":
    unittest.main()

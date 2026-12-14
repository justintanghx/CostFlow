import os
import tempfile
import unittest

from costflow.db import Database, FlowTransactionDAO, MasterDataMirrorDAO, SettingsDAO
from costflow.master_data_sync import FlowRecognitionService, sync_master_indexes_to_local
from costflow.project_map import Project, ProjectIndex, Vendor, VendorIndex
from costflow.schema import Record
from costflow.services import business_api_read_models as read_models


def make_project_index():
    return ProjectIndex(
        [
            Project("S1000-00", "2 Lowery Drive", door_number="2", is_parent=True),
            Project("S2000-00", "9 Oak Avenue", door_number="9", is_parent=True),
            Project("S3000-00", "9 Oak Street", door_number="9", is_parent=True),
            Project("S4000-00", "Hidden Door Project", door_number="77", is_parent=True),
        ]
    )


def make_vendor_index():
    return VendorIndex(
        [
            Vendor("V-100", "Supply Co"),
            Vendor("V-200", "Build Partners LLC"),
        ]
    )


class MasterDataSyncTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        self.addCleanup(self.cleanup_db)

    def cleanup_db(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def service(self):
        return FlowRecognitionService.from_indexes(make_project_index(), make_vendor_index())

    def test_sync_master_indexes_to_local_mirror_tables(self):
        result = sync_master_indexes_to_local(
            self.db,
            make_project_index(),
            make_vendor_index(),
            source_file_hash="hash-1",
            import_batch_id="batch-1",
        )
        dao = MasterDataMirrorDAO(self.db)

        self.assertEqual(result.project_count, 4)
        self.assertEqual(result.vendor_count, 2)
        self.assertEqual(dao.project_count("local"), 4)
        self.assertEqual(dao.vendor_count("local"), 2)

    def test_recognize_and_persist_all_populates_and_reports_progress(self):
        dao = FlowTransactionDAO(self.db)
        dao.replace_source(
            "ramp",
            [
                {
                    "record_key": "ramp:1",
                    "source_key": "ramp",
                    "source_row": 1,
                    "sw_project_addr": "2 Lowery Drive",
                    "payee": "Supply Co",
                    "request_no": "20260531",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        seen = []
        counts = self.service().recognize_and_persist_all(
            self.db, progress=lambda done, total: seen.append((done, total))
        )

        row = dao.all_rows()[0]
        self.assertEqual(row["recognized_project_name"], "2 Lowery Drive")
        self.assertEqual(row["recognized_project_state"], "confirmed")
        self.assertEqual(row["recognized_vendor_name"], "Supply Co")
        self.assertEqual(counts.get("project_confirmed"), 1)
        self.assertTrue(seen and seen[-1] == (1, 1))

    def test_recognize_and_persist_all_honours_abort(self):
        dao = FlowTransactionDAO(self.db)
        dao.replace_source(
            "ramp",
            [
                {
                    "record_key": "ramp:1",
                    "source_key": "ramp",
                    "source_row": 1,
                    "sw_project_addr": "2 Lowery Drive",
                    "request_no": "20260531",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        self.service().recognize_and_persist_all(self.db, should_abort=lambda: True)

        # Aborted before any persist → recognition columns stay empty.
        row = dao.all_rows()[0]
        self.assertIn(row["recognized_project_name"], (None, ""))

    def test_recovery_keeps_observed_captions_manual_clear_and_source_text(self):
        from costflow.services.runtime_presentation import flow_display_aliases

        dao = FlowTransactionDAO(self.db)
        payees = ["Build", "Hearth Supply, LLC.", "HEARTH SUPPLY LLC", "Build Partners LLC"]
        dao.replace_source("ramp", [
            {"source_key": "ramp", "source_row": i, "record_key": str(i), "payee": payee}
            for i, payee in enumerate(payees, 1)])
        dao.update_vendor_recognition("4", vendor_id="", vendor_name="", state="user", method="user", score=1.0)
        for _ in range(2):
            self.service().recognize_and_persist_all(self.db)
            rows = dao.all_rows()
            self.assertEqual([r["payee"] for r in rows], payees)
            self.assertEqual([r["recognized_vendor_id"] for r in rows], [""] * 4)
            self.assertEqual([r["recognized_vendor_name"] for r in rows],
                             ["Build", "Hearth Supply, LLC.", "Hearth Supply, LLC.", ""])
            self.assertEqual(rows[0]["recognized_vendor_state"], "suggested")
            for row in rows:
                self.assertEqual(flow_display_aliases({**row, "level": 0})["recognized_vendor_name"],
                                 row["recognized_vendor_name"])

    def test_supplier_policy_replaces_valid_stale_cache_in_sqlite_and_memory(self):
        from costflow.db import CellStateDAO
        from costflow.loader import hydrate_recognition_from_db, load_flow_transactions
        from costflow.master_data_sync import (
            load_vendors_from_db,
            recognize_vendors_if_missing,
            rerecognize_unmatched_vendors,
        )

        index = VendorIndex([Vendor("main", "Hefei Wu (WAWJ Construction)"), Vendor("old", "WAWJ")])
        index.supplier_rows = [
            {"vendor_id": "main", "vendor_name": index.all[0].name, "recognition_aliases": ["Confirmed alias"]},
            {"vendor_id": "old", "vendor_name": "WAWJ", "is_supplemental": True},
        ]
        sync_master_indexes_to_local(self.db, make_project_index(), index)
        restored = load_vendors_from_db(self.db)
        service = FlowRecognitionService.from_indexes(make_project_index(), restored)
        self.assertEqual(service.recognize_vendor({"payee": "Confirmed alias"}).vendor_id, "main")
        dao = FlowTransactionDAO(self.db)
        payees = ["WAWJ", "VEN0123 WAWJ", "Wuhefei", "WAWJ", "$1,000.00"]
        dao.replace_source("ramp", [
            {"source_key": "ramp", "source_row": i, "record_key": str(i), "payee": payee, "imported_at": 1}
            for i, payee in enumerate(payees, 1)])
        for i in range(1, 6):
            dao.update_vendor_recognition(str(i), vendor_id="old", vendor_name="WAWJ",
                                          state="manual" if i == 3 else "confirmed", method="old", score=1)
        records = load_flow_transactions(self.db).records
        CellStateDAO(self.db).upsert(records[0].record_id, "recognized_vendor_name", "old", source="refresh")
        CellStateDAO(self.db).upsert(records[3].record_id, "recognized_vendor_name", "")
        records = load_flow_transactions(self.db).records
        changed = rerecognize_unmatched_vendors(records, service.vendor_resolver, valid_vendor_ids={"old", "main"})
        self.assertEqual(changed, [records[0], records[1], records[4]])
        self.assertEqual([r.derived["recognized_vendor_id"] for r in records], ["main", "main", "old", "", ""])
        records = load_flow_transactions(self.db).records
        self.assertEqual(recognize_vendors_if_missing(self.db, restored, batch_size=1), 3)
        self.assertEqual(recognize_vendors_if_missing(self.db, restored, batch_size=2), 0)
        service.recognize_and_persist_all(self.db)
        hydrate_recognition_from_db(self.db, records)
        self.assertEqual([r.derived.get("recognized_vendor_name", "") for r in records],
                         [index.all[0].name, index.all[0].name, "WAWJ", "", ""])
        self.assertEqual([row["payee"] for row in dao.all_rows()], payees)

    def test_project_number_from_source_project_token_is_unmatched(self):
        result = self.service().recognize_project({"source_project_token": "S1000-00"})

        self.assertEqual(result.project_id, "")
        self.assertEqual(result.project_name, "")
        self.assertEqual(result.state, "unmatched")
        self.assertEqual(result.method, "none")

    def test_project_name_exact_match_from_record(self):
        record = Record(
            0,
            2,
            {},
            {"sw_project_addr": "2 Lowery Drive", "payee": ""},
            record_key="speed:1",
        )

        result = self.service().recognize_project(record.effective)

        self.assertEqual(result.project_id, "S1000-00")
        self.assertEqual(result.state, "confirmed")
        self.assertEqual(result.method, "exact_name")

    def test_project_address_and_door_matching_reuse_project_map_logic(self):
        service = self.service()

        norm_core = service.recognize_project({"sw_project_addr": "2 Lowery Dr Atherton"})
        door = service.recognize_project({"sw_project_addr": "77"})

        self.assertEqual(norm_core.project_id, "S1000-00")
        self.assertEqual(norm_core.method, "norm_core")
        self.assertEqual(door.project_id, "S4000-00")
        self.assertEqual(door.state, "suggested")
        self.assertEqual(door.method, "door")

    def test_project_unmatched_and_ambiguous_states(self):
        service = self.service()

        # Avoid generic tokens like "No Such Project": with rapidfuzz installed,
        # WRatio can spuriously match "Hidden Door Project" as suggested.
        unmatched = service.recognize_project({"sw_project_addr": "XYZZY Unknown Place"})
        ambiguous = service.recognize_project({"sw_project_addr": "9"})

        self.assertEqual(unmatched.state, "unmatched")
        self.assertEqual(unmatched.method, "none")
        self.assertEqual(ambiguous.state, "ambiguous")
        self.assertEqual(ambiguous.method, "ambiguous")

    def test_vendor_payee_recognition(self):
        result = self.service().recognize_vendor({"payee": "Supply Company LLC"})

        self.assertEqual(result.vendor_id, "V-100")
        self.assertEqual(result.vendor_name, "Supply Co")
        self.assertEqual(result.state, "confirmed")

    def test_flow_transaction_recognition_writes_cache_columns(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "speed:1",
                    "source_key": "speed_lark",
                    "request_no": "REQ-1",
                    "sw_project_addr": "2 Lowery Drive",
                    "payee": "Build Partners",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )

        results = self.service().recognize_flow_transactions(self.db)

        row = self.db.fetchone("SELECT * FROM flow_transactions WHERE record_key='speed:1'")
        self.assertEqual(len(results), 1)
        self.assertEqual(row["recognized_project_id"], "S1000-00")
        self.assertEqual(row["recognized_project_method"], "exact_name")
        self.assertEqual(row["recognized_vendor_id"], "V-200")
        self.assertEqual(row["recognized_vendor_state"], "confirmed")


if __name__ == "__main__":
    unittest.main()

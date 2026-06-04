import os
import tempfile
import unittest

from costflow.cost_code import CostCodeIndex
from costflow.db import Database, FlowTransactionDAO, SplitRowDAO
from costflow.project_map import ProjectIndex
from costflow.schema import Record, record_id_for_key
from costflow.services.split_cache import (
    SQLITE_FLOW_SOURCE,
    SplitCacheService,
    build_legacy_seq_to_source_row,
    compute_cache_fingerprint,
    compute_fingerprint,
    compute_source_revision,
)
from costflow.split_engine import SplitEngine, SplitRow


class SplitCacheServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "cache.db"))
        self.addCleanup(self.db.close)
        self.service = SplitCacheService(self.db)
        self.excel_path = os.path.join(self.tmp.name, "workbook.xlsx")
        with open(self.excel_path, "wb") as fh:
            fh.write(b"workbook-v1")

    def _engine_with_rows(self):
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        rows = [
            SplitRow(
                "1-L2-1",
                1,
                "1-L1",
                2,
                2,
                project_name="Project B",
                cost_code="04-02-0020",
                split_amount=200.0,
            ),
            SplitRow(
                "1-L1",
                1,
                None,
                1,
                0,
                project_name="Project A",
                cost_code="04-02-0010",
                split_amount=300.0,
            ),
            SplitRow(
                "1-L2-0",
                1,
                "1-L1",
                2,
                1,
                project_name="Project A",
                cost_code="04-02-0010",
                split_amount=100.0,
                warning_flags=["check"],
            ),
        ]
        engine.rows_by_record[1] = rows
        engine.all_rows = {row.row_id: row for row in rows}
        return engine

    def test_compute_fingerprint_is_stable_and_missing_file_is_empty(self):
        first = compute_fingerprint(self.excel_path)
        second = compute_fingerprint(self.excel_path)

        self.assertEqual(first, second)
        self.assertTrue(first)
        self.assertEqual(compute_fingerprint(os.path.join(self.tmp.name, "missing.xlsx")), "")

    def test_status_tracks_fresh_and_stale_workbook_fingerprint(self):
        fingerprint = compute_fingerprint(self.excel_path)
        engine = self._engine_with_rows()

        self.assertFalse(self.service.status(self.excel_path).fresh)
        self.service.store_all(self.excel_path, fingerprint, engine)
        self.assertTrue(self.service.status(self.excel_path).fresh)

        with open(self.excel_path, "ab") as fh:
            fh.write(b"-changed")
        self.assertFalse(self.service.status(self.excel_path).fresh)

    def test_store_load_and_hydrate_round_trip_preserves_ordered_rows(self):
        fingerprint = compute_fingerprint(self.excel_path)
        engine = self._engine_with_rows()

        written = self.service.store_all(self.excel_path, fingerprint, engine)
        rows = self.service.load_all()
        restored = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        restored.hydrate_from_db_rows(rows)

        self.assertEqual(written, 3)
        self.assertEqual(
            [row.row_id for row in restored.rows_by_record[1]], ["1-L1", "1-L2-0", "1-L2-1"]
        )
        self.assertEqual(restored.all_rows["1-L2-0"].warning_flags, ["check"])
        self.assertEqual(restored.all_rows["1-L2-1"].split_amount, 200.0)

    def test_sqlite_source_revision_stable_and_changes_on_import(self):
        first = compute_source_revision(self.db, SQLITE_FLOW_SOURCE)
        self.assertTrue(first)
        self.assertEqual(first, compute_source_revision(self.db, SQLITE_FLOW_SOURCE))

        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "rev-test-1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "imported_at": 100.0,
                    "amount": 10,
                }
            ],
        )
        second = compute_source_revision(self.db, SQLITE_FLOW_SOURCE)
        self.assertNotEqual(first, second)

        status = self.service.status(SQLITE_FLOW_SOURCE)
        self.assertTrue(status.fingerprint)
        self.assertFalse(status.fresh)

    def test_status_uses_sqlite_revision_not_file_stat(self):
        fp = compute_cache_fingerprint(self.db, SQLITE_FLOW_SOURCE)
        self.assertTrue(fp)
        self.service.store_all(SQLITE_FLOW_SOURCE, fp, self._engine_with_rows())
        self.assertTrue(self.service.status(SQLITE_FLOW_SOURCE).fresh)

    def test_try_hydrate_loads_persisted_rows(self):
        fp = compute_cache_fingerprint(self.db, SQLITE_FLOW_SOURCE)
        engine = self._engine_with_rows()
        self.service.store_all(SQLITE_FLOW_SOURCE, fp, engine)
        restored = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        hydrated = self.service.try_hydrate(restored)
        self.assertEqual(hydrated, 3)
        self.assertIn(1, restored.rows_by_record)

    def test_store_all_clear_first_keeps_user_modified_rows(self):
        SplitRowDAO(self.db).upsert_one(
            {
                "row_id": "99-L1",
                "record_id": 99,
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "project_name": "Manual",
                "cost_code": "manual",
                "split_amount": 1.0,
                "is_user_modified": True,
            }
        )

        self.service.store_all(
            self.excel_path, compute_fingerprint(self.excel_path), self._engine_with_rows()
        )
        row_ids = {row["row_id"] for row in self.service.load_all()}

        self.assertIn("99-L1", row_ids)
        self.assertIn("1-L1", row_ids)

    def test_clear_auto_rows_drops_auto_keeps_user_edits(self):
        # A user-edited row + auto rows from the engine.
        SplitRowDAO(self.db).upsert_one(
            {
                "row_id": "99-L1",
                "record_id": 99,
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "project_name": "Manual",
                "cost_code": "manual",
                "split_amount": 1.0,
                "is_user_modified": True,
            }
        )
        self.service.store_all(
            self.excel_path, compute_fingerprint(self.excel_path), self._engine_with_rows()
        )
        before = {row["row_id"] for row in self.service.load_all()}
        self.assertIn("99-L1", before)
        self.assertIn("1-L1", before)

        removed = self.service.clear_auto_rows()

        self.assertGreaterEqual(removed, 1)
        # Stale auto rows gone (would otherwise mis-attach to wrong flow rows);
        # the user's manual edit is preserved.
        self.assertEqual({row["row_id"] for row in self.service.load_all()}, {"99-L1"})

    def test_try_hydrate_remaps_legacy_record_id_via_record_key(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "legacy-key-1",
                    "source_key": "speed_lark",
                    "source_row": 1001,
                    "imported_at": 1.0,
                    "request_no": "REQ-1001",
                    "amount": 10,
                }
            ],
        )
        SplitRowDAO(self.db).upsert_one(
            {
                "row_id": "0-L1",
                "record_id": 0,
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "project_name": "P1",
                "cost_code": "04-02-0010",
                "split_amount": 10.0,
            }
        )
        self.db.execute(
            "UPDATE split_rows SET record_key=? WHERE row_id=?",
            ("legacy-key-1", "0-L1"),
        )
        restored = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        rid = record_id_for_key("legacy-key-1")
        records = [
            Record(
                record_id=rid,
                excel_row=2,
                raw={"request_no": "REQ-1001"},
                effective={"request_no": "REQ-1001"},
                record_key="legacy-key-1",
            )
        ]
        hydrated = self.service.try_hydrate(restored, records)
        self.assertEqual(hydrated, 1)
        # The persisted row carried record_id=0 but record_key="legacy-key-1";
        # it must remap to the current hash-based id, not the stale 0.
        self.assertIn(rid, restored.rows_by_record)

    def test_build_legacy_seq_to_source_row_skips_blank_request_no(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "skip-me",
                    "source_key": "speed_lark",
                    "source_row": 5,
                    "imported_at": 1.0,
                    "request_no": "",
                    "amount": 1,
                },
                {
                    "record_key": "keep-me",
                    "source_key": "speed_lark",
                    "source_row": 42,
                    "imported_at": 2.0,
                    "request_no": "REQ-42",
                    "amount": 2,
                },
            ],
        )
        seq_map = build_legacy_seq_to_source_row(self.db)
        self.assertEqual(seq_map.get(0), 42)
        self.assertNotIn(5, seq_map.values())


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import unittest

from costflow.cost_code import CostCodeIndex
from costflow.db import Database, SplitRowDAO
from costflow.project_map import ProjectIndex
from costflow.services.split_cache import SplitCacheService, compute_fingerprint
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


if __name__ == "__main__":
    unittest.main()

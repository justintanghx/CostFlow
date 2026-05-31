import os
import tempfile
import unittest

from costflow.db import (
    SCHEMA_VERSION,
    CellStateDAO,
    Database,
    FlowTransactionDAO,
    SettingsDAO,
    SplitRowDAO,
    open_db,
)


class DatabaseLightTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.addCleanup(self.cleanup_db)

    def cleanup_db(self):
        try:
            db = getattr(self, "db", None)
            if db is not None:
                db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def test_open_db_creates_current_schema_and_settings_roundtrip(self):
        self.db = open_db(self.db_path)

        row = self.db.fetchone("SELECT value FROM schema_meta WHERE key='version'")
        self.assertEqual(row["value"], str(SCHEMA_VERSION))

        settings = SettingsDAO(self.db)
        self.assertEqual(settings.get("missing", "fallback"), "fallback")
        settings.set("theme", "dark")
        self.assertEqual(settings.get("theme"), "dark")

    def test_cell_state_user_override_is_not_downgraded_by_refresh(self):
        self.db = Database(self.db_path)
        dao = CellStateDAO(self.db)

        dao.upsert(1, "remark", "user value", source="user")
        dao.upsert(1, "remark", "refresh value", source="refresh")
        overrides = dao.all_overrides()

        self.assertEqual(overrides[(1, "remark")].value, "user value")
        self.assertTrue(overrides[(1, "remark")].is_user_modified)
        self.assertTrue(dao.is_user_modified(1, "remark"))

    def test_split_row_dao_replace_upsert_delete_and_ordering(self):
        self.db = Database(self.db_path)
        dao = SplitRowDAO(self.db)

        dao.replace_for_record(
            1,
            [
                {
                    "row_id": "1-L1",
                    "level": 1,
                    "sort_order": 0,
                    "project_name": "P",
                    "cost_code": "C",
                    "split_amount": 300.0,
                },
                {
                    "row_id": "1-L2-0",
                    "parent_row_id": "1-L1",
                    "level": 2,
                    "sort_order": 1,
                    "project_name": "P",
                    "cost_code": "C",
                    "split_amount": 100.0,
                },
            ],
        )
        dao.upsert_one(
            {
                "row_id": "1-L2-1",
                "record_id": 1,
                "parent_row_id": "1-L1",
                "level": 2,
                "sort_order": 2,
                "project_name": "P2",
                "cost_code": "C2",
                "split_amount": 200.0,
                "split_basis": "手工",
                "warning_flags": ["warn"],
                "is_user_modified": True,
            }
        )

        rows = dao.for_record(1)
        self.assertEqual([r["row_id"] for r in rows], ["1-L1", "1-L2-0", "1-L2-1"])
        self.assertEqual(rows[-1]["warning_flags"], '["warn"]')

        dao.delete("1-L1")
        self.assertEqual(dao.for_record(1), [])

    def test_flow_transaction_dao_replaces_one_source_only(self):
        self.db = Database(self.db_path)
        dao = FlowTransactionDAO(self.db)

        dao.replace_source(
            "speed_lark",
            [
                {
                    "record_key": "speed:1",
                    "source_key": "speed_lark",
                    "request_no": "REQ-1",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        dao.replace_source(
            "ramp",
            [
                {
                    "record_key": "ramp:1",
                    "source_key": "ramp",
                    "request_no": "20260531",
                    "imported_at": 2,
                    "updated_at": 2,
                }
            ],
        )
        dao.replace_source(
            "speed_lark",
            [
                {
                    "record_key": "speed:2",
                    "source_key": "speed_lark",
                    "request_no": "REQ-2",
                    "imported_at": 3,
                    "updated_at": 3,
                }
            ],
        )

        rows = dao.all_rows()
        self.assertEqual({row["record_key"] for row in rows}, {"speed:2", "ramp:1"})
        self.assertEqual(dao.count(), 2)


if __name__ == "__main__":
    unittest.main()

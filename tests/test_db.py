import os
import sqlite3
import tempfile
import unittest

import pytest

from costflow.db import (
    SCHEMA_VERSION,
    AuditLogDAO,
    CellStateDAO,
    ConflictLogDAO,
    Database,
    FlowTransactionDAO,
    SettingsDAO,
    SplitRowDAO,
    SyncQueueDAO,
    open_db,
)

pytestmark = pytest.mark.db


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

    def test_v24_login_sync_permission_schema(self):
        # Phase 0 (登录/权限/同步 大批): schema v24 adds username/department to
        # cloud_profiles and the cloud_sessions (online users + device) and
        # cloud_permission_rules (granular permissions) tables. (Renumbered from the
        # planned v23 → v24 on merge: main's v23 went to 修复批 条23.) Re-open idempotent.
        self.assertGreaterEqual(SCHEMA_VERSION, 24)
        self.db = open_db(self.db_path)
        profile_cols = {r["name"] for r in self.db.fetchall("PRAGMA table_info(cloud_profiles)")}
        self.assertIn("username", profile_cols)
        self.assertIn("department", profile_cols)
        tables = {
            r["name"] for r in self.db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertIn("cloud_sessions", tables)
        self.assertIn("cloud_permission_rules", tables)
        session_cols = {r["name"] for r in self.db.fetchall("PRAGMA table_info(cloud_sessions)")}
        for col in (
            "session_id",
            "user_id",
            "device_name",
            "machine_id",
            "last_seen_at",
            "is_online",
        ):
            self.assertIn(col, session_cols)
        # the freshly migrated DB is stamped at the current schema version
        self.assertEqual(
            str(SCHEMA_VERSION),
            self.db.fetchone("SELECT value FROM schema_meta WHERE key='version'")["value"],
        )

    def test_v18_cost_code_recognition_columns_and_contract_overrides(self):
        # 动态成本大改造 M0: schema v18 adds the per-split-row 识别Cost Code columns
        # and the cloud_contract_row_overrides table; re-open stays idempotent.
        self.db = open_db(self.db_path)
        split_cols = {r["name"] for r in self.db.fetchall("PRAGMA table_info(split_rows)")}
        for col in (
            "recognized_cost_code",
            "recognized_cost_code_state",
            "recognized_cost_code_desc",
        ):
            self.assertIn(col, split_cols)
        tables = {
            r["name"] for r in self.db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertIn("cloud_contract_row_overrides", tables)
        # ledger tables are reused (already in schema), not recreated
        self.assertIn("cloud_contract_ledger", tables)
        self.assertIn("cloud_contract_ledger_lines", tables)
        # idempotent: re-running the schema ensure (what every open does) must not
        # error and must keep the columns
        self.db._ensure_current_schema()
        split_cols2 = {r["name"] for r in self.db.fetchall("PRAGMA table_info(split_rows)")}
        self.assertIn("recognized_cost_code", split_cols2)

    def test_open_db_creates_current_schema_and_settings_roundtrip(self):
        self.db = open_db(self.db_path)

        row = self.db.fetchone("SELECT value FROM schema_meta WHERE key='version'")
        self.assertEqual(row["value"], str(SCHEMA_VERSION))

        settings = SettingsDAO(self.db)
        self.assertEqual(settings.get("missing", "fallback"), "fallback")
        settings.set("theme", "dark")
        self.assertEqual(settings.get("theme"), "dark")

    def test_source_row_index_keeps_record_key_backfill_off_full_scan(self):
        """The v15/v16 record_key backfill runs on every open via
        ``_ensure_current_schema``; without an index on
        ``flow_transactions.source_row`` it full-scans flow_transactions per
        split row (38k x 26k) and stalls startup for minutes. Guard that the
        index exists and the backfill uses it instead of a SCAN."""
        self.db = open_db(self.db_path)

        indexes = {
            row["name"] for row in self.db.fetchall("PRAGMA index_list('flow_transactions')")
        }
        self.assertIn("idx_flow_transactions_source_row", indexes)

        plan = self.db.fetchall(
            """
            EXPLAIN QUERY PLAN
            UPDATE split_rows SET record_key = (
                SELECT ft.record_key FROM flow_transactions ft
                WHERE ft.source_row = split_rows.record_id LIMIT 1)
            WHERE (record_key IS NULL OR record_key = '')
              AND EXISTS (SELECT 1 FROM flow_transactions ft
                          WHERE ft.source_row = split_rows.record_id)
            """
        )
        detail = " | ".join(str(row["detail"]) for row in plan)
        # The correlated subquery must SEARCH ft via the index, never SCAN it.
        self.assertIn("idx_flow_transactions_source_row", detail)
        self.assertNotIn("SCAN ft", detail)

    def test_reopen_does_not_clobber_hash_record_id_to_source_row(self):
        """Regression (Q1): the legacy v16 migration used to rewrite
        ``split_rows.record_id`` to ``flow_transactions.source_row`` on every
        open. After the Q1 fix record_id is a stable hash of record_key, so that
        clobber broke the split↔flow join (and re-collided across sources) on
        every launch. A hash-keyed split row must survive a reopen unchanged."""
        from costflow.schema import record_id_for_key

        self.db = Database(self.db_path)
        key = "speed_lark:request:202511030038"
        rid = record_id_for_key(key)
        self.assertNotEqual(rid, 20113)
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": key,
                    "source_key": "speed_lark",
                    "source_row": 20113,
                    "request_no": "202511030038",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        self.db.execute(
            """
            INSERT INTO split_rows(
                row_id, record_id, record_key, level, sort_order,
                project_name, split_amount, updated_at
            ) VALUES(?,?,?,?,?,?,?,1)
            """,
            (f"{rid}-L1", rid, key, 1, 0, "1585", 100.0),
        )
        self.db.close()

        # Reopen → triggers _migrate → _ensure_current_schema → _apply_v16.
        self.db = Database(self.db_path)
        row = self.db.fetchone("SELECT record_id FROM split_rows WHERE row_id=?", (f"{rid}-L1",))
        self.assertEqual(int(row["record_id"]), rid)  # NOT clobbered to 20113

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

    def test_migrates_v11_flow_transactions_to_phase1_schema(self):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO schema_meta(key, value) VALUES('version', '11')")
            conn.execute(
                """
                CREATE TABLE flow_transactions (
                    record_key TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL,
                    request_no TEXT,
                    imported_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    raw_json TEXT
                )
                """
            )
            conn.execute(
                """
                INSERT INTO flow_transactions(
                    record_key, source_key, request_no, imported_at, updated_at, raw_json
                ) VALUES('speed:1', 'speed_lark', 'REQ-1', 1, 1, '{}')
                """
            )
            conn.commit()
        finally:
            conn.close()

        self.db = Database(self.db_path)

        version = self.db.fetchone("SELECT value FROM schema_meta WHERE key='version'")
        flow_columns = {
            row["name"] for row in self.db.fetchall("PRAGMA table_info(flow_transactions)")
        }
        tables = {
            row["name"]
            for row in self.db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")
        }

        self.assertEqual(version["value"], str(SCHEMA_VERSION))
        self.assertIn("recognized_project_id", flow_columns)
        self.assertIn("recognized_vendor_score", flow_columns)
        self.assertIn("cloud_project_master", tables)
        self.assertIn("cloud_vendor_mapping", tables)
        self.assertIn("sync_queue", tables)
        self.assertIn("audit_log", tables)
        self.assertIn("conflict_log", tables)
        row = self.db.fetchone("SELECT request_no FROM flow_transactions")
        self.assertEqual(row["request_no"], "REQ-1")

    def test_flow_transaction_recognition_cache_columns_roundtrip(self):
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

        dao.update_recognition_cache(
            "speed:1",
            project_id="P-100",
            project_name="100 Main",
            project_state="confirmed",
            project_method="exact_id",
            project_score=1.0,
            vendor_id="V-200",
            vendor_name="Supply Co",
            vendor_state="suggested",
            vendor_method="fuzzy",
            vendor_score=0.82,
        )

        row = self.db.fetchone("SELECT * FROM flow_transactions WHERE record_key='speed:1'")
        self.assertEqual(row["recognized_project_id"], "P-100")
        self.assertEqual(row["recognized_project_state"], "confirmed")
        self.assertEqual(row["recognized_vendor_name"], "Supply Co")
        self.assertAlmostEqual(row["recognized_vendor_score"], 0.82)

    def test_sync_queue_writes_pending_items_and_tracks_status(self):
        self.db = Database(self.db_path)
        dao = SyncQueueDAO(self.db)

        queue_id = dao.enqueue(
            entity_type="project_mapping",
            entity_key="token:main",
            action="upsert",
            payload={"project_id": "P-100"},
        )
        pending = dao.pending()

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], queue_id)
        self.assertEqual(pending[0]["payload"]["project_id"], "P-100")
        envelope = pending[0]["payload"]["_change_envelope"]
        self.assertEqual(envelope["entity"], "project_mapping")
        self.assertEqual(envelope["primary_key"], {"entity_key": "token:main"})
        self.assertEqual(envelope["patch"], {"project_id": "P-100"})
        self.assertEqual(envelope["action"], "project_mapping.upsert")

        dao.mark_failed(queue_id, "offline")
        failed = dao.pending()[0]
        self.assertEqual(failed["attempts"], 1)
        self.assertEqual(failed["last_error"], "offline")

        dao.mark_done(queue_id)
        self.assertEqual(dao.pending(), [])

    def test_audit_log_is_append_only(self):
        self.db = Database(self.db_path)
        dao = AuditLogDAO(self.db)

        first_id = dao.append(
            entity_type="project_mapping",
            entity_key="token:main",
            field_key="project_id",
            old_value="",
            new_value="P-100",
            action="insert",
            created_by="tester",
        )
        second_id = dao.append(
            entity_type="project_mapping",
            entity_key="token:main",
            field_key="project_id",
            old_value="P-100",
            new_value="P-101",
            action="update",
            created_by="tester",
        )

        rows = dao.for_entity("project_mapping", "token:main")
        self.assertEqual([row["id"] for row in rows], [first_id, second_id])
        self.assertEqual([row["new_value"] for row in rows], ["P-100", "P-101"])

    def test_conflict_log_records_and_resolves_conflicts(self):
        self.db = Database(self.db_path)
        dao = ConflictLogDAO(self.db)

        conflict_id = dao.append(
            entity_type="project_profile",
            entity_key="P-100",
            field_key="cost_owner",
            local_value="Alice",
            remote_value="Bob",
        )
        unresolved = dao.unresolved()

        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["id"], conflict_id)

        dao.resolve(conflict_id, resolution="local", resolved_by="tester")
        self.assertEqual(dao.unresolved(), [])


if __name__ == "__main__":
    unittest.main()

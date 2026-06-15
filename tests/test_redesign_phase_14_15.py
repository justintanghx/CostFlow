import os
import sqlite3
import tempfile
import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import SCHEMA_VERSION, AuditLogDAO, ConflictLogDAO, Database, FlowTransactionDAO
from costflow.services.analysis_views import UnifiedAnalysisPresenter
from costflow.services.permissions import (
    ROLE_EDITOR,
    ROLE_GUEST,
    STATUS_ACTIVE,
    PermissionService,
    ProjectPermission,
)
from costflow.services.project_views import CostSummaryPresenter, FormulaLineage
from costflow.services.right_click_actions import (
    ACTION_AI_ANALYZE,
    ACTION_DOWNLOAD,
    ACTION_TRANSLATE,
    DownloadResult,
    RightClickActionService,
    SelectionResolver,
)
from costflow.services.source_versioning import SourceVersionService


class RedesignPhase1415Test(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def create_user(self, user_id, roles):
        self.db.execute(
            """
            INSERT OR REPLACE INTO cloud_profiles(
                user_id, org_id, display_name, email, status, created_at, updated_at
            ) VALUES(?, 'local', ?, ?, ?, '1', '1')
            """,
            (user_id, user_id, f"{user_id}@example.test", STATUS_ACTIVE),
        )
        PermissionService(self.db).set_roles(user_id, set(roles))

    def sample_rows(self):
        lineage = FormulaLineage(
            "summary_paid_amount",
            "Paid Amount",
            "sum(leaf split_amount)",
            100,
            {"leaf_split_count": 1},
            included_record_keys=("rk1",),
            included_split_row_ids=("1-L1",),
        )
        return [
            {
                "row_id": "1-L1",
                "record_id": 1,
                "values": {
                    "record_key": "rk1",
                    "source_key": "speed_lark",
                    "request_no": "REQ-1",
                    "project_id": "P1",
                    "flow_url": "https://example.test/1",
                    "flow_reason": "install framing",
                    "summary_paid_amount": 100,
                    "override_pending_cost": 50,
                },
                "lineage": {"summary_paid_amount": lineage},
            },
            {
                "row_id": "2-L1",
                "record_id": 2,
                "values": {
                    "record_key": "rk2",
                    "source_key": "ramp",
                    "request_no": "REQ-2",
                    "project_id": "P2",
                    "flow_url": "https://example.test/2",
                    "flow_reason": "paint",
                },
            },
        ]

    def test_phase14_selection_resolver_modes(self):
        resolver = SelectionResolver()
        rows = self.sample_rows()

        single = resolver.resolve(
            view_key="flow",
            rows=rows,
            selected_cells=[("1-L1", "flow_reason")],
            anchor=("1-L1", "flow_reason"),
        )
        self.assertEqual(single.cells[0].display_text, "install framing")
        self.assertEqual(single.affected_record_keys, ("rk1",))

        multi = resolver.resolve(
            view_key="flow",
            rows=rows,
            selected_ranges=[(["1-L1", "2-L1"], ["flow_reason", "request_no"])],
        )
        self.assertEqual(len(multi.cells), 4)
        self.assertEqual(multi.affected_record_keys, ("rk1", "rk2"))

        ctrl = resolver.resolve(
            view_key="flow",
            rows=rows,
            ctrl_selected_cells=[("1-L1", "flow_reason"), ("2-L1", "flow_reason")],
        )
        self.assertEqual([cell.record_key for cell in ctrl.cells], ["rk1", "rk2"])

        selected_rows = resolver.resolve(
            view_key="flow", rows=rows, selected_row_ids=["1-L1", "2-L1"]
        )
        self.assertEqual(selected_rows.affected_record_keys, ("rk1", "rk2"))

    def test_phase14_translate_download_ai_and_permissions(self):
        rows = self.sample_rows()
        context = SelectionResolver().resolve(
            view_key="flow",
            rows=rows,
            selected_cells=[("1-L1", "flow_reason")],
            selected_row_ids=["1-L1"],
        )
        downloader = MockDownloader()
        ai_provider = MockAIProvider()
        service = RightClickActionService(
            self.db,
            translator=lambda text: f"ZH:{text}",
            downloader=downloader,
            ai_provider=ai_provider,
        )

        translated = service.translate_selection(context)
        self.assertTrue(translated.allowed)
        self.assertEqual(
            translated.payload["translations"][0]["translated_text"], "ZH:install framing"
        )
        self.assertIsNone(
            self.db.fetchone(
                "SELECT value FROM cell_state WHERE record_id=1 AND column='flow_reason'"
            )
        )
        self.assertEqual(
            self.db.fetchone("SELECT COUNT(*) AS n FROM translation_cache")["n"],
            len(context.cells),
        )

        download_context = SelectionResolver().resolve(
            view_key="flow",
            rows=rows,
            selected_row_ids=["1-L1"],
        )
        downloaded = service.download_selection(download_context)
        self.assertTrue(downloaded.allowed)
        self.assertEqual(downloader.requests[0].record_key, "rk1")
        self.assertTrue(self.db.fetchone("SELECT * FROM downloads_index WHERE record_id=1"))

        analyzed = service.ai_analyze_selection(context)
        self.assertTrue(analyzed.allowed)
        payload = ai_provider.payloads[0]
        self.assertEqual(payload["record_key"], "rk1")
        self.assertEqual(payload["source_key"], "speed_lark")
        self.assertEqual(payload["request_no"], "REQ-1")
        self.assertEqual(payload["row_id"], "1-L1")
        self.assertEqual(payload["field_key"], "flow_reason")
        self.assertEqual(payload["selected_text"], "install framing")

        self.create_user("guest", {ROLE_GUEST})
        PermissionService(self.db).set_project_permission(
            ProjectPermission("guest", "P1", can_view=True)
        )
        denied = service.translate_selection(context, user_id="guest", write_back=True)
        self.assertFalse(denied.allowed)

        self.create_user("editor", {ROLE_EDITOR})
        # 权限重做(owner 2026-06-16): 查看「只读非隐藏」对编辑者始终放行(P1 / P2 都能 AI 分析)。
        self.assertTrue(service.ai_analyze_selection(context, user_id="editor").allowed)
        p2_context = SelectionResolver().resolve(
            view_key="flow",
            rows=rows,
            selected_cells=[("2-L1", "flow_reason")],
        )
        self.assertTrue(service.ai_analyze_selection(p2_context, user_id="editor").allowed)
        # 但「写回」类编辑受可编辑范围约束: 圈定仅 P1 → P1 可写回翻译, 范围外 P2 只读。
        PermissionService(self.db).set_edit_scope("editor", project_ids=["P1"])
        self.assertTrue(
            service.translate_selection(context, user_id="editor", write_back=True).allowed
        )
        self.assertFalse(
            service.translate_selection(p2_context, user_id="editor", write_back=True).allowed
        )

        actions = {
            action.action_id: action.allowed for action in service.available_actions(context)
        }
        self.assertTrue(actions[ACTION_TRANSLATE])
        self.assertTrue(actions[ACTION_DOWNLOAD])
        self.assertTrue(actions[ACTION_AI_ANALYZE])

    def test_phase14_modify_details_manual_formula_override_and_conflict(self):
        rows = self.sample_rows()
        AuditLogDAO(self.db).append(
            entity_type="flow_transaction",
            entity_key="rk1",
            field_key="flow_reason",
            old_value="old",
            new_value="new",
            action="update",
            created_by="tester",
        )
        ConflictLogDAO(self.db).append(
            entity_type="flow_transaction",
            entity_key="rk1",
            field_key="flow_reason",
            local_value="local",
            remote_value="remote",
        )
        self.db.execute(
            """
            INSERT INTO cloud_project_cost_overrides(
                org_id, project_id, field_key, override_value, default_value_at_edit,
                reason, created_at, updated_at
            ) VALUES('local', 'P1', 'override_pending_cost', '50', '40', 'manual', '1', '1')
            """
        )
        AuditLogDAO(self.db).append(
            entity_type="project_cost_override",
            entity_key="P1:override_pending_cost",
            field_key="override_pending_cost",
            old_value="40",
            new_value="50",
            action="upsert",
            created_by="tester",
        )
        service = RightClickActionService(self.db)

        manual = SelectionResolver().resolve(
            view_key="flow",
            rows=rows,
            selected_cells=[("1-L1", "flow_reason")],
            anchor=("1-L1", "flow_reason"),
        )
        manual_details = service.modify_details(manual)
        self.assertEqual(manual_details.payload["details"]["kind"], "manual")
        self.assertEqual(len(manual_details.payload["details"]["audit_history"]), 1)
        self.assertEqual(len(manual_details.payload["details"]["conflicts"]), 1)

        formula = SelectionResolver().resolve(
            view_key="cost_summary",
            rows=rows,
            selected_cells=[("1-L1", "summary_paid_amount")],
            anchor=("1-L1", "summary_paid_amount"),
        )
        formula_details = service.modify_details(formula)
        self.assertEqual(formula_details.payload["details"]["kind"], "formula")
        self.assertEqual(
            formula_details.payload["details"]["lineage"]["included_record_keys"],
            ("rk1",),
        )

        override = SelectionResolver().resolve(
            view_key="cost_summary",
            rows=rows,
            selected_cells=[("1-L1", "override_pending_cost")],
            anchor=("1-L1", "override_pending_cost"),
        )
        override_details = service.modify_details(override)
        self.assertEqual(override_details.payload["details"]["kind"], "override")
        self.assertEqual(override_details.payload["details"]["default_value"], "40")
        self.assertEqual(override_details.payload["details"]["override_value"], "50")
        self.assertEqual(len(override_details.payload["details"]["audit_history"]), 1)

    def test_phase15_migration_empty_old_and_idempotent(self):
        self.assertEqual(
            self.db.fetchone("SELECT value FROM schema_meta WHERE key='version'")["value"],
            str(SCHEMA_VERSION),
        )
        self.assertTrue(
            self.db.fetchone("SELECT name FROM sqlite_master WHERE name='cloud_profiles'")
        )

        old_handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        old_path = old_handle.name
        old_handle.close()
        self.addCleanup(lambda: _remove_db_files(old_path))
        conn = sqlite3.connect(old_path)
        try:
            conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO schema_meta(key, value) VALUES('version', '13')")
            conn.execute(
                """
                CREATE TABLE flow_transactions (
                    record_key TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL,
                    request_no TEXT,
                    imported_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

        old_db = Database(old_path)
        old_db.close()
        reopened = Database(old_path)
        try:
            tables = {
                row["name"]
                for row in reopened.fetchall("SELECT name FROM sqlite_master WHERE type='table'")
            }
            columns = {
                row["name"] for row in reopened.fetchall("PRAGMA table_info(flow_transactions)")
            }
            self.assertIn("cloud_source_version_records", tables)
            self.assertIn("cloud_report_versions", tables)
            self.assertIn("cloud_user_project_permissions", tables)
            self.assertIn("audit_log", tables)
            self.assertIn("recognized_project_id", columns)
            self.assertEqual(
                reopened.fetchone("SELECT value FROM schema_meta WHERE key='version'")["value"],
                str(SCHEMA_VERSION),
            )
        finally:
            reopened.close()

    def test_phase15_local_services_without_supabase_and_large_leaf_rollup(self):
        SourceVersionService(self.db).latest_fingerprints("speed_lark")
        service = RightClickActionService(self.db, translator=lambda text: text)
        context = SelectionResolver().resolve(
            view_key="flow",
            rows=self.sample_rows(),
            selected_cells=[("1-L1", "flow_reason")],
        )
        self.assertTrue(service.translate_selection(context, user_id="local").allowed)

        self.seed_large_rollup()
        summary = CostSummaryPresenter(self.db).build_view()
        p1 = next(row for row in summary.confirmed_rows if row.row_key == "P1")
        self.assertEqual(p1.values["summary_paid_amount"], 100.0)

        analysis = UnifiedAnalysisPresenter(
            self.db,
            CostCodeIndex([CostCodeEntry("01-00-0010", "labor")]),
        ).build_cost_code_view()
        self.assertEqual(analysis.rows[0].values["split_amount"], 100.0)

    def seed_large_rollup(self):
        self.db.execute(
            """
            INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at)
            VALUES('local', 'P1', 'Project One', '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, project_type, cost_owner, area_type,
                main_living_area, created_at, updated_at
            ) VALUES('local', 'P1', 'Type A', 'Alice', 'building_area', 100, '1', '1')
            """
        )
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "request_no": "REQ-1",
                    "sw_cost_code": "01-00-0010",
                    "recognized_project_id": "P1",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        for row in (
            ("1-L1", 1, None, 1, 0, "P1", "01-00-0010", 100),
            ("1-L2-1", 1, "1-L1", 2, 1, "P1", "01-00-0010", 60),
            ("1-L2-2", 1, "1-L1", 2, 2, "P1", "01-00-0010", 40),
        ):
            self.db.execute(
                """
                INSERT INTO split_rows(
                    row_id, record_id, parent_row_id, level, sort_order,
                    project_name, cost_code, split_amount, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,1)
                """,
                row,
            )
        # 让流程「计入动态」, 成本汇总照常统计该叶子(本用例测大额叶子 rollup, 非动态过滤)。
        self.db.execute("UPDATE flow_transactions SET flow_type='Speed Lark', status='Approved'")


class MockDownloader:
    def __init__(self):
        self.requests = ()

    def download(self, requests):
        self.requests = requests
        return tuple(
            DownloadResult(request, f"C:/tmp/{request.record_key}.pdf", "success")
            for request in requests
        )


class MockAIProvider:
    def __init__(self):
        self.payloads = ()

    def analyze(self, payloads):
        self.payloads = payloads
        return {"ok": True}


def _remove_db_files(path):
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    unittest.main()

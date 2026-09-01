"""Tests for writing in-memory split rows into SQLite."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace

from costflow.db import Database, FlowTransactionDAO, SettingsDAO
from costflow.schema import record_id_for_key
from costflow.services import business_api_read_models as read_models
from costflow.services.scoped_views import SCOPE_PROJECT_ID_KEY, Scope, ScopedViewService
from costflow.services.split_cache import persist_engine_splits
from costflow.split_engine import SplitRow


class SplitPersistTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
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

    def test_persist_engine_splits_enables_scoped_flow_view(self):
        self.db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', 'S0014', 'Atherton', '1', '1')
            """
        )
        dao = FlowTransactionDAO(self.db)
        dao.replace_source(
            "speed_lark",
            [
                {
                    "record_key": "s0014-1",
                    "source_key": "speed_lark",
                    "source_row": 14001,
                    "amount": 1500,
                }
            ],
        )
        dao.update_project_recognition(
            "s0014-1",
            project_id="S0014",
            project_name="Atherton",
            state="confirmed",
            method="exact_id",
            score=1.0,
        )
        rid = record_id_for_key("s0014-1")
        engine = SimpleNamespace(
            rows_by_record={
                rid: [
                    SplitRow(
                        row_id="s0014-L1",
                        record_id=rid,
                        parent_row_id=None,
                        level=1,
                        sort_order=0,
                        project_name="S0014",
                        split_amount=1500.0,
                    )
                ]
            }
        )
        written = persist_engine_splits(self.db, engine, [rid])
        self.assertEqual(written, 1)

        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.services.analysis_views import UnifiedAnalysisPresenter

        presenter = UnifiedAnalysisPresenter(
            self.db,
            CostCodeIndex([CostCodeEntry("01-00-0010", "labor")]),
        )
        scoped_flow = ScopedViewService(self.db).analysis_view(
            Scope(SCOPE_PROJECT_ID_KEY, "S0014"),
            presenter,
            "build_flow_view",
        )
        child_amounts = [
            child.values.get("split_amount") for row in scoped_flow.rows for child in row.children
        ]
        self.assertEqual(child_amounts, [1500.0])

    def test_empty_record_scope_persists_nothing(self):
        from costflow.db import SplitRowDAO

        rid = record_id_for_key("must-not-persist")
        engine = SimpleNamespace(
            rows_by_record={
                rid: [
                    SplitRow(
                        row_id="must-not-persist-L1",
                        record_id=rid,
                        parent_row_id=None,
                        level=1,
                        sort_order=0,
                        project_name="Project One",
                        split_amount=99.0,
                    )
                ]
            }
        )

        self.assertEqual(persist_engine_splits(self.db, engine, []), 0)
        self.assertEqual(SplitRowDAO(self.db).all_rows(), [])

    def test_scoped_workbench_empty_scope_never_persists_all_engine_rows(self):
        from costflow.app.main_window import MainWindow
        from costflow.services.scoped_views import Scope

        rid = record_id_for_key("out-of-scope")
        engine = SimpleNamespace(
            rows_by_record={
                rid: [
                    SplitRow(
                        row_id="out-of-scope-L1",
                        record_id=rid,
                        parent_row_id=None,
                        level=1,
                        sort_order=0,
                        project_name="Other Project",
                        split_amount=50.0,
                    )
                ]
            }
        )
        calls = []
        window = MainWindow.__new__(MainWindow)
        window._costflow_db = self.db
        window._costflow_records = []
        window._costflow_split_engine = engine
        window._costflow_split_cache = SimpleNamespace(
            update_for_records=lambda *args: calls.append(args)
        )
        window._costflow_excel_path = "local-recovery.xlsx"
        window._v2_record_ids_matching_scope = lambda _scope: set()
        window._v2_record_ids_from_engine_for_scope = lambda _scope, _engine: (set(), {})

        window._v2_prepare_scoped_workbench_data(Scope("project_id", "missing"))

        self.assertEqual(calls, [])

    def test_recognition_fields_round_trip(self):
        # 1C-2: per-split-row recognition columns survive persist → reload.
        from costflow.cost_code import CostCodeIndex
        from costflow.db import SplitRowDAO
        from costflow.project_map import ProjectIndex
        from costflow.split_engine import SplitEngine

        rid = record_id_for_key("rec-rec")
        engine = SimpleNamespace(
            rows_by_record={
                rid: [
                    SplitRow(
                        row_id="rec-L2-0",
                        record_id=rid,
                        parent_row_id="rec-L1",
                        level=2,
                        sort_order=1,
                        project_name="924 Magnolia Dr",
                        split_amount=100.0,
                        recognized_project_id="S0138",
                        recognized_project_state="confirmed",
                        recognized_project_name="924 Magnolia Dr",
                    )
                ]
            }
        )
        persist_engine_splits(self.db, engine, [rid])

        rows = SplitRowDAO(self.db).all_rows()
        eng2 = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        eng2.hydrate_from_db_rows(rows)
        r = eng2.all_rows["rec-L2-0"]
        self.assertEqual(r.recognized_project_id, "S0138")
        self.assertEqual(r.recognized_project_state, "confirmed")
        self.assertEqual(r.recognized_project_name, "924 Magnolia Dr")

    def test_project_pick_display_number_resolves_by_name(self):
        from costflow.cost_code import CostCodeIndex
        from costflow.project_map import Project, ProjectIndex
        from costflow.split_engine import SplitEngine

        engine = SplitEngine(
            ProjectIndex(
                [
                    Project(
                        project_id="project-hidden-uid",
                        name="924 Magnolia Dr",
                        project_number="S0138",
                    )
                ]
            ),
            CostCodeIndex([]),
        )

        resolved = engine._resolve_pick("S0138  924 Magnolia Dr")

        self.assertEqual(resolved.project_id, "project-hidden-uid")
        self.assertEqual(resolved.method, "exact_name")

    def test_cost_code_recognition_fields_round_trip(self):
        # 动态成本大改造 M0: per-split-row 识别Cost Code columns survive persist → reload.
        from costflow.cost_code import CostCodeIndex
        from costflow.db import SplitRowDAO
        from costflow.project_map import ProjectIndex
        from costflow.split_engine import SplitEngine

        rid = record_id_for_key("rec-cc")
        engine = SimpleNamespace(
            rows_by_record={
                rid: [
                    SplitRow(
                        row_id="rec-cc-L3-0",
                        record_id=rid,
                        parent_row_id="rec-cc-L1",
                        level=3,
                        sort_order=1,
                        project_name="924 Magnolia Dr",
                        cost_code="04-42-0010",
                        split_amount=100.0,
                        recognized_cost_code="04-42-0010",
                        recognized_cost_code_state="suggested",
                        recognized_cost_code_desc="Framing",
                    )
                ]
            }
        )
        persist_engine_splits(self.db, engine, [rid])

        rows = SplitRowDAO(self.db).all_rows()
        eng2 = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        eng2.hydrate_from_db_rows(rows)
        r = eng2.all_rows["rec-cc-L3-0"]
        self.assertEqual(r.recognized_cost_code, "04-42-0010")
        self.assertEqual(r.recognized_cost_code_state, "suggested")
        self.assertEqual(r.recognized_cost_code_desc, "Framing")

    def test_record_ids_matching_scope_uses_record_key_hash(self):
        from costflow.app.main_window import MainWindow
        from costflow.services.scoped_views import SCOPE_PROJECT_ID_KEY, Scope

        self.db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', 'S0014', 'Atherton', '1', '1')
            """
        )
        dao = FlowTransactionDAO(self.db)
        dao.replace_source(
            "speed_lark",
            [
                {
                    "record_key": "s0014-scope",
                    "source_key": "speed_lark",
                    "source_row": 14099,
                    "amount": 10,
                }
            ],
        )
        dao.update_project_recognition(
            "s0014-scope",
            project_id="S0014",
            project_name="Atherton",
            state="confirmed",
            method="exact_id",
            score=1.0,
        )
        window = MainWindow.__new__(MainWindow)
        window._costflow_db = self.db
        scope = Scope(SCOPE_PROJECT_ID_KEY, "S0014")
        record_ids = window._v2_record_ids_matching_scope(scope)
        self.assertIn(record_id_for_key("s0014-scope"), record_ids)

    def test_record_ids_matching_scope_uses_multi_project_leaf_identity(self):
        from costflow.app.main_window import MainWindow
        from costflow.services.scoped_views import SCOPE_PROJECT_ID_KEY, Scope

        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
        self.db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', 'P2', 'Project Two', '1', '1')
            """
        )
        window = MainWindow.__new__(MainWindow)
        window._costflow_db = self.db
        window._v2_cloud_projection_rows_for_runtime = lambda: (
            (
                {
                    "record_key": "mixed-project-flow",
                    "is_leaf": False,
                    "recognized_project_id": "P2",
                    "recognized_project_name": "Project Two",
                },
                {
                    "record_key": "mixed-project-flow",
                    "is_leaf": True,
                    # Organization projections expose the record-derived project
                    # ID here; the leaf's own authoritative identity remains in
                    # recognized_project_name.
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project Two",
                },
            ),
            "api_live",
        )
        window._v2_resolve_project_id_for_token = (
            lambda token, project_ids: "P2"
            if token == "Project Two" and "P2" in project_ids
            else ""
        )

        record_ids = window._v2_record_ids_matching_scope(
            Scope(SCOPE_PROJECT_ID_KEY, "P2")
        )

        self.assertEqual(record_ids, {record_id_for_key("mixed-project-flow")})

    def test_sync_recognition_enables_scoped_flow_view_without_prior_flow_recognition(self):
        self.db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', 'S0014', 'Atherton', '1', '1')
            """
        )
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "s0014-addr",
                    "source_key": "speed_lark",
                    "source_row": 14002,
                    "recognized_project_id": "",
                    "recognized_project_state": "",
                    "amount": 2200,
                }
            ],
        )
        rid = record_id_for_key("s0014-addr")
        engine = SimpleNamespace(
            rows_by_record={
                rid: [
                    SplitRow(
                        row_id="s0014-addr-L1",
                        record_id=rid,
                        parent_row_id=None,
                        level=1,
                        sort_order=0,
                        project_name="561 Walsh Rd",
                        split_amount=2200.0,
                    )
                ]
            }
        )
        persist_engine_splits(self.db, engine, [rid])
        FlowTransactionDAO(self.db).update_project_recognition(
            "s0014-addr",
            project_id="S0014",
            project_name="Atherton",
            state="confirmed",
            method="scoped_open",
            score=1.0,
        )

        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.services.analysis_views import UnifiedAnalysisPresenter

        presenter = UnifiedAnalysisPresenter(
            self.db,
            CostCodeIndex([CostCodeEntry("01-00-0010", "labor")]),
        )
        scoped_flow = ScopedViewService(self.db).analysis_view(
            Scope(SCOPE_PROJECT_ID_KEY, "S0014"),
            presenter,
            "build_flow_view",
        )
        child_amounts = [
            child.values.get("split_amount") for row in scoped_flow.rows for child in row.children
        ]
        self.assertEqual(child_amounts, [2200.0])

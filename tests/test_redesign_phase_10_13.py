import os
import tempfile
import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import Database, FlowTransactionDAO, SettingsDAO
from costflow.schema import record_id_for_key
from costflow.services.analysis_views import UnifiedAnalysisPresenter
from costflow.services.permissions import (
    ACTION_EDIT_BUSINESS,
    ACTION_MANAGE_PERMISSIONS,
    ACTION_MANAGE_SYSTEM_CONFIG,
    ACTION_REMOVE_SUPER_ADMIN,
    ACTION_VIEW,
    ROLE_ADMIN,
    ROLE_EDITOR,
    ROLE_GUEST,
    ROLE_SPECIAL_EDITOR,
    ROLE_SUPER_ADMIN,
    STATUS_ACTIVE,
    PermissionService,
    ProjectPermission,
)
from costflow.services.scoped_views import (
    SCOPE_COST_OWNER_KEY,
    SCOPE_PROJECT_ID_KEY,
    SCOPE_PROJECT_TYPE_KEY,
    Scope,
    ScopedViewService,
    scoped_column_view_key,
)


class RedesignPhase1013Test(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        SettingsDAO(self.db).set("cloud.business_api_read_models", "0")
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

    def create_user(self, user_id, roles, status=STATUS_ACTIVE):
        self.db.execute(
            """
            INSERT OR REPLACE INTO cloud_profiles(
                user_id, org_id, display_name, email, status, created_at, updated_at
            ) VALUES(?, 'local', ?, ?, ?, '1', '1')
            """,
            (user_id, user_id, f"{user_id}@example.test", status),
        )
        PermissionService(self.db).set_roles(user_id, set(roles))

    def seed_projects(self):
        for project_id, name, project_type, owner in (
            ("P1", "Project One", "Type A", "Alice"),
            ("P2", "Project Two", "Type B", "Bob"),
            ("P3", "Project Three", "Type A", "Alice"),
        ):
            self.db.execute(
                """
                INSERT INTO cloud_project_master(
                    org_id, project_id, project_name, created_at, updated_at
                ) VALUES('local', ?, ?, '1', '1')
                """,
                (project_id, name),
            )
            self.db.execute(
                """
                INSERT INTO cloud_project_profile(
                    org_id, project_id, project_type, cost_owner, area_type,
                    main_living_area, main_garage_area, created_at, updated_at
                ) VALUES('local', ?, ?, ?, 'building_area', 100, 10, '1', '1')
                """,
                (project_id, project_type, owner),
            )

    def seed_flow_data(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "request_no": "2026-06-01 REQ",
                    "flow_type": "payment",
                    "status": "paid",
                    "sw_project_addr": "P1",
                    "sw_cost_code": "01-00-0010",
                    "payee": "Raw Vendor",
                    "amount": "100",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": 1,
                    "updated_at": 1,
                },
                {
                    "record_key": "2",
                    "source_key": "speed_lark",
                    "source_row": 2,
                    "request_no": "2026-06-02 REQ",
                    "flow_type": "payment",
                    "status": "paid",
                    "sw_project_addr": "P2",
                    "sw_cost_code": "01-00-0020",
                    "amount": "200",
                    "recognized_project_id": "P2",
                    "recognized_project_name": "Project Two",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": 2,
                    "updated_at": 2,
                },
            ],
        )
        for row_id, record_key, project_id, code, amount in (
            ("1-L1", "1", "P1", "01-00-0010", 100),
            ("2-L1", "2", "P2", "01-00-0020", 200),
        ):
            self.db.execute(
                """
                INSERT INTO split_rows(
                    row_id, record_id, record_key, level, sort_order, project_name,
                    cost_code, split_amount, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,1)
                """,
                (row_id, record_id_for_key(record_key), record_key, 1, 0, project_id, code, amount),
            )

    def test_phase10_permission_roles_and_reasons(self):
        service = PermissionService(self.db)
        for user_id, roles in (
            ("super", {ROLE_SUPER_ADMIN}),
            ("admin", {ROLE_ADMIN}),
            ("special", {ROLE_SPECIAL_EDITOR}),
            ("editor", {ROLE_EDITOR}),
        ):
            self.create_user(user_id, roles)
        self.assertTrue(service.check("super", ACTION_MANAGE_SYSTEM_CONFIG).allowed)
        self.assertFalse(service.check("admin", ACTION_REMOVE_SUPER_ADMIN).allowed)
        self.assertFalse(service.check("admin", ACTION_MANAGE_SYSTEM_CONFIG).allowed)
        self.assertTrue(service.check("special", ACTION_EDIT_BUSINESS).allowed)
        self.assertFalse(service.check("special", ACTION_MANAGE_PERMISSIONS).allowed)

        # 权限重做(owner 2026-06-16): 编辑者默认可编辑全部(无范围限制)。
        self.assertTrue(
            service.check("editor", ACTION_EDIT_BUSINESS, scope={"project_id": "P1"}).allowed
        )
        self.assertTrue(
            service.check("editor", ACTION_EDIT_BUSINESS, scope={"project_id": "P2"}).allowed
        )
        # 给编辑者圈定可编辑范围 = 仅 P1 → P1 可改, 范围外 P2 只读。
        service.set_edit_scope("editor", project_ids=["P1"])
        self.assertTrue(
            service.check("editor", ACTION_EDIT_BUSINESS, scope={"project_id": "P1"}).allowed
        )
        denied = service.check("editor", ACTION_EDIT_BUSINESS, scope={"project_id": "P2"})
        self.assertFalse(denied.allowed)
        self.assertIn("只读", denied.reason)

    def test_phase10_guest_requires_approval_and_is_read_only(self):
        service = PermissionService(self.db)
        request_id = service.submit_account_request(
            email="guest@example.test",
            display_name="Guest User",
            user_id="guest",
        )
        service.set_roles("guest", {ROLE_GUEST})
        self.assertFalse(service.check("guest", ACTION_VIEW, scope={"project_id": "P1"}).allowed)

        service.approve_account_request(request_id, approved_by="admin")
        service.set_project_permission(ProjectPermission("guest", "P1", can_view=True))
        self.assertTrue(service.check("guest", ACTION_VIEW, scope={"project_id": "P1"}).allowed)
        self.assertFalse(
            service.check("guest", ACTION_EDIT_BUSINESS, scope={"project_id": "P1"}).allowed
        )

    def test_scoped_cost_summary_excludes_unconfirmed_rows(self):
        self.seed_projects()
        self.seed_flow_data()
        self.db.execute(
            """
            INSERT INTO split_rows(
                row_id, record_id, level, sort_order, project_name,
                cost_code, split_amount, updated_at
            ) VALUES('99-L1', 99, 1, 99, 'Unknown Token', '', 50, 1)
            """
        )
        # 让流程「计入动态」, 使成本汇总照常统计(本用例测作用域/未确认行排除, 非动态过滤)。
        self.db.execute("UPDATE flow_transactions SET flow_type='Speed Lark', status='Approved'")
        from costflow.services.project_views import CostSummaryFilter, CostSummaryPresenter
        from costflow.views.presenter import build_cost_summary_rows

        all_rows = build_cost_summary_rows(self.db, include_unconfirmed=True)
        scoped_rows = build_cost_summary_rows(
            self.db,
            filters=CostSummaryFilter(project_ids=frozenset({"P1"})),
            include_unconfirmed=False,
        )
        full_view = CostSummaryPresenter(self.db).build_view(
            CostSummaryFilter.empty(),
            include_unconfirmed=True,
        )
        scoped_view = CostSummaryPresenter(self.db).build_view(
            CostSummaryFilter(project_ids=frozenset({"P1"})),
            include_unconfirmed=False,
        )
        self.assertTrue(any(row.section == "unconfirmed" for row in full_view.rows))
        self.assertFalse(any(row.section == "unconfirmed" for row in scoped_view.rows))
        self.assertTrue(any(str(row.row_id).startswith("summary-unconfirmed:") for row in all_rows))
        self.assertFalse(
            any(str(row.row_id).startswith("summary-unconfirmed:") for row in scoped_rows)
        )
        self.assertEqual(
            {str(row.cells.get("summary_project_id") or "") for row in scoped_rows},
            {"P1"},
        )

    def test_scoped_flow_view_after_split_rows_for_project(self):
        self.seed_projects()
        self.seed_flow_data()
        service = ScopedViewService(self.db)
        presenter = UnifiedAnalysisPresenter(
            self.db,
            CostCodeIndex([CostCodeEntry("01-00-0010", "labor")]),
        )
        scoped_flow = service.analysis_view(
            Scope(SCOPE_PROJECT_ID_KEY, "P1"),
            presenter,
            "build_flow_view",
        )
        child_project_ids = {
            child.values["project_id"] for row in scoped_flow.rows for child in row.children
        }
        self.assertEqual(child_project_ids, {"P1"})

    def test_project_ids_for_scope_uses_ui_overrides_when_profile_scope_blank(self):
        import json

        from costflow.db import SettingsDAO
        from costflow.services.project_views import CostSummaryFilter, CostSummaryPresenter

        self.seed_projects()
        self.db.execute(
            """
            UPDATE cloud_project_profile
            SET cost_owner='', project_type=''
            WHERE org_id='local'
            """
        )
        SettingsDAO(self.db).set(
            "analysis_overrides",
            json.dumps(
                {
                    "summary-P1": {
                        "summary_project_id": "P1",
                        "summary_cost_owner": "Alice",
                        "summary_project_type": "Type A",
                    }
                },
                ensure_ascii=False,
            ),
        )
        service = ScopedViewService(self.db)
        owner_scope = Scope(SCOPE_COST_OWNER_KEY, "Alice")
        type_scope = Scope(SCOPE_PROJECT_TYPE_KEY, "Type A")
        self.assertEqual(service.project_ids_for_scope(owner_scope), {"P1"})
        self.assertEqual(service.project_ids_for_scope(type_scope), {"P1"})
        owner_view = CostSummaryPresenter(self.db).build_view(
            CostSummaryFilter(cost_owners=frozenset({"Alice"}))
        )
        self.assertEqual(
            {row.values["summary_project_id"] for row in owner_view.confirmed_rows},
            {"P1"},
        )

    def test_phase13_scoped_views_and_permissions_reuse_presenters(self):
        self.seed_projects()
        self.seed_flow_data()
        service = ScopedViewService(self.db)

        owner_view = service.cost_summary(Scope(SCOPE_COST_OWNER_KEY, "Alice"))
        self.assertEqual(
            {row.values["summary_project_id"] for row in owner_view.confirmed_rows},
            {"P1", "P3"},
        )
        type_view = service.cost_summary(Scope(SCOPE_PROJECT_TYPE_KEY, "Type B"))
        self.assertEqual(
            {row.values["summary_project_id"] for row in type_view.confirmed_rows},
            {"P2"},
        )
        multi_owner_view = service.cost_summary(
            Scope(SCOPE_COST_OWNER_KEY, "Alice", ("Alice", "Bob"))
        )
        self.assertEqual(
            {row.values["summary_project_id"] for row in multi_owner_view.confirmed_rows},
            {"P1", "P2", "P3"},
        )
        multi_type_view = service.cost_summary(
            Scope(SCOPE_PROJECT_TYPE_KEY, "Type A", ("Type A", "Type B"))
        )
        self.assertEqual(
            {row.values["summary_project_id"] for row in multi_type_view.confirmed_rows},
            {"P1", "P2", "P3"},
        )
        project_view = service.cost_summary(Scope(SCOPE_PROJECT_ID_KEY, "P1"))
        self.assertEqual(len(project_view.confirmed_rows), 1)

        presenter = UnifiedAnalysisPresenter(
            self.db,
            CostCodeIndex(
                [
                    CostCodeEntry("01-00-0010", "labor"),
                    CostCodeEntry("01-00-0020", "material"),
                ]
            ),
        )
        scoped_flow = service.filter_analysis_view(
            presenter.build_flow_view(), Scope(SCOPE_PROJECT_ID_KEY, "P1")
        )
        child_project_ids = {
            child.values["project_id"] for row in scoped_flow.rows for child in row.children
        }
        self.assertEqual(child_project_ids, {"P1"})
        multi_scoped_flow = service.filter_analysis_view(
            presenter.build_flow_view(),
            Scope(SCOPE_PROJECT_TYPE_KEY, "Type A", ("Type A", "Type B")),
        )
        multi_child_project_ids = {
            child.values["project_id"] for row in multi_scoped_flow.rows for child in row.children
        }
        self.assertEqual(multi_child_project_ids, {"P1", "P2"})
        scoped_supplier = service.filter_analysis_view(
            presenter.build_supplier_view(), Scope(SCOPE_PROJECT_ID_KEY, "P1")
        )
        self.assertTrue(scoped_supplier.rows)
        scoped_cost_code = service.filter_analysis_view(
            presenter.build_cost_code_view(), Scope(SCOPE_PROJECT_ID_KEY, "P1")
        )
        self.assertTrue(scoped_cost_code.rows)

        self.create_user("editor", {ROLE_EDITOR})
        # 权限重做: 编辑者圈定可编辑范围 = 仅 P1; Alice 名下含 P1+P3 → P3 范围外 → 整体不可编辑。
        PermissionService(self.db).set_edit_scope("editor", project_ids=["P1"])
        denied = service.can_edit_scope("editor", Scope(SCOPE_COST_OWNER_KEY, "Alice"))
        self.assertFalse(denied.allowed)

        from costflow.views.grid_columns import ViewMode

        self.assertEqual(
            scoped_column_view_key(Scope(SCOPE_PROJECT_ID_KEY, "P1"), ViewMode.FLOW),
            "scoped:project_id:P1:flow",
        )

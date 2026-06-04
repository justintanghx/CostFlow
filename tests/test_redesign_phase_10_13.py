import os
import tempfile
import unittest

import pandas as pd

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import CellStateDAO, Database, FlowTransactionDAO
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
from costflow.services.source_versioning import (
    BROWSER_DOWNLOAD_FAILED,
    BROWSER_DOWNLOAD_SUCCESS,
    BROWSER_HEADLESS_BLOCKED_FALLBACK,
    BROWSER_LOGIN_REQUIRED,
    BackgroundRefreshService,
    BrowserRefreshResult,
    SourceVersionService,
)
from costflow.services.special_modules import (
    ContractLedgerService,
    LaborProjectResolverService,
    LaborRecognitionService,
    SupplierMappingService,
    WorkerMasterRow,
    WorkerMasterService,
)


class RedesignPhase1013Test(unittest.TestCase):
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
        service.set_project_permission(
            ProjectPermission("editor", "P1", can_view=True, can_edit_profile=True)
        )

        self.assertTrue(service.check("super", ACTION_MANAGE_SYSTEM_CONFIG).allowed)
        self.assertFalse(service.check("admin", ACTION_REMOVE_SUPER_ADMIN).allowed)
        self.assertFalse(service.check("admin", ACTION_MANAGE_SYSTEM_CONFIG).allowed)
        self.assertTrue(service.check("special", ACTION_EDIT_BUSINESS).allowed)
        self.assertFalse(service.check("special", ACTION_MANAGE_PERMISSIONS).allowed)
        self.assertTrue(
            service.check("editor", ACTION_EDIT_BUSINESS, scope={"project_id": "P1"}).allowed
        )
        denied = service.check("editor", ACTION_EDIT_BUSINESS, scope={"project_id": "P2"})
        self.assertFalse(denied.allowed)
        self.assertIn("lacks", denied.reason)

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

    def test_phase11_source_version_diff_conflict_rollback_and_browser_statuses(self):
        service = SourceVersionService(self.db)
        old_rows = [
            _flow_row("1", amount="100", source_row=1),
            _flow_row("3", amount="300", source_row=3),
            _flow_row("4", amount="400", source_row=4),
        ]
        service.record_version("speed_lark", old_rows, version_id="v1", apply=True)
        CellStateDAO(self.db).upsert(record_id_for_key("1"), "amount", "user amount", source="user")

        new_rows = [
            {**_flow_row("1", amount="150", source_row=1), "_previous": {"amount": "100"}},
            _flow_row("2", amount="200", source_row=2),
            _flow_row("4", amount="400", source_row=4),
        ]
        result = service.record_version("speed_lark", new_rows, version_id="v2", apply=True)
        states = {diff.record_key: diff.state for diff in result.diffs}

        self.assertEqual(states["1"], "updated")
        self.assertEqual(states["2"], "new")
        self.assertEqual(states["3"], "missing_candidate")
        self.assertEqual(states["4"], "unchanged")
        self.assertEqual(result.insert_count, 1)
        self.assertEqual(result.update_count, 1)
        self.assertEqual(result.delete_or_missing_count, 1)
        self.assertEqual(result.conflicts[0].field_key, "amount")
        self.assertEqual(result.conflicts[0].local_edited_value, "user amount")
        self.assertIsNotNone(
            self.db.fetchone("SELECT * FROM flow_transactions WHERE record_key='3'")
        )
        self.assertEqual(
            self.db.fetchone("SELECT amount FROM flow_transactions WHERE record_key='4'")["amount"],
            "400",
        )
        rollback = service.rollback_plan("speed_lark", "v2")
        self.assertEqual(rollback.affected_record_keys, ("2",))

        adapter = MockBrowserAdapter()
        refresh = BackgroundRefreshService(adapter)
        self.assertEqual(refresh.refresh("speed_lark").status, BROWSER_DOWNLOAD_SUCCESS)
        adapter.valid = False
        self.assertEqual(refresh.refresh("speed_lark").status, BROWSER_LOGIN_REQUIRED)
        adapter.valid = True
        adapter.status = BROWSER_DOWNLOAD_FAILED
        failed = refresh.refresh("ramp")
        self.assertEqual(failed.status, BROWSER_DOWNLOAD_FAILED)
        self.assertNotIn("secret-token", failed.message)
        adapter.status = BROWSER_HEADLESS_BLOCKED_FALLBACK
        self.assertEqual(refresh.refresh("payment_lark").status, BROWSER_DOWNLOAD_SUCCESS)

    def test_phase12_labor_worker_contract_and_supplier_services(self):
        labor = LaborRecognitionService()
        julio = labor.parse_flow(
            payee="Julio Cesar Chavez",
            desc_reason="Julio Cesar Chavez labor 1-15 Jan 11 days *300+1 day 3h*450",
            request_no="REQ-1",
        )
        self.assertEqual(julio[0].worker_name, "Julio Cesar Chavez")
        self.assertEqual(julio[0].days, 11)
        self.assertEqual(julio[0].day_rate, 300)

        multi = labor.parse_flow(
            desc_details=(
                "6 days at 715 sunnyvale saratoga rd|3 days at 1250|13 days at 150|"
                "0.5 day at 2469|0.5 day at 20115-22"
            )
        )
        self.assertGreaterEqual(len(multi), 5)
        self.assertIn("715 sunnyvale", multi[0].project_token)
        self.assertTrue(all(entry.state in {"pending", "confirmed"} for entry in multi))

        workers = WorkerMasterService(self.db)
        workers.upsert_worker(
            WorkerMasterRow(
                "Bin He",
                trade="labor",
                day_rate=350,
                scope_cost_code="01-00-0010",
            )
        )
        workers.upsert_worker(WorkerMasterRow("Bin He", scope_cost_code="02-00-0010"))
        self.assertEqual(len(workers.list_workers("Bin He")), 2)
        enriched = labor.apply_worker_defaults(
            labor.parse_flow(
                payee="Bin He",
                desc_reason="Bin He labor 1-31 Dec 23 days*350(including 2 days missed from last month)",
                request_no="REQ-BIN",
            ),
            workers.list_workers("Bin He"),
        )
        self.assertEqual(enriched[0].trade, "labor")
        self.assertEqual(enriched[0].scope_cost_code, "01-00-0010")
        self.assertEqual(enriched[0].day_rate, 350)

        ambiguous = labor.parse_flow(
            desc_details="needs manual labor allocation without parseable days"
        )
        self.assertEqual(ambiguous[0].state, "pending")
        self.assertLess(ambiguous[0].confidence, 0.7)

        self.db.execute(
            """
            INSERT OR IGNORE INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', 'P-LAB', 'Labor Project', '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT OR REPLACE INTO cloud_project_mapping(
                org_id, source_project_token, project_id, mapping_state,
                mapping_method, confidence, created_at, updated_at
            ) VALUES('local', '715 sunnyvale saratoga rd', 'P-LAB',
                'manual_override', 'manual', 1, '1', '1')
            """
        )
        resolved = LaborProjectResolverService(self.db).apply_project_defaults(multi)
        self.assertEqual(resolved[0].project_id, "P-LAB")
        self.assertEqual(resolved[0].project_name, "Labor Project")
        self.assertIn("项目映射表自动匹配", resolved[0].remark)
        self.assertEqual(resolved[0].state, "pending")

        contracts = ContractLedgerService(self.db)
        bad_preview = contracts.preview_rows(pd.DataFrame([{"Contract No": "BAD"}]))
        self.assertFalse(bad_preview.can_import)
        self.assertIn("Missing required column", bad_preview.errors[0])

        preview = contracts.preview_rows(
            pd.DataFrame(
                [
                    {
                        "Contract No": "C-1",
                        "Contract Name": "Framing",
                        "Vendor": "Vendor A",
                        "Contract Amount": 1000,
                        "Contract Split Cost Code": "01-00-0010",
                        "Contract Split Amount": 600,
                        "Vendor ID": "V-A",
                        "Project ID": "P1",
                        "Contract Type": "Subcontract",
                        "Contract Status": "signed",
                        "Attachment URL": "https://example.test/c-1",
                    }
                ]
            )
        )
        self.assertTrue(preview.can_import)
        self.assertIn("contract_split_scope_cost_code", preview.column_matches)
        contract_id = contracts.commit_preview(preview)[0]
        self.assertEqual(contracts.duplicate_contract_nos(preview.rows), ("C-1",))
        header = self.db.fetchone(
            "SELECT vendor_id, contract_type, attachment_url FROM cloud_contract_ledger WHERE id=?",
            (contract_id,),
        )
        self.assertEqual(header["vendor_id"], "V-A")
        self.assertEqual(header["contract_type"], "Subcontract")
        self.assertEqual(header["attachment_url"], "https://example.test/c-1")
        line = self.db.fetchone(
            "SELECT scope_cost_code FROM cloud_contract_ledger_lines WHERE contract_id=?",
            (contract_id,),
        )
        self.assertEqual(line["scope_cost_code"], "01-00-0010")
        skipped = contracts.commit_preview(preview, duplicate_policy="skip")
        self.assertEqual(skipped, ())

        warning_preview = contracts.preview_rows(
            pd.DataFrame(
                [
                    {
                        "合同编号": "C-2",
                        "合同名称": "Needs code confirmation",
                        "供应商": "Vendor B",
                        "合同金额": 500,
                        "合同拆分 Cost Code": "flow-code",
                        "合同拆分金额": 500,
                    }
                ]
            )
        )
        self.assertTrue(warning_preview.can_import)
        self.assertTrue(warning_preview.warnings)
        override_preview = contracts.preview_rows(
            pd.DataFrame(
                [
                    {
                        "No": "C-3",
                        "Name": "Manual Mapping",
                        "Payee": "Vendor C",
                        "Amount": 700,
                        "Code": "01-00-0030",
                        "Split": 700,
                    }
                ]
            ),
            {
                "contract_no": "No",
                "contract_name": "Name",
                "vendor": "Payee",
                "contract_amount": "Amount",
                "contract_split_scope_cost_code": "Code",
                "contract_split_amount": "Split",
            },
        )
        self.assertTrue(override_preview.can_import)
        self.assertEqual(override_preview.rows[0].contract_no, "C-3")

        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                _flow_row("10", payee="Raw Payee", source_row=10),
                _flow_row("11", payee="Unmapped Payee", source_row=11),
            ],
        )
        self.db.execute(
            """
            INSERT OR IGNORE INTO cloud_vendor_master(
                org_id, vendor_id, vendor_name, created_at, updated_at
            ) VALUES('local', 'V1', 'Vendor One', '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT OR REPLACE INTO split_rows(
                row_id, record_id, record_key, parent_row_id, level, sort_order,
                project_name, split_amount, updated_at
            ) VALUES('10-L1', ?, '10', NULL, 1, 0, 'P1', 125, 1)
            """,
            (record_id_for_key("10"),),
        )
        supplier_service = SupplierMappingService(self.db)
        result = supplier_service.map_payee(
            raw_payee_name="Raw Payee",
            vendor_id="V1",
            vendor_name="Vendor One",
        )
        self.assertEqual(result.affected_record_keys, ("10",))
        flow = self.db.fetchone(
            "SELECT recognized_vendor_id FROM flow_transactions WHERE record_key='10'"
        )
        self.assertEqual(flow["recognized_vendor_id"], "V1")
        self.assertTrue(self.db.fetchone("SELECT * FROM audit_log WHERE id=?", (result.audit_id,)))
        self.assertTrue(
            self.db.fetchone(
                "SELECT * FROM sync_queue WHERE entity_type='vendor_mapping' AND entity_key='Raw Payee'"
            )
        )
        mapping = supplier_service.list_mappings("V1")[0]
        self.assertEqual(mapping.raw_payee_name, "Raw Payee")
        self.assertEqual(mapping.flow_count, 1)
        self.assertEqual(mapping.split_amount_total, 125)
        self.assertEqual(mapping.updated_by, "local")
        vendor = supplier_service.list_vendors()[0]
        self.assertEqual(vendor.vendor_id, "V1")
        self.assertEqual(vendor.mapped_payee_count, 1)
        self.assertEqual(vendor.flow_count, 1)
        self.assertEqual(vendor.split_amount_total, 125)
        unmapped = supplier_service.list_unmapped_payees()
        self.assertEqual(unmapped[0].raw_payee_name, "Unmapped Payee")
        alias_setting = self.db.fetchone("SELECT value FROM settings WHERE key='vendor_aliases'")
        self.assertIn("Raw Payee", alias_setting["value"])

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
        PermissionService(self.db).set_project_permission(
            ProjectPermission("editor", "P1", can_view=True, can_edit_profile=True)
        )
        denied = service.can_edit_scope("editor", Scope(SCOPE_COST_OWNER_KEY, "Alice"))
        self.assertFalse(denied.allowed)

        from costflow.views.grid_columns import ViewMode

        self.assertEqual(
            scoped_column_view_key(Scope(SCOPE_PROJECT_ID_KEY, "P1"), ViewMode.FLOW),
            "scoped:project_id:P1:flow",
        )


class MockBrowserAdapter:
    def __init__(self):
        self.valid = True
        self.status = BROWSER_DOWNLOAD_SUCCESS

    def validate_session(self, source_key):
        return self.valid

    def download(self, source_key, *, headless=True):
        if self.status == BROWSER_HEADLESS_BLOCKED_FALLBACK and headless:
            return BrowserRefreshResult(BROWSER_HEADLESS_BLOCKED_FALLBACK, source_key)
        return BrowserRefreshResult(
            BROWSER_DOWNLOAD_SUCCESS
            if self.status == BROWSER_HEADLESS_BLOCKED_FALLBACK
            else self.status,
            source_key,
            artifact_path=f"{source_key}.xlsx",
            message="token=secret-token cookie=secret-cookie",
        )


def _flow_row(record_key, *, amount="100", source_row=1, payee="Vendor"):
    return {
        "record_key": record_key,
        "source_key": "speed_lark",
        "source_row": source_row,
        "request_no": f"REQ-{record_key}",
        "flow_type": "payment",
        "status": "paid",
        "payee": payee,
        "amount": amount,
        "imported_at": source_row,
        "updated_at": source_row,
    }

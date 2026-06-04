import os
import tempfile
import unittest

import pandas as pd

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import Database, FlowTransactionDAO
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import record_id_for_key
from costflow.services.analysis_views import (
    FLOW_GROUP_COST_OWNER,
    FLOW_GROUP_FLOW_COST_CODE,
    FLOW_GROUP_PROJECT_ID,
    FLOW_GROUP_PROJECT_TYPE,
    FLOW_GROUP_TIME,
    UnifiedAnalysisPresenter,
)
from costflow.services.project_budget_import import ProjectBudgetImportService
from costflow.services.reports import (
    REPORT_TYPE_MONTHLY,
    REPORT_TYPE_WEEKLY,
    SCOPE_PROJECT_ID,
    GeneratedReport,
    ReportScope,
    ReportService,
)


class RedesignPhase789Test(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.cleanup)
        self.seed_master_data()

    def cleanup(self):
        try:
            self.db.close()
        finally:
            self.tmp_dir.cleanup()
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def seed_master_data(self):
        for project_id, name in (("P1", "Project One"), ("P2", "Project Two")):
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
                org_id, project_id, project_type, cost_owner, latest_progress,
                area_type, main_living_area, main_garage_area, created_at, updated_at
            ) VALUES('local', 'P1', 'Type A', 'Alice', 'Frame', 'building_area', 90, 10, '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, project_type, cost_owner, latest_progress,
                area_type, main_living_area, main_garage_area, created_at, updated_at
            ) VALUES('local', 'P2', 'Type B', 'Bob', 'Permit', 'building_area', 0, 0, '1', '1')
            """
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
                    "amount": "999",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "recognized_vendor_id": "V1",
                    "recognized_vendor_name": "Recognized Vendor",
                    "recognized_vendor_state": "confirmed",
                    "recognized_vendor_method": "exact",
                    "recognized_vendor_score": 1,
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
                    "sw_project_addr": "P1",
                    "sw_cost_code": "99-99-9999",
                    "payee": "Other Vendor",
                    "amount": "200",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": 2,
                    "updated_at": 2,
                },
                {
                    "record_key": "3",
                    "source_key": "speed_lark",
                    "source_row": 3,
                    "request_no": "2026-06-03 REQ",
                    "flow_type": "payment",
                    "status": "paid",
                    "sw_project_addr": "P2",
                    "sw_cost_code": "01-00-0020",
                    "payee": "Mapped Payee",
                    "amount": "300",
                    "recognized_project_id": "P2",
                    "recognized_project_name": "Project Two",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": 3,
                    "updated_at": 3,
                },
            ],
        )
        FlowTransactionDAO(self.db).update_vendor_recognition(
            "1",
            vendor_id="V1",
            vendor_name="Recognized Vendor",
            state="confirmed",
            method="exact",
            score=1,
        )
        # record_id mirrors the loader: hash of the flow row's record_key.
        split_rows = [
            ("1-L1", "1", None, 0, 0, "P1", "01-00-0010", 100.0),
            ("2-L1", "2", None, 0, 0, "P1", "99-99-9999", 200.0),
            ("3-L1", "3", None, 0, 0, "P2", "01-00-0020", 300.0),
        ]
        for row_id, record_key, parent, level, order, project, code, amount in split_rows:
            self.db.execute(
                """
                INSERT INTO split_rows(
                    row_id, record_id, record_key, parent_row_id, level, sort_order,
                    project_name, cost_code, split_amount, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,1)
                """,
                (
                    row_id,
                    record_id_for_key(record_key),
                    record_key,
                    parent,
                    level,
                    order,
                    project,
                    code,
                    amount,
                ),
            )
        self.db.execute(
            """
            INSERT INTO contracts(
                contract_id, project_key, name, planned_no, planned_name,
                planned_amount, amount_override, updated_at
            ) VALUES('C1', 'P1', 'Signed Contract', 'CP-1', 'Plan 1', 500, 450, 1)
            """
        )
        self.db.execute("INSERT INTO contract_rows(contract_id, row_id) VALUES('C1', '1-L1')")
        self.db.execute(
            """
            INSERT INTO cloud_vendor_mapping(
                org_id, raw_vendor_name, vendor_id, vendor_name, mapping_state,
                mapping_method, confidence, created_at, updated_at
            ) VALUES('local', 'Mapped Payee', 'VMAP', 'Mapped Vendor', 'manual_override', 'manual', 1, '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT INTO cloud_budget_rows(
                id, org_id, project_id, scope_cost_code, budget_amount, created_at, updated_at
            ) VALUES('B1', 'local', 'P1', '01-00-0010', 1000, '1', '1')
            """
        )

    def cost_codes(self):
        return CostCodeIndex(
            [
                CostCodeEntry("01-00-0010", "labor rough"),
                CostCodeEntry("01-00-0020", "material rough"),
            ]
        )

    def budget_service(self):
        resolver = ProjectResolver(
            ProjectIndex(
                [
                    Project("P1", "Project One"),
                    Project("P2", "Project Two"),
                ]
            )
        )
        return ProjectBudgetImportService(self.db, resolver)

    def write_budget_workbook(self, sheets):
        path = os.path.join(self.tmp_dir.name, "budget.xlsx")
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            for sheet_name, rows in sheets.items():
                pd.DataFrame(rows).to_excel(
                    writer, sheet_name=sheet_name, header=False, index=False
                )
        return path

    def assert_header_row_detected(self, header_row_number):
        rows = [[""] * 8 for _ in range(header_row_number - 1)]
        rows.append(
            [
                "Cost Code",
                "Item",
                "Description",
                "Quantity",
                "Unit",
                "Unit Price",
                "Budget",
                "Remark",
            ]
        )
        rows.append(["01-00-0010", "A", "Desc", 2, "ea", 10, "", "ok"])
        preview = self.budget_service().preview_sheet("Project One", pd.DataFrame(rows))
        self.assertEqual(preview.header_row_number, header_row_number)
        self.assertEqual(preview.rows[0]["budget_amount"], 20)

    def test_budget_import_detects_header_rows_1_2_and_6(self):
        self.assert_header_row_detected(1)
        self.assert_header_row_detected(2)
        self.assert_header_row_detected(6)

    def test_budget_import_manual_header_row(self):
        rows = [
            ["not", "a", "header"],
            ["Cost Code", "Budget", "Item"],
            ["01-00-0010", 123, "Manual"],
        ]
        preview = self.budget_service().preview_sheet(
            "Project One",
            pd.DataFrame(rows),
            manual_header_row=2,
        )
        self.assertEqual(preview.header_row_number, 2)
        self.assertEqual(preview.rows[0]["scope_cost_code"], "01-00-0010")

    def test_budget_import_rejects_missing_scope_code_and_missing_budget_formula(self):
        missing_code = self.budget_service().preview_sheet(
            "Project One",
            pd.DataFrame([["Item", "Budget"], ["A", 100]]),
        )
        missing_budget = self.budget_service().preview_sheet(
            "Project One",
            pd.DataFrame([["Cost Code", "Quantity"], ["01-00-0010", 2]]),
        )
        self.assertTrue(any("scope_cost_code" in error for error in missing_code.errors))
        self.assertTrue(any("Budget" in error for error in missing_budget.errors))

    def test_budget_import_multi_sheet_project_match_and_single_project_confirmation(self):
        path = self.write_budget_workbook(
            {
                "Project One": [
                    ["Cost Code", "Budget"],
                    ["01-00-0010", 100],
                    ["01-00-0010", 150],
                ],
                "Project Two": [["Cost Code", "Quantity", "Unit Price"], ["01-00-0020", 3, 20]],
            }
        )
        preview = self.budget_service().preview_workbook(path)
        result = self.budget_service().commit_preview(preview, imported_by="tester")
        rows = self.db.fetchall(
            "SELECT * FROM cloud_budget_rows WHERE import_batch_id=?", (result.batch_id,)
        )

        self.assertTrue(preview.can_import)
        self.assertEqual({sheet.project.project_id for sheet in preview.sheets}, {"P1", "P2"})
        self.assertEqual(result.rows_imported, 3)
        self.assertEqual(len(rows), 3)

        single_path = self.write_budget_workbook(
            {"Any Sheet": [["Cost Code", "Budget"], ["01-00-0010", 90]]}
        )
        single_preview = self.budget_service().preview_workbook(single_path, single_project_id="P2")
        self.assertEqual(single_preview.sheets[0].project.project_id, "P2")
        self.assertEqual(single_preview.sheets[0].project.method, "manual_confirmed_project")

    def test_analysis_flow_groupings(self):
        self.seed_flow_data()
        presenter = UnifiedAnalysisPresenter(self.db, self.cost_codes())

        for group_by in (
            FLOW_GROUP_COST_OWNER,
            FLOW_GROUP_PROJECT_TYPE,
            FLOW_GROUP_PROJECT_ID,
            FLOW_GROUP_FLOW_COST_CODE,
            FLOW_GROUP_TIME,
        ):
            view = presenter.build_flow_view(group_by=group_by)
            self.assertEqual(view.metadata["group_by"], group_by)
            self.assertGreaterEqual(len(view.rows), 1)
            self.assertGreaterEqual(sum(row.values["flow_count"] for row in view.rows), 3)

    def test_analysis_cost_code_contract_supplier_fee_and_metrics_views(self):
        self.seed_flow_data()
        presenter = UnifiedAnalysisPresenter(self.db, self.cost_codes())

        cost_code_view = presenter.build_cost_code_view()
        unmatched = [row for row in cost_code_view.rows if row.section == "unmatched_scope"]
        contract_view = presenter.build_contract_planning_view()
        supplier_view = presenter.build_supplier_view()
        fee_view = presenter.build_fee_category_view()
        metrics_view = presenter.build_cost_metrics_view()

        self.assertIn("01-00-0010", [row.values["scope_cost_code"] for row in cost_code_view.rows])
        self.assertEqual(unmatched[0].children[0].values["flow_cost_code"], "99-99-9999")
        uncontracted = next(row for row in contract_view.rows if row.section == "uncontracted")
        self.assertEqual(uncontracted.values["contract_amount_or_uncontracted_payment"], 500)
        self.assertIn("VMAP", [row.values["vendor_id"] for row in supplier_view.rows])
        self.assertIn(
            "Recognized Vendor", [row.values["vendor_name"] for row in supplier_view.rows]
        )
        self.assertIn("分包商费用", [row.values["fee_category"] for row in fee_view.rows])
        p2_metrics = next(row for row in metrics_view.rows if row.values["project_id"] == "P2")
        self.assertIsNone(p2_metrics.values["dynamic_unit_metric"])

    def generate_weekly_report(self) -> GeneratedReport:
        return ReportService(self.db).generate_report(
            report_type=REPORT_TYPE_WEEKLY,
            period_key="2026-W23",
            scope=ReportScope(SCOPE_PROJECT_ID, "P1"),
            generated_by="tester",
            source_version_info={"speed_lark": "v1"},
        )

    def test_reports_weekly_monthly_revisions_snapshot_and_project_listing(self):
        self.seed_flow_data()
        report_service = ReportService(self.db)

        weekly_v1 = self.generate_weekly_report()
        original_snapshot = report_service.get_snapshot(weekly_v1.snapshot_id)
        self.db.execute(
            """
            INSERT INTO cloud_budget_rows(
                id, org_id, project_id, scope_cost_code, budget_amount, created_at, updated_at
            ) VALUES('B2', 'local', 'P1', '01-00-0020', 9999, '2', '2')
            """
        )
        weekly_v2 = self.generate_weekly_report()
        monthly = report_service.generate_report(
            report_type=REPORT_TYPE_MONTHLY,
            period_key="2026-06",
            scope=ReportScope(),
            generated_by="tester",
        )
        stable_snapshot = report_service.get_snapshot(weekly_v1.snapshot_id)
        weekly_reports = report_service.list_project_weekly_reports("P1")
        versions = report_service.list_report_versions(
            report_type=REPORT_TYPE_WEEKLY,
            scope=ReportScope(SCOPE_PROJECT_ID, "P1"),
        )
        revisions = report_service.list_report_revisions(weekly_v1.report_version_id)
        sections = report_service.snapshot_sections(weekly_v2.snapshot_id)

        self.assertEqual(weekly_v1.revision_label, "v1")
        self.assertEqual(weekly_v2.revision_label, "v2")
        self.assertNotEqual(weekly_v1.revision_id, weekly_v2.revision_id)
        self.assertEqual(monthly.snapshot["metadata"]["report_type"], REPORT_TYPE_MONTHLY)
        self.assertEqual(original_snapshot, stable_snapshot)
        self.assertEqual([row["revision_label"] for row in weekly_reports], ["v1", "v2"])
        self.assertEqual(weekly_reports[0]["period_key"], "2026-W23")
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].revision_count, 2)
        self.assertEqual([revision.revision_label for revision in revisions], ["v1", "v2"])
        self.assertTrue(sections["summary"])
        self.assertTrue(sections["project_details"])
        self.assertIsInstance(sections["risk_exceptions"], list)
        self.assertTrue(
            any(change["field"] == "summary_budget_amount" for change in sections["period_changes"])
        )
        self.assertTrue(any(row["source"] == "period_key" for row in sections["data_sources"]))


if __name__ == "__main__":
    unittest.main()

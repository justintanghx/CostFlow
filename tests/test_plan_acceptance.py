"""Tests for the UI redesign plan consistency acceptance registry."""

from __future__ import annotations

import unittest

from costflow.services.plan_acceptance import (
    PLAN_ACCEPTANCE_SPECS,
    AcceptanceStatus,
    PlanAcceptanceService,
)


class _StubWindow:
    def __init__(self):
        self._v2_top_toolbar = _StubToolbar()
        self._v2_summary_project_btn = _StubWidget(visible=True)
        self._v2_view_filters_btn = _StubWidget(visible=True)

    def _v2_refresh_grid(self):
        return None

    def _v2_open_plan_acceptance(self):
        return None

    def _v2_open_mapping_editor(self, row_id: str):
        return None

    def _v2_open_scoped_project_window(self, row_id: str):
        return None

    def _v2_open_scoped_cost_summary_window(self, field_key, value, scope_keys=None):
        return None

    def _v2_open_report_browser(self):
        return None

    def _v2_open_contract_ledger_browser(self):
        return None

    def _v2_open_labor_analysis(self):
        return None

    def _v2_open_worker_maintenance(self):
        return None

    def _v2_open_supplier_maintenance(self):
        return None

    def _v2_import_budget_file(self):
        return None

    def _cloud_sync_action(self, direction: str = "upload"):
        return None

    def _v2_grid_context_stub(self, row_id, col_key, global_pos):
        return None

    def _v2_format_modify_details_payload(self, payload):
        return ""

    def _v2_add_cost_summary_custom_column(self, label: str, column_key: str = ""):
        return None

    def _v2_open_cost_summary_columns_manager(self):
        return None

    def _v2_open_project_info_columns_manager(self):
        return None

    def _v2_add_project_info_custom_column(self, label: str, column_key: str = ""):
        return None

    def _v2_open_summary_display_filter_dialog(self):
        return None


class _StubWidget:
    def __init__(self, *, visible: bool = True):
        self._visible = visible

    def isVisible(self):
        return self._visible


class _StubToolbar:
    def __init__(self):
        self.btn_plan_acceptance = _StubWidget(visible=True)
        self.btn_view_cost_summary = _StubWidget(visible=True)
        self.btn_view_project_info = _StubWidget(visible=True)
        self.btn_view_flow = _StubWidget(visible=True)
        self.btn_view_costcode = _StubWidget(visible=True)
        self.btn_special_modules = _StubWidget(visible=True)
        self.btn_manual_import = _StubWidget(visible=True)
        self.btn_export = _StubWidget(visible=True)
        self.btn_save = _StubWidget(visible=True)


class PlanAcceptanceServiceTest(unittest.TestCase):
    def test_registry_covers_key_plan_areas(self):
        categories = {spec.category for spec in PLAN_ACCEPTANCE_SPECS}
        self.assertIn("成本汇总", categories)
        self.assertIn("预算导入", categories)
        self.assertIn("源版本", categories)
        self.assertGreaterEqual(len(PLAN_ACCEPTANCE_SPECS), 30)

    def test_evaluate_stub_window_marks_acceptance_ui_ready(self):
        items = PlanAcceptanceService().evaluate(_StubWindow())
        by_id = {item.id: item for item in items}
        self.assertEqual(by_id["acceptance.workbench"].status, AcceptanceStatus.UI_READY)
        self.assertEqual(by_id["cost_summary.view"].status, AcceptanceStatus.UI_READY)
        self.assertEqual(by_id["reports.browser"].status, AcceptanceStatus.UI_READY)

    def test_evaluate_marks_redesign_budget_and_source_version_service_only(self):
        items = PlanAcceptanceService().evaluate(_StubWindow())
        by_id = {item.id: item for item in items}
        self.assertEqual(by_id["budget.redesign_import"].status, AcceptanceStatus.SERVICE_ONLY)
        self.assertEqual(by_id["source_version.ui"].status, AcceptanceStatus.SERVICE_ONLY)

    def test_summarize_counts(self):
        items = PlanAcceptanceService().evaluate(_StubWindow())
        counts = PlanAcceptanceService.summarize(items)
        self.assertEqual(counts["total"], len(items))
        self.assertGreater(counts.get(AcceptanceStatus.UI_READY.value, 0), 0)
        self.assertGreaterEqual(counts.get("ui_ready_rate", 0), 0.0)


if __name__ == "__main__":
    unittest.main()

"""Canonical feature map for architecture refactors and handoff work.

This registry records one primary code entry per high-risk feature so future
refactors can converge call paths instead of rediscovering them from grep.
It is intentionally lightweight: a human-readable map plus a small test guard.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FeatureRoute:
    """One feature's primary entry, ownership seam and verification anchors."""

    feature_id: str
    title: str
    module: str
    symbol: str
    primary_service: str
    persistence: str
    tests: tuple[str, ...]
    notes: str = ""

    @property
    def primary_entry(self) -> str:
        return f"{self.module}:{self.symbol}"


FEATURE_ROUTES: tuple[FeatureRoute, ...] = (
    FeatureRoute(
        feature_id="cloud_source_snapshot_hydration",
        title="Cloud source snapshot hydration",
        module="costflow.app.controllers.workbook",
        symbol="WorkbookMixin._on_v2_loaded",
        primary_service="business_api read-model/source snapshot",
        persistence="runtime UI state only; no local workbook/source import",
        tests=("tests/test_workers.py", "tests/test_business_api_read_path.py"),
        notes="Applies already-authorized cloud/in-memory records; local workbook loader is retired.",
    ),
    FeatureRoute(
        feature_id="source_artifact_import",
        title="Explicit source import and refresh",
        module="costflow.app.controllers.refresh",
        symbol="RefreshMixin._import_source_artifact_manual",
        primary_service="costflow.services.business_api_source_imports.BusinessApiFlowSourceImportAdapter",
        persistence="business_api/PostgreSQL source transactions and import receipts only",
        tests=(
            "tests/test_source_ingestion.py",
            "tests/test_source_import_buttons.py",
            "tests/test_ramp_reconciliation.py",
            "tests/test_import_help_dialog.py",
        ),
        notes=(
            "Desktop uploads full source files to business_api; the Data-menu help "
            "documents both Ramp complete-form profiles; local source-row writes are retired."
        ),
    ),
    FeatureRoute(
        feature_id="navigation_scope",
        title="Primary navigation and scoped view routing",
        module="costflow.app.controllers.navigation",
        symbol="NavigationMixin._nav_apply",
        primary_service="costflow.services.scoped_views.ScopedViewService",
        persistence="runtime scope state and view-mode selection",
        tests=("tests/test_mainwindow_smoke.py", "tests/test_stage_b_scoped_resplit.py"),
        notes="All sidebar/global view switches should converge here.",
    ),
    FeatureRoute(
        feature_id="grid_render",
        title="Main grid rendering pipeline",
        module="costflow.app.controllers.grid_controller",
        symbol="GridMixin._v2_refresh_grid",
        primary_service="costflow.views.presenter.build_rows",
        persistence="presenter cache, grid state, split-derived rows",
        tests=("tests/test_async_grid_refresh.py", "tests/test_grid_rows_cache.py"),
        notes="The central rendering choke point for most user-visible data.",
    ),
    FeatureRoute(
        feature_id="cost_summary_presenter",
        title="Cost summary presenter",
        module="costflow.services.project_views",
        symbol="CostSummaryPresenter",
        primary_service="costflow.services.project_views.CostSummaryPresenter",
        persistence="cloud_project_profile, cloud_custom_columns, cell_state",
        tests=("tests/test_project_views.py", "tests/test_project_budgets_wiring.py"),
        notes="Primary service seam for cost-summary read modeling.",
    ),
    FeatureRoute(
        feature_id="project_master_edit",
        title="Project master editing",
        module="costflow.app.controllers.editing",
        symbol="EditingMixin._v2_save_project_master_field",
        primary_service="costflow.services.use_cases.ProjectMasterEditUseCase",
        persistence="cloud_project_master, cloud_project_profile, sync_queue",
        tests=("tests/test_master_editing_in_views.py", "tests/test_project_views.py"),
        notes="After aa4284d, display numbers edit here without rekeying business identity.",
    ),
    FeatureRoute(
        feature_id="vendor_master_edit",
        title="Vendor master editing",
        module="costflow.app.controllers.editing",
        symbol="EditingMixin._v2_save_vendor_master_field",
        primary_service="costflow.services.use_cases.VendorMasterEditUseCase",
        persistence="cloud_vendor_master, sync_queue",
        tests=(
            "tests/test_master_editing_in_views.py",
            "tests/test_vendor_fuzzy_recognition.py",
        ),
        notes="Vendor number is display-only; the hidden vendor_id remains stable.",
    ),
    FeatureRoute(
        feature_id="right_click_actions",
        title="Unified right-click action dispatch",
        module="costflow.services.right_click_actions",
        symbol="RightClickActionService",
        primary_service="costflow.services.right_click_actions.RightClickActionService",
        persistence="downloads_index, change-log views, AI request payloads",
        tests=("tests/test_grid_context_menu.py", "tests/test_refresh_download_surface.py"),
        notes="Shared action layer for the main grid and scoped workbench dialogs.",
    ),
    FeatureRoute(
        feature_id="sync_engine",
        title="Mirror-table sync orchestration",
        module="costflow.services.sync_engine",
        symbol="SyncEngine",
        primary_service="costflow.services.sync_engine.SyncEngine",
        persistence="sync_queue, conflict_log, cloud_* mirror tables",
        tests=("tests/test_sync_engine.py", "tests/test_conflict_inbox.py"),
        notes="Primary sync orchestrator until full cloud APIs replace local-first mirror writes.",
    ),
    FeatureRoute(
        feature_id="project_budget_import",
        title="Project budget import workbook",
        module="costflow.services.project_budget_import",
        symbol="ProjectBudgetImportService",
        primary_service="costflow.services.project_budget_import.ProjectBudgetImportService",
        persistence="cloud_project_budget_versions, cloud_project_budget_tabs",
        tests=("tests/test_project_budget_workbook.py", "tests/test_project_budgets_wiring.py"),
        notes="Owns budget preview, matching and version payload generation.",
    ),
    FeatureRoute(
        feature_id="local_rescue",
        title="Local data rescue request packaging",
        module="costflow.services.local_rescue_service",
        symbol="LocalRescueService",
        primary_service="costflow.services.local_rescue_service.LocalRescueService",
        persistence="cloud_rescue_requests and accepted mirror rows",
        tests=("tests/test_local_rescue_service.py", "tests/test_sync_engine.py"),
        notes="Cloud-migration prep depends on this package boundary staying explicit.",
    ),
)

FEATURE_ROUTE_BY_ID: dict[str, FeatureRoute] = {route.feature_id: route for route in FEATURE_ROUTES}


def feature_route_by_id(feature_id: str) -> FeatureRoute | None:
    """Return the canonical feature route for ``feature_id`` if present."""

    return FEATURE_ROUTE_BY_ID.get(feature_id)

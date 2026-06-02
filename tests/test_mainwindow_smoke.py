"""End-to-end smoke tests for the ``MainWindow`` orchestration shell.

These run headless (offscreen Qt, dialogs mocked) and exercise the main user
flow without any browser/network: construct -> load workbook -> filter by
project -> switch view mode -> edit a cell and undo.

They are the regression safety net for the refactor. If a wave breaks wiring
between ``CostFlow.py`` and the ``costflow`` package, one of these fails.
"""

from __future__ import annotations

import pandas as pd
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QLabel, QLineEdit, QPushButton, QTableWidget

from costflow.views.grid_columns import ViewMode


def _grid_rows(window):
    return window._v2_dyn_grid.grid_model().rows()


def _record_rows(window):
    return [
        r
        for r in _grid_rows(window)
        if not getattr(r, "is_group", False) and getattr(r, "record_id", -1) >= 0
    ]


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def test_import_costflow_module():
    import CostFlow
    from costflow.app.main_window import MainWindow as CanonicalMainWindow

    # The thin launcher must re-export the canonical MainWindow (no divergent copy)
    # so "python CostFlow.py" and CostFlow.MainWindow keep working after the move.
    assert hasattr(CostFlow, "MainWindow")
    assert CostFlow.MainWindow is CanonicalMainWindow


def test_construct_main_window(main_window):
    assert main_window._v2_dyn_grid is not None
    assert main_window._v2_view_mode == ViewMode.FLOW
    assert main_window._costflow_db is not None


def test_load_populates_records_and_legacy_bridge(loaded_window):
    window = loaded_window
    # Five synthetic rows, all with a non-empty Request No., should load.
    assert len(window._costflow_records) == 5
    # The legacy dict bridge mirrors every record one-to-one.
    assert len(window.all_records) == 5
    by_request = {r.get("request_no"): r for r in window._costflow_records}
    ramp = by_request["RMP-001"]
    legacy_ramp = window._record_to_legacy_dict(ramp)
    assert legacy_ramp["source_type"] == "Ramp"
    assert legacy_ramp["status_text"] == "Ramp"


def test_project_filter_renders_grid_rows(loaded_window, sample_projects):
    window = loaded_window
    # With no project selected the grid is intentionally empty (select-hint).
    assert _record_rows(window) == []

    _select_projects(window, sample_projects)
    rows = _record_rows(window)
    assert rows, "selecting projects should surface record rows in the grid"


def test_view_mode_switch_round_trip(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    assert window._v2_view_mode == ViewMode.COST_SUMMARY

    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert window._v2_view_mode == ViewMode.FLOW
    assert _record_rows(window), "flow view should still render rows after switching back"


def test_cost_summary_uses_redesign_fixed_columns(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)

    model = window._v2_dyn_grid.grid_model()
    column_keys = [col.key for col in model.columns()]
    for key in (
        "summary_project_type",
        "summary_cost_owner",
        "summary_latest_progress",
        "summary_area_type",
        "summary_budget_amount",
        "summary_budget_unit_metric",
        "summary_pending_cost",
        "summary_pending_cost_note",
        "summary_budget_overrun",
        "summary_paid_amount",
        "summary_paid_dynamic_ratio",
        "summary_remaining_payment",
        "summary_weekly_report",
        "summary_source_project_tokens",
    ):
        assert key in column_keys

    rows = _grid_rows(window)
    assert rows, "cost summary should render project summary rows"
    assert any(row.cells.get("summary_source_project_tokens") for row in rows)
    window._v2_on_row_double_clicked(rows[0].row_id, "summary_weekly_report")


def test_cost_summary_redesign_service_edit_filter_and_custom_column(loaded_window):
    from costflow.db import FlowTransactionDAO
    from costflow.services.project_views import (
        VIEW_COST_SUMMARY,
        ColumnPreferenceService,
        CustomColumnService,
    )

    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'UI-P1', 'UI Project One', '1', '1')
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, area_type,
            main_living_area, main_garage_area, created_at, updated_at
        ) VALUES('local', 'UI-P1', 'Residential', 'Owner A', 'building_area', 80, 20, '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            project_type='Residential', cost_owner='Owner A', area_type='building_area',
            main_living_area=80, main_garage_area=20, updated_at='1'
        """
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "101",
                "source_key": "speed_lark",
                "source_row": 101,
                "sw_project_addr": "UI-P1",
                "recognized_project_id": "UI-P1",
                "recognized_project_name": "UI Project One",
                "recognized_project_state": "confirmed",
                "recognized_project_method": "exact_id",
                "amount": 500,
            }
        ],
    )
    db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('101-L1', 101, NULL, 1, 0, 'UI-P1', 500, 1)
        """
    )
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "UI-P1")
    assert row.cells["summary_cost_owner"] == "Owner A"
    assert row.cells["summary_mapping_status"] == "confirmed"
    assert "summary_pending_cost" in row.editable_override

    window._v2_on_cell_edited(row.row_id, "summary_pending_cost", "", "1234")
    saved = db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='UI-P1' AND field_key='override_pending_cost'
        """
    )
    assert saved["override_value"] == "1234"

    window._v2_apply_summary_display_filter(cost_owners={"Owner A"}, persist=False)
    assert any(r.raw_cells.get("project_id") == "UI-P1" for r in _grid_rows(window))

    from PyQt6.QtWidgets import QListWidget, QPushButton

    filter_dialog = window._v2_build_summary_display_filter_dialog()
    owner_list = filter_dialog.findChild(QListWidget, "summary_display_owner_list")
    type_list = filter_dialog.findChild(QListWidget, "summary_display_type_list")
    project_list = filter_dialog.findChild(QListWidget, "summary_display_project_list")
    save_btn = filter_dialog.findChild(QPushButton, "summary_display_save_btn")
    clear_btn = filter_dialog.findChild(QPushButton, "summary_display_clear_btn")
    assert owner_list is not None and owner_list.count() >= 1
    assert type_list is not None and type_list.count() >= 1
    assert project_list is not None and project_list.count() >= 1
    assert save_btn is not None and clear_btn is not None
    for idx in range(project_list.count()):
        item = project_list.item(idx)
        if item.data(Qt.ItemDataRole.UserRole) == "UI-P1":
            item.setCheckState(Qt.CheckState.Checked)
            break
    save_btn.click()
    display_state = window._v2_load_summary_display_filter()
    assert "Owner A" in display_state["cost_owners"]
    assert "UI-P1" in display_state["project_ids"]

    window._v2_add_cost_summary_custom_column("Reviewer Note", "custom_reviewer_note")
    window._v2_on_cell_edited(row.row_id, "custom_reviewer_note", "", "Checked")
    saved_cell = db.fetchone(
        """
        SELECT value FROM cloud_custom_cell_values
        WHERE org_id='local' AND view_key='cost_summary'
          AND row_key='UI-P1' AND column_key='custom_reviewer_note'
        """
    )
    assert saved_cell["value"] == "Checked"

    window._v2_set_cost_summary_column_hidden("custom_reviewer_note", True)
    assert "custom_reviewer_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    assert "custom_reviewer_note" in ColumnPreferenceService(db).hidden_columns(
        "local", VIEW_COST_SUMMARY
    )

    window._v2_set_cost_summary_column_hidden("custom_reviewer_note", False)
    assert "custom_reviewer_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]

    window._v2_soft_delete_cost_summary_custom_column("custom_reviewer_note")
    assert "custom_reviewer_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    deleted = CustomColumnService(db).list_columns(VIEW_COST_SUMMARY, include_deleted=True)
    assert next(item for item in deleted if item["column_key"] == "custom_reviewer_note")[
        "is_deleted"
    ]

    window._v2_restore_cost_summary_custom_column("custom_reviewer_note")
    assert "custom_reviewer_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]


def test_cost_summary_applies_service_column_preferences(loaded_window):
    from costflow.services.project_views import VIEW_COST_SUMMARY, ColumnPreferenceService

    window = loaded_window
    ColumnPreferenceService(window._costflow_db).set_hidden_columns(
        "local",
        VIEW_COST_SUMMARY,
        ["summary_budget_amount"],
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)

    assert "summary_budget_amount" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]


def test_cost_summary_permission_denies_edit_visibility_and_save(loaded_window):
    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_profiles(
            user_id, org_id, display_name, email, status, created_at, updated_at
        ) VALUES('local', 'local', 'Read Only Local', 'local@example.test', 'active', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_roles(
            user_id, org_id, role, created_at, updated_at, is_deleted
        ) VALUES('local', 'local', 'guest', '1', '1', 0)
        """
    )
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'RO-1', 'Read Only Project', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_project_permissions(
            user_id, org_id, project_id, can_view, can_edit_profile,
            can_edit_mapping, can_import_budget, can_edit_contracts,
            can_generate_reports, created_at, updated_at, is_deleted
        ) VALUES('local', 'local', 'RO-1', 1, 0, 0, 0, 0, 0, '1', '1', 0)
        """
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "RO-1")
    assert "summary_pending_cost" not in row.editable_override

    window._v2_on_cell_edited(row.row_id, "summary_pending_cost", "", "99")
    saved = db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='RO-1' AND field_key='override_pending_cost'
        """
    )
    assert saved is None


def test_cost_summary_modify_details_formatter_shows_formula_lineage(loaded_window):
    from costflow.db import FlowTransactionDAO

    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'LINE-1', 'Lineage Project', '1', '1')
        """
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "201",
                "source_key": "speed_lark",
                "source_row": 201,
                "sw_project_addr": "LINE-1",
                "recognized_project_id": "LINE-1",
                "recognized_project_name": "Lineage Project",
                "recognized_project_state": "confirmed",
                "recognized_project_method": "exact_id",
                "amount": 75,
            }
        ],
    )
    db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('201-L1', 201, NULL, 1, 0, 'LINE-1', 75, 1)
        """
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "LINE-1")
    lineage = row.raw_cells["lineage"]["summary_paid_amount"]

    text = window._v2_format_modify_details_payload(
        {"details": {"kind": "formula", "field_key": "summary_paid_amount", "lineage": lineage}}
    )

    assert "公式：" in text
    assert "参与拆分行：" in text


def test_project_info_view_edits_profile_fields(loaded_window):
    window = loaded_window
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PINFO-1', 'Project Info Smoke', '1', '1')
        """
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    model = window._v2_dyn_grid.grid_model()
    column_keys = [col.key for col in model.columns()]
    for key in (
        "project_info_project_id",
        "project_info_project_name",
        "project_info_area_type",
        "project_info_house_type",
        "project_info_main_living_area",
        "project_info_building_area",
    ):
        assert key in column_keys

    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PINFO-1")
    assert "project_info_area_type" in row.editable_override
    window._v2_on_cell_edited(row.row_id, "project_info_house_type", "", "Single Family")
    window._v2_on_cell_edited(row.row_id, "project_info_area_type", "建筑面积", "生活面积")

    saved = window._costflow_db.fetchone(
        """
        SELECT house_type, area_type FROM cloud_project_profile
        WHERE org_id='local' AND project_id='PINFO-1'
        """
    )
    assert saved["house_type"] == "Single Family"
    assert saved["area_type"] == "living_area"


def test_project_info_area_edit_refreshes_cost_summary_metric(loaded_window):
    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'AREA-1', 'Area Smoke', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_budget_rows(
            id, org_id, project_id, scope_cost_code, budget_amount, created_at, updated_at
        ) VALUES('AREA-B1', 'local', 'AREA-1', 'C1', 1000, '1', '1')
        """
    )
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "AREA-1")
    window._v2_on_cell_edited(row.row_id, "project_info_area_type", "建筑面积", "生活面积")
    window._v2_on_cell_edited(row.row_id, "project_info_main_living_area", "", "100")
    window._v2_on_cell_edited(row.row_id, "project_info_main_garage_area", "", "25")

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "AREA-1")
    assert summary.cells["summary_area_type"] == "living_area"
    assert summary.cells["summary_area"] == "100.00"
    assert summary.cells["summary_budget_unit_metric"] == "10.00"
    assert summary.cells["summary_dynamic_unit_metric"] == "10.00"


def test_project_info_custom_columns_preferences_and_formula_details(loaded_window):
    from costflow.services.project_views import (
        VIEW_PROJECT_INFO,
        ColumnPreferenceService,
        CustomColumnService,
    )

    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PINFO-CUSTOM', 'Project Info Custom', '1', '1')
        ON CONFLICT(org_id, project_id) DO NOTHING
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, main_living_area, main_garage_area, created_at, updated_at
        ) VALUES('local', 'PINFO-CUSTOM', 80, 20, '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            main_living_area=80, main_garage_area=20, updated_at='1'
        """
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    window._v2_add_project_info_custom_column("Reviewer Note", "custom_project_info_note")
    assert "custom_project_info_note" in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]

    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PINFO-CUSTOM")
    window._v2_on_cell_edited(row.row_id, "custom_project_info_note", "", "Checked")
    saved_cell = db.fetchone(
        """
        SELECT value FROM cloud_custom_cell_values
        WHERE org_id='local' AND view_key='project_info'
          AND row_key='PINFO-CUSTOM' AND column_key='custom_project_info_note'
        """
    )
    assert saved_cell["value"] == "Checked"

    text = window._v2_format_modify_details_payload(
        {
            "details": {
                "kind": "formula",
                "field_key": "project_info_building_area",
                "lineage": row.raw_cells["lineage"]["project_info_building_area"],
            }
        }
    )
    assert "公式：" in text
    assert "main_building_area" in text

    window._v2_set_project_info_column_hidden("custom_project_info_note", True)
    assert "custom_project_info_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    assert "custom_project_info_note" in ColumnPreferenceService(db).hidden_columns(
        "local", VIEW_PROJECT_INFO
    )

    window._v2_set_project_info_column_hidden("custom_project_info_note", False)
    assert "custom_project_info_note" in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]

    window._v2_soft_delete_project_info_custom_column("custom_project_info_note")
    assert "custom_project_info_note" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]
    deleted = CustomColumnService(db).list_columns(VIEW_PROJECT_INFO, include_deleted=True)
    assert next(item for item in deleted if item["column_key"] == "custom_project_info_note")[
        "is_deleted"
    ]

    window._v2_restore_project_info_custom_column("custom_project_info_note")
    assert "custom_project_info_note" in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]


def test_project_info_applies_service_column_preferences(loaded_window):
    from costflow.services.project_views import VIEW_PROJECT_INFO, ColumnPreferenceService

    window = loaded_window
    ColumnPreferenceService(window._costflow_db).set_hidden_columns(
        "local",
        VIEW_PROJECT_INFO,
        ["project_info_roof_area"],
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    assert "project_info_roof_area" not in [
        col.key for col in window._v2_dyn_grid.grid_model().columns()
    ]


def test_project_info_permission_denies_edit_visibility_and_save(loaded_window):
    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_profiles(
            user_id, org_id, display_name, email, status, created_at, updated_at
        ) VALUES('local', 'local', 'Read Only Local', 'local@example.test', 'active', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_roles(
            user_id, org_id, role, created_at, updated_at, is_deleted
        ) VALUES('local', 'local', 'guest', '1', '1', 0)
        """
    )
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PINFO-RO', 'Project Info Read Only', '1', '1')
        """
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_user_project_permissions(
            user_id, org_id, project_id, can_view, can_edit_profile,
            can_edit_mapping, can_import_budget, can_edit_contracts,
            can_generate_reports, created_at, updated_at, is_deleted
        ) VALUES('local', 'local', 'PINFO-RO', 1, 0, 0, 0, 0, 0, '1', '1', 0)
        """
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PINFO-RO")
    assert "project_info_house_type" not in row.editable_override
    col_index = [col.key for col in window._v2_dyn_grid.grid_model().columns()].index(
        "project_info_house_type"
    )
    model_index = window._v2_dyn_grid.grid_model().index(_grid_rows(window).index(row), col_index)
    assert not (window._v2_dyn_grid.grid_model().flags(model_index) & Qt.ItemFlag.ItemIsEditable)

    window._v2_on_cell_edited(row.row_id, "project_info_house_type", "", "Should Not Save")
    saved = db.fetchone(
        """
        SELECT house_type FROM cloud_project_profile
        WHERE org_id='local' AND project_id='PINFO-RO'
        """
    )
    assert saved is None


def test_project_mapping_editor_commits_service_layer(loaded_window):
    from PyQt6.QtWidgets import QDialog, QListWidget, QPushButton

    from costflow.db import FlowTransactionDAO
    from costflow.project_map import Project, ProjectIndex, VendorIndex

    window = loaded_window
    db = window._costflow_db
    window._costflow_projects = ProjectIndex([Project(project_id="AUTO-1", name="Raw Token")])
    window._costflow_vendors = VendorIndex([])
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PMAP-1', 'Project Mapping Smoke', '1', '1')
        """
    )
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'AUTO-1', 'Raw Token', '1', '1')
        """
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "PMAP-FLOW-1",
                "source_key": "speed_lark",
                "source_row": 201,
                "sw_project_addr": "Raw Token",
                "recognized_project_id": "PMAP-1",
                "recognized_project_name": "Project Mapping Smoke",
                "recognized_project_state": "manual_override",
                "recognized_project_method": "manual",
                "amount": 800,
            }
        ],
    )

    warnings = window._v2_commit_project_mapping_service_changes(
        "PMAP-1",
        {"raw token": "Raw Token"},
        {},
        {"raw token": "PMAP-1"},
    )

    assert warnings == []
    mapping = window._costflow_db.fetchone(
        """
        SELECT project_id, mapping_state FROM cloud_project_mapping
        WHERE org_id='local' AND source_project_token='Raw Token'
        """
    )
    assert mapping["project_id"] == "PMAP-1"
    assert mapping["mapping_state"] == "manual_override"
    flow_row = window._costflow_db.fetchone(
        """
        SELECT recognized_project_id, recognized_project_state, recognized_project_method
        FROM flow_transactions
        WHERE record_key='PMAP-FLOW-1'
        """
    )
    assert flow_row["recognized_project_id"] == "PMAP-1"
    assert flow_row["recognized_project_state"] == "manual_override"

    restore_warnings = window._v2_commit_project_mapping_service_changes(
        "PMAP-1",
        {"raw token": "Raw Token"},
        {"raw token": "PMAP-1"},
        {},
    )
    assert restore_warnings == []
    restored_flow_row = window._costflow_db.fetchone(
        """
        SELECT recognized_project_id, recognized_project_method
        FROM flow_transactions
        WHERE record_key='PMAP-FLOW-1'
        """
    )
    assert restored_flow_row["recognized_project_id"] == "AUTO-1"
    assert restored_flow_row["recognized_project_method"] != "automatic_restore_pending"
    audit_count = window._costflow_db.fetchone(
        """
        SELECT COUNT(*) AS count FROM audit_log
        WHERE entity_type='project_mapping' AND entity_key='Raw Token'
        """
    )["count"]
    assert audit_count >= 2

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    window._v2_apply_summary_display_filter(project_ids={"PMAP-1"}, persist=False)
    summary_row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PMAP-1")

    captured_dialogs = []
    original_exec = QDialog.exec

    def capture_exec(dialog, *args, **kwargs):
        captured_dialogs.append(dialog)
        return QDialog.DialogCode.Rejected

    QDialog.exec = capture_exec
    try:
        window._v2_open_mapping_editor(summary_row.row_id)
    finally:
        QDialog.exec = original_exec
    assert captured_dialogs
    mapping_dialog = captured_dialogs[-1]
    assert "编辑项目" in mapping_dialog.windowTitle()
    assert mapping_dialog.findChildren(QListWidget)
    button_texts = {button.text() for button in mapping_dialog.findChildren(QPushButton)}
    assert {
        "只看未匹配 token",
        "只看低置信度 token",
        "查看受影响流程明细",
        "恢复系统自动识别",
        "应用并刷新",
        "取消",
    } <= button_texts

    opened = []
    original_open_mapping_editor = window._v2_open_mapping_editor
    window._v2_open_mapping_editor = lambda row_id: opened.append(row_id)
    try:
        window._v2_adjust_project_mapping(summary_row.row_id)
    finally:
        window._v2_open_mapping_editor = original_open_mapping_editor
    assert opened == [summary_row.row_id]


def test_report_browser_entry_generates_global_report(loaded_window, tmp_path):
    from PyQt6.QtWidgets import (
        QCheckBox,
        QLineEdit,
        QPushButton,
        QTableWidget,
        QTabWidget,
        QTextEdit,
    )

    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'PREP-1', 'Report Smoke', '1', '1')
        """
    )

    generated = window._v2_generate_global_report("weekly")
    dlg = window._v2_open_report_browser()

    row = window._costflow_db.fetchone(
        """
        SELECT id FROM cloud_report_snapshots
        WHERE org_id='local' AND id=?
        """,
        (generated.snapshot_id,),
    )
    assert row["id"] == generated.snapshot_id

    snapshot = window._v2_generate_scoped_report("weekly", "project_id", "PREP-1")
    assert snapshot.snapshot_id
    project_dlg = window._v2_open_report_browser("project_id", "PREP-1")

    assert dlg is not None
    version_table = dlg.findChild(QTableWidget, "report_browser_version_table")
    revision_table = dlg.findChild(QTableWidget, "report_browser_revision_table")
    tabs = dlg.findChild(QTabWidget, "report_browser_snapshot_tabs")
    period_edit = dlg.findChild(QLineEdit, "report_browser_period_edit")
    schedule_enabled = dlg.findChild(QCheckBox, "report_browser_schedule_enabled")
    save_schedule = dlg.findChild(QPushButton, "report_browser_save_schedule_btn")
    final_editor = dlg.findChild(QTextEdit, "report_browser_final_editor")
    assert version_table is not None and version_table.rowCount() >= 1
    assert revision_table is not None and revision_table.rowCount() >= 1
    assert tabs is not None and tabs.count() >= 7
    assert period_edit is not None
    assert schedule_enabled is not None and save_schedule is not None
    assert final_editor is not None
    assert "CostFlow 成本周报" in final_editor.toPlainText()

    period_edit.setText("2099-W01")
    weekly_btn = dlg.findChild(QPushButton, "report_browser_generate_weekly_btn")
    assert weekly_btn is not None
    weekly_btn.click()
    generated_row = window._costflow_db.fetchone(
        """
        SELECT period_key FROM cloud_report_versions
        WHERE org_id='local' AND report_type='weekly' AND period_key='2099-W01'
        """
    )
    assert generated_row["period_key"] == "2099-W01"

    assert project_dlg is not None
    project_version_table = project_dlg.findChild(QTableWidget, "report_browser_version_table")
    assert project_version_table is not None and project_version_table.rowCount() == 1
    assert project_version_table.item(0, 1).text() == "project_id"
    assert project_version_table.item(0, 2).text() == "PREP-1"

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary_row = next(r for r in _grid_rows(window) if r.raw_cells.get("project_id") == "PREP-1")
    opened = []
    original_open = window._v2_open_report_browser
    window._v2_open_report_browser = lambda scope_type="", scope_key="": opened.append(
        (scope_type, scope_key)
    )
    try:
        window._v2_open_project_weekly_report(summary_row.row_id)
    finally:
        window._v2_open_report_browser = original_open
    assert opened == [("project_id", "PREP-1")]

    final_editor.setHtml("<h1>Edited Report</h1><p>Manual note from UI</p>")
    word_path = str(tmp_path / "edited_report.doc")
    pdf_path = str(tmp_path / "edited_report.pdf")
    assert dlg.export_word(word_path) == word_path
    assert dlg.export_pdf(pdf_path) == pdf_path
    assert "Manual note from UI" in (tmp_path / "edited_report.doc").read_text(encoding="utf-8")
    assert (tmp_path / "edited_report.pdf").stat().st_size > 0


def test_special_module_ui_helpers_write_services(loaded_window):
    import json

    from costflow.db import FlowTransactionDAO
    from costflow.services.special_modules import (
        ContractLedgerService,
        WorkerMasterRow,
        WorkerMasterService,
    )
    from costflow.views.contract_ledger_dialog import ContractLedgerImportDialog

    window = loaded_window
    assert not window._v2_top_toolbar.btn_special_modules.isHidden()

    contract_id = window._v2_upsert_contract_ledger_row(
        {
            "contract_no": "UI-C-1",
            "contract_name": "UI Contract",
            "vendor": "Vendor UI",
            "vendor_id": "V-UI",
            "contract_amount": "1200",
            "scope_cost_code": "01-00-0010",
            "split_amount": "1200",
            "project_id": "P1",
            "payment_terms": "Net 30",
            "signed_date": "2026-06-01",
            "remark": "Smoke row",
            "contract_plan_no": "CP-1",
            "contract_plan_name": "Plan One",
            "contract_type": "Subcontract",
            "contract_status": "signed",
            "contract_kind": "主合同",
            "attachment_url": "https://example.test/contract",
        }
    )
    assert window._costflow_db.fetchone(
        "SELECT id FROM cloud_contract_ledger WHERE id=?",
        (contract_id,),
    )
    saved = window._costflow_db.fetchone(
        "SELECT vendor_id, contract_type, attachment_url FROM cloud_contract_ledger WHERE id=?",
        (contract_id,),
    )
    assert saved["vendor_id"] == "V-UI"
    assert saved["contract_type"] == "Subcontract"
    assert saved["attachment_url"] == "https://example.test/contract"

    dialog = window._v2_build_contract_ledger_dialog()
    assert dialog.objectName() == "contract_ledger_dialog"
    assert dialog.findChild(QPushButton, "contract_ledger_save_btn").isEnabled()
    assert dialog.findChild(QPushButton, "contract_ledger_import_btn") is not None
    table = dialog.findChild(QTableWidget, "contract_ledger_table")
    assert table is not None and table.rowCount() >= 1
    assert dialog.findChild(QLineEdit, "contract_ledger_field_attachment_url") is not None

    dialog.findChild(QLineEdit, "contract_ledger_field_contract_no").setText("UI-C-2")
    dialog.findChild(QLineEdit, "contract_ledger_field_contract_name").setText("UI Contract Two")
    dialog.findChild(QLineEdit, "contract_ledger_field_vendor").setText("Vendor Two")
    dialog.findChild(QLineEdit, "contract_ledger_field_contract_amount").setText("200")
    dialog.findChild(QLineEdit, "contract_ledger_field_contract_split_scope_cost_code").setText(
        "01-00-0020"
    )
    dialog.findChild(QLineEdit, "contract_ledger_field_contract_split_amount").setText("200")
    dialog.findChild(QLineEdit, "contract_ledger_field_project_id").setText("P1")
    dialog.findChild(QLineEdit, "contract_ledger_field_contract_status").setText("signed")
    dialog.findChild(QPushButton, "contract_ledger_save_btn").click()
    assert window._costflow_db.fetchone(
        "SELECT id FROM cloud_contract_ledger WHERE contract_no='UI-C-2'"
    )

    import_dialog = ContractLedgerImportDialog(
        pd.DataFrame(
            [
                {
                    "Contract No": "UI-C-3",
                    "Contract Name": "Import Contract",
                    "Vendor": "Import Vendor",
                    "Contract Amount": 300,
                    "Contract Split Cost Code": "flow-code-needs-confirm",
                    "Contract Split Amount": 300,
                    "Project ID": "P1",
                    "Contract Status": "signed",
                }
            ]
        ),
        ContractLedgerService(window._costflow_db),
        parent=window,
    )
    assert import_dialog.preview.warnings
    assert import_dialog.findChild(QCheckBox, "contract_import_confirm_project_vendor") is not None

    labor_entries = window._v2_parse_labor_entries_for_ui()
    assert labor_entries
    assert window._v2_confirm_labor_entries_for_ui(labor_entries[:1]) == 1

    WorkerMasterService(window._costflow_db).upsert_worker(
        WorkerMasterRow(
            "Bin He",
            trade="labor",
            day_rate=350,
            scope_cost_code="01-00-0010",
        )
    )
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', 'P-LAB', 'Labor Project', '1', '1')
        """
    )
    window._costflow_db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_mapping(
            org_id, source_project_token, project_id, mapping_state,
            mapping_method, confidence, created_at, updated_at
        ) VALUES('local', '715 sunnyvale saratoga rd', 'P-LAB',
            'manual_override', 'manual', 1, '1', '1')
        """
    )
    window._costflow_records = list(window._costflow_records) + [
        {
            "payee": "Bin He",
            "desc_reason": "Bin He labor allocation",
            "desc_details": "6 days at 715 sunnyvale saratoga rd",
            "amount": "2100",
            "request_no": "LAB-UI-1",
            "sw_cost_code": "FLOW-LAB",
        }
    ]
    labor_dialog = window._v2_build_labor_analysis_dialog()
    assert labor_dialog.objectName() == "labor_analysis_dialog"
    assert labor_dialog.findChild(QPushButton, "labor_analysis_confirm_selected_btn") is not None
    assert labor_dialog.findChild(QCheckBox, "labor_analysis_pending_only") is not None
    parsed_table = labor_dialog.findChild(QTableWidget, "labor_analysis_entries_table")
    confirmed_table = labor_dialog.findChild(QTableWidget, "labor_analysis_confirmed_table")
    assert parsed_table is not None and confirmed_table is not None

    headers = [
        parsed_table.horizontalHeaderItem(idx).text() for idx in range(parsed_table.columnCount())
    ]
    for label in (
        "工种",
        "工人姓名",
        "累计工时",
        "项目名称",
        "Project ID",
        "scope_cost_code",
        "备注",
    ):
        assert label in headers
    worker_col = headers.index("工人姓名")
    project_col = headers.index("Project ID")
    project_name_col = headers.index("项目名称")
    remark_col = headers.index("备注")
    target_row = next(
        row
        for row in range(parsed_table.rowCount())
        if parsed_table.item(row, worker_col).text() == "Bin He"
    )
    assert parsed_table.item(target_row, headers.index("日薪")).text() == "350"
    assert parsed_table.item(target_row, headers.index("scope_cost_code")).text() == "01-00-0010"
    assert parsed_table.item(target_row, project_col).text() == "P-LAB"
    assert parsed_table.item(target_row, project_name_col).text() == "Labor Project"
    assert "项目映射表自动匹配" in parsed_table.item(target_row, remark_col).text()
    parsed_table.item(target_row, remark_col).setText("UI confirmed row")
    parsed_table.selectRow(target_row)
    labor_dialog.findChild(QPushButton, "labor_analysis_confirm_selected_btn").click()

    saved_labor = window._costflow_db.fetchone(
        "SELECT project_id, raw_json FROM cloud_labor_entries WHERE source_request_no='LAB-UI-1'"
    )
    assert saved_labor["project_id"] == "P-LAB"
    raw_labor = json.loads(saved_labor["raw_json"])
    assert raw_labor["remark"] == "UI confirmed row"
    assert raw_labor["scope_cost_code"] == "01-00-0010"
    assert confirmed_table.rowCount() >= 1
    window._costflow_records = [r for r in window._costflow_records if hasattr(r, "record_id")]
    window._v2_filtered_ids = None

    FlowTransactionDAO(window._costflow_db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "SUP-1",
                "source_key": "speed_lark",
                "source_row": 1,
                "payee": "Raw UI Payee",
                "amount": 100,
            },
            {
                "record_key": "SUP-2",
                "source_key": "speed_lark",
                "source_row": 2,
                "payee": "Vendor A",
                "amount": 200,
            },
        ],
    )
    window._costflow_db.execute(
        """
        INSERT OR IGNORE INTO cloud_vendor_master(
            org_id, vendor_id, vendor_name, created_at, updated_at
        ) VALUES('local', 'V-UI', 'Vendor UI', '1', '1')
        """
    )
    window._costflow_db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('SUP-1-L1', 1, NULL, 1, 0, 'P1', 100, 1)
        """
    )
    result = window._v2_map_supplier_for_ui("Raw UI Payee", "V-UI", "Vendor UI")
    assert result.affected_record_keys == ("SUP-1",)

    from costflow.project_map import Vendor, VendorIndex

    window._costflow_vendors = VendorIndex([Vendor(vendor_id="V-UI", name="Vendor UI")])
    supplier_dialog = window._v2_build_supplier_maintenance_dialog()
    assert supplier_dialog.objectName() == "supplier_maintenance_dialog"
    vendor_table = supplier_dialog.findChild(QTableWidget, "supplier_maintenance_vendor_table")
    mapping_table = supplier_dialog.findChild(QTableWidget, "supplier_maintenance_mapping_table")
    unmapped_table = supplier_dialog.findChild(QTableWidget, "supplier_maintenance_unmapped_table")
    raw_payee_edit = supplier_dialog.findChild(QLineEdit, "supplier_maintenance_raw_payee_edit")
    vendor_id_edit = supplier_dialog.findChild(QLineEdit, "supplier_maintenance_vendor_id_edit")
    vendor_name_edit = supplier_dialog.findChild(QLineEdit, "supplier_maintenance_vendor_name_edit")
    save_btn = supplier_dialog.findChild(QPushButton, "supplier_maintenance_save_btn")
    assert vendor_table is not None and vendor_table.rowCount() >= 1
    assert mapping_table is not None and mapping_table.rowCount() >= 1
    assert unmapped_table is not None and unmapped_table.rowCount() >= 1
    assert (
        raw_payee_edit is not None and vendor_id_edit is not None and vendor_name_edit is not None
    )
    assert save_btn is not None
    vendor_table.cellClicked.emit(0, 0)
    unmapped_row = next(
        row
        for row in range(unmapped_table.rowCount())
        if unmapped_table.item(row, 0).text() == "Vendor A"
    )
    unmapped_table.cellDoubleClicked.emit(unmapped_row, 0)
    assert raw_payee_edit.text() == "Vendor A"
    assert vendor_id_edit.text() == "V-UI"
    assert vendor_name_edit.text() == "Vendor UI"
    save_btn.click()
    saved_mapping = window._costflow_db.fetchone(
        """
        SELECT vendor_id, vendor_name FROM cloud_vendor_mapping
        WHERE org_id='local' AND raw_vendor_name='Vendor A'
        """
    )
    assert saved_mapping["vendor_id"] == "V-UI"
    saved_flow = window._costflow_db.fetchone(
        """
        SELECT recognized_vendor_id, recognized_vendor_state
        FROM flow_transactions WHERE record_key='SUP-2'
        """
    )
    assert saved_flow["recognized_vendor_id"] == "V-UI"
    assert saved_flow["recognized_vendor_state"] == "manual_override"
    assert any(
        supplier_dialog.mapping_table.item(row, 0).text() == "Vendor A"
        for row in range(supplier_dialog.mapping_table.rowCount())
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert any(
        row.cells.get("vendor_id") == "V-UI" for row in window._v2_dyn_grid.grid_model().rows()
    )

    window._v2_open_contract_ledger_browser()
    window._v2_open_labor_analysis()
    window._v2_open_worker_maintenance()
    window._v2_open_supplier_maintenance()


def test_scoped_window_and_right_click_service_integration(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary_rows = window._v2_dyn_grid.grid_model().rows()
    summary_row = summary_rows[0]

    assert window._v2_filter_status is not None
    assert window._v2_clear_filters_btn is not None
    assert window._v2_clear_header_filters_btn is not None
    assert window._v2_view_filters_btn is not None

    actions = window._v2_right_click_service_actions(
        summary_row.row_id,
        "summary_total_paid",
    )
    assert {action.action_id for action in actions} >= {
        "translate.selected_cells",
        "download.selected_rows",
        "ai.analyze_selection",
        "details.modify",
    }

    values = window._v2_grid_row_values_for_context(summary_row.row_id)
    project_id = str(values.get("summary_project_id") or "").strip()
    if not project_id and str(summary_row.row_id).startswith("summary-"):
        project_id = str(summary_row.row_id)[len("summary-") :].strip()
    scoped_rows = window._v2_scoped_summary_rows("project_id", project_id)
    assert scoped_rows
    for row in scoped_rows:
        row_project_id = str(row.raw_cells.get("summary_project_id") or "").strip()
        row_key = str(row.row_id).removeprefix("summary-").strip()
        assert row_project_id == project_id or row_key == project_id

    dlg = window._v2_open_scoped_project_window(summary_row.row_id)
    assert dlg is not None
    assert dlg.windowModality() == Qt.WindowModality.NonModal
    assert dlg.findChild(QLineEdit, "scoped_workbench_filter_edit") is not None
    assert dlg.findChild(QPushButton, "scoped_workbench_hide_column_btn") is not None
    assert dlg.findChild(QPushButton, "scoped_workbench_clear_filters_btn") is not None
    assert dlg.findChild(QPushButton, "scoped_workbench_clear_sorts_btn") is not None
    assert dlg.findChild(QLabel, "scoped_workbench_filter_status") is not None
    assert dlg.findChild(QLabel, "scoped_workbench_sort_status") is not None
    assert dlg.grid.grid_model().rows()
    dlg.set_view_mode(ViewMode.FLOW)
    assert dlg.grid.grid_model().columns()
    dlg.set_view_mode(ViewMode.COST_SUMMARY)

    edited_row = dlg.grid.grid_model().rows()[0]
    edited_project_id = (
        edited_row.raw_cells.get("summary_project_id")
        or edited_row.raw_cells.get("project_id")
        or str(edited_row.row_id).removeprefix("summary-")
    )
    old_value = edited_row.cells.get("summary_pending_cost", "")
    dlg._cell_edited(edited_row.row_id, "summary_pending_cost", old_value, "777")
    saved_override = window._costflow_db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id=? AND field_key='override_pending_cost'
        """,
        (edited_project_id,),
    )
    assert saved_override["override_value"] == "777"

    selected = [
        row.raw_cells.get("summary_project_id")
        or row.cells.get("summary_project_id")
        or str(row.row_id).removeprefix("summary-")
        for row in summary_rows
        if str(row.row_id).startswith("summary-")
    ][:2]
    assert len(selected) == 2
    for idx, pid in enumerate(selected):
        window._costflow_db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', ?, ?, '1', '1')
            ON CONFLICT(org_id, project_id) DO UPDATE SET
                project_name=excluded.project_name,
                updated_at='1',
                is_deleted=0
            """,
            (pid, f"Scoped Project {idx + 1}"),
        )
        window._costflow_db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, project_type, cost_owner, created_at, updated_at
            ) VALUES('local', ?, ?, ?, '1', '1')
            ON CONFLICT(org_id, project_id) DO UPDATE SET
                project_type=excluded.project_type,
                cost_owner=excluded.cost_owner,
                updated_at='1',
                is_deleted=0
            """,
            (pid, f"Scoped Type {idx + 1}", f"Scoped Owner {idx + 1}"),
        )
    owner_dlg = window._v2_open_scoped_cost_summary_window(
        "cost_owner",
        "Scoped Owner 1",
        scope_keys=("Scoped Owner 1", "Scoped Owner 2"),
    )
    assert owner_dlg is not None
    owner_projects = {
        row.raw_cells.get("summary_project_id") for row in owner_dlg.grid.grid_model().rows()
    }
    assert set(selected).issubset(owner_projects)
    type_dlg = window._v2_open_scoped_cost_summary_window(
        "project_type",
        "Scoped Type 1",
        scope_keys=("Scoped Type 1", "Scoped Type 2"),
    )
    assert type_dlg is not None
    type_projects = {
        row.raw_cells.get("summary_project_id") for row in type_dlg.grid.grid_model().rows()
    }
    assert set(selected).issubset(type_projects)

    from costflow.services.project_views import ColumnPreferenceService
    from costflow.services.scoped_views import scoped_column_view_key

    first_col = dlg.grid.grid_model().columns()[0].key
    dlg.hide_selected_columns(first_col)
    hidden_key = scoped_column_view_key(dlg.scope, ViewMode.COST_SUMMARY)
    persisted = ColumnPreferenceService(window._costflow_db).hidden_columns("local", hidden_key)
    assert first_col in persisted
    dlg2 = window._v2_open_scoped_project_window(summary_row.row_id)
    assert (
        ColumnPreferenceService(window._costflow_db).hidden_columns("local", hidden_key)
        == persisted
    )
    dlg2.close()

    opened = []
    original_open = window._v2_open_scoped_project_window
    window._v2_open_scoped_project_window = lambda row_id: opened.append(row_id)
    try:
        window._v2_on_row_double_clicked(summary_row.row_id, "summary_project_name")
    finally:
        window._v2_open_scoped_project_window = original_open
    assert opened == [summary_row.row_id]


def test_header_menu_sort_and_filter_renders_fewer_rows(loaded_window, sample_projects):
    from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec

    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    before = len(window._v2_dyn_grid.grid_model().rows())
    assert before > 0
    col_key = window._v2_dyn_grid.grid_model().columns()[0].key
    sample_value = str(window._v2_dyn_grid.grid_model().rows()[0].cells.get(col_key, "") or "X")
    window._v2_grid_header_filters = {
        col_key: HeaderFilterSpec(
            column_key=col_key,
            text_mode=TEXT_CONTAINS,
            text_query=sample_value[: max(1, len(sample_value) // 2)],
        )
    }
    window._v2_grid_header_sorts = {col_key: "asc"}
    window._v2_apply_header_filters()
    after = len(window._v2_dyn_grid.grid_model().rows())
    assert after <= before
    assert "排序" in window._v2_sort_status.text()


def test_unified_context_menu_actions_visible(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    row = _record_rows(window)[0]
    col_key = window._v2_dyn_grid.grid_model().columns()[0].key
    menu = window._v2_build_grid_context_menu(
        window._v2_dyn_grid,
        row.row_id,
        col_key,
    )
    labels = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert any("翻译" in label for label in labels)
    assert any("修改详情" in label or "公式来源" in label for label in labels)
    assert not any(action.text() == "统一动作服务" for action in menu.actions())


def test_scoped_window_resolves_project_count_from_ui_overrides(loaded_window, sample_projects):
    import json

    from costflow.db import FlowTransactionDAO, SettingsDAO

    window = loaded_window
    db = window._costflow_db
    project_id = "SCOPE-UI-1"
    db.execute(
        """
        INSERT OR IGNORE INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at
        ) VALUES('local', ?, 'Scoped Override Project', '1', '1')
        """,
        (project_id,),
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, created_at, updated_at
        ) VALUES('local', ?, '', '', '1', '1')
        ON CONFLICT(org_id, project_id) DO UPDATE SET
            project_type='', cost_owner='', updated_at='1'
        """,
        (project_id,),
    )
    FlowTransactionDAO(db).replace_source(
        "speed_lark",
        [
            {
                "record_key": "scope-ui-1",
                "source_key": "speed_lark",
                "source_row": 9001,
                "sw_project_addr": project_id,
                "recognized_project_id": project_id,
                "recognized_project_name": "Scoped Override Project",
                "recognized_project_state": "confirmed",
                "amount": 880,
            }
        ],
    )
    db.execute(
        """
        INSERT OR REPLACE INTO split_rows(
            row_id, record_id, parent_row_id, level, sort_order,
            project_name, split_amount, updated_at
        ) VALUES('scope-ui-1-L1', 9001, NULL, 1, 0, ?, 880, 1)
        """,
        (project_id,),
    )
    SettingsDAO(db).set(
        "analysis_overrides",
        json.dumps(
            {
                f"summary-{project_id}": {
                    "summary_project_id": project_id,
                    "summary_cost_owner": "Override Owner",
                    "summary_project_type": "Override Type",
                }
            },
            ensure_ascii=False,
        ),
    )
    from costflow.services.scoped_views import Scope

    scope = Scope("cost_owner", "Override Owner", ("Override Owner",))
    window._v2_prepare_scoped_workbench_data(scope)
    dlg = window._v2_open_scoped_cost_summary_window(
        "cost_owner",
        "Override Owner",
        scope_keys=("Override Owner",),
    )
    assert dlg is not None
    assert len(dlg._project_ids) == 1
    assert project_id in dlg._project_ids
    summary_rows = dlg.grid.grid_model().rows()
    assert summary_rows
    assert not any(str(row.row_id).startswith("summary-unconfirmed:") for row in summary_rows)
    assert summary_rows[0].cells.get("summary_paid_amount", "").strip()
    dlg.set_view_mode(ViewMode.FEE_CATEGORY)
    fee_rows = dlg.grid.grid_model().rows()
    assert fee_rows
    assert any(
        str(row.cells.get("fee_dynamic_cost") or row.cells.get("split_amount") or "").strip()
        for row in fee_rows
    )


def test_scoped_window_header_filter_and_context_menu(loaded_window, sample_projects):
    from costflow.views.excel_header_menu import HeaderFilterSpec

    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    summary_row = window._v2_dyn_grid.grid_model().rows()[0]
    dlg = window._v2_open_scoped_project_window(summary_row.row_id)
    assert dlg is not None
    assert dlg._on_header_menu_request is not None
    dlg.search_edit.clear()
    dlg._header_filters().clear()
    dlg._header_sorts().clear()
    dlg.apply_local_filter()
    assert dlg._base_rows
    before = len(dlg.grid.grid_model().rows())
    assert before > 0

    col_key = None
    sample_value = None
    visible_keys = {c.key for c in dlg.grid.grid_model().columns()}
    for row in dlg._base_rows:
        for key in visible_keys:
            val = str(row.cells.get(key, "") or "").strip()
            if val:
                col_key, sample_value = key, val
                break
        if col_key:
            break
    assert col_key and sample_value

    dlg._header_filters()[col_key] = HeaderFilterSpec(
        column_key=col_key,
        selected_values=frozenset({sample_value}),
    )
    dlg.apply_local_filter()
    filtered_rows = dlg.grid.grid_model().rows()
    assert 0 < len(filtered_rows) <= before
    menu = window._v2_build_grid_context_menu(
        dlg.grid,
        filtered_rows[0].row_id,
        col_key,
        view_mode=dlg._mode,
    )
    assert menu.actions()


def test_filter_sort_channel_ui_and_clear(loaded_window, sample_projects):
    from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec

    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    rows = window._v2_dyn_grid.grid_model().rows()
    assert rows
    col_key = window._v2_dyn_grid.grid_model().columns()[0].key
    sample_value = str(rows[0].cells.get(col_key, "") or "SMOKE_FILTER_VALUE")

    window._v2_grid_header_filters = {
        col_key: HeaderFilterSpec(
            column_key=col_key,
            text_mode=TEXT_CONTAINS,
            text_query=sample_value[: max(1, len(sample_value) // 2)],
        )
    }
    window._v2_apply_header_filters()
    assert "表头" in window._v2_filter_status.text() or "筛选：" in window._v2_filter_status.text()

    window._v2_clear_all_view_filters()
    assert not window._v2_grid_header_filters
    assert "表头" not in window._v2_filter_status.text()
    assert "项目" in window._v2_filter_status.text()


def test_cell_edit_and_undo(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    target = _record_rows(window)[0]
    record = window._record_by_id(target.record_id)
    original = record.get("remark")

    window._v2_on_cell_edited(target.row_id, "remark", original, "AUTOTEST_REMARK")
    assert record.get("remark") == "AUTOTEST_REMARK"
    assert window._v2_undo_stack.count() == 1

    window._v2_undo_stack.undo()
    assert record.get("remark") == original


def test_plan_acceptance_dialog_opens_and_lists_items(loaded_window):
    from PyQt6.QtWidgets import QTableWidget

    from costflow.services.plan_acceptance import AcceptanceStatus, PlanAcceptanceService
    from costflow.views.plan_acceptance_dialog import PlanAcceptanceDialog

    window = loaded_window
    toolbar = window._v2_top_toolbar
    assert toolbar is not None
    assert getattr(toolbar, "btn_plan_acceptance", None) is not None

    window._v2_on_toolbar_action("acceptance.open", {})
    dialog = getattr(window, "_plan_acceptance_dialog", None)
    assert dialog is not None
    assert dialog.isVisible()

    table = dialog.findChild(QTableWidget)
    assert table is not None
    assert table.rowCount() >= 30

    items = PlanAcceptanceService().evaluate(window)
    statuses = {item.status for item in items}
    assert AcceptanceStatus.UI_READY in statuses
    assert AcceptanceStatus.SERVICE_ONLY in statuses
    assert AcceptanceStatus.MISSING in statuses

    dialog.refresh()
    assert dialog._summary_label.text().startswith("共 ")

    standalone = PlanAcceptanceDialog(
        evaluate_fn=lambda: PlanAcceptanceService().evaluate(window),
        open_action_fn=window._v2_on_toolbar_action,
        parent=window,
    )
    standalone.refresh()
    assert standalone._table.rowCount() >= 30

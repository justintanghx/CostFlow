# MainWindow Extraction Map

This file is a working refactor map for `CostFlow.py::MainWindow`. It groups the current methods by responsibility so future moves can be reviewed in small, behavior-preserving batches.

Generated from static inspection of `CostFlow.py`, CodeGraph callers/callees, and the repeatable AST audit in `code_audit_report.txt`.

## Current Role

`MainWindow` currently owns application orchestration across UI, workbook load, v2 state, legacy state, refresh workers, grid rendering, filters, persistence, AI, translation, data imports, downloads, and summary/matrix views. It should become a thin shell that wires controllers and views.

## Extraction Clusters

### 1. App Bootstrap And UI Shell

Primary methods:

- `__init__`
- `initUI`
- `apply_branding`
- `excel_requirements_text`
- `show_excel_requirements`
- `closeEvent`
- `script_dir`
- `show_about`

Dependencies:

- PyQt widgets/layouts
- `lark_pro.views.toolbar.TopToolbar`
- `lark_pro.views.ribbon.ExcelRibbon`
- Feature flags `USE_NEW_PIPELINE`, `USE_NEW_GRID`

Future target:

- `app/main_window.py`
- `app/bootstrap.py`

### 2. Workbook Load And v2 State Initialization

Primary methods:

- `load_default_excel`
- `select_excel_file`
- `load_excel`
- `set_loading_state`
- `_v2_load_workbook`
- `_on_v2_loaded`
- `_on_v2_load_failed`
- `on_excel_loaded`
- `on_excel_failed`
- `_maybe_start_split_precompute`
- `_on_split_precompute_progress`
- `_on_split_precompute_finished`
- `_on_split_precompute_failed`
- `ensure_lark_pro`

Dependencies:

- `LarkProLoadWorker`
- `ExcelLoadWorker` fallback
- `lark_pro.loader.load_total_sheet`
- `lark_pro.cost_code.load_cost_codes`
- `lark_pro.project_map.load_projects`, `load_vendors`
- `lark_pro.split_engine.SplitEngine`
- `lark_pro.services.split_cache.SplitCacheService`

Future target:

- `workers/load_worker.py`
- `app/controllers/workbook_controller.py`

Important invariant:

- `_on_v2_loaded` rebuilds both `_lark_pro_records` and legacy `all_records`; downloads still rely on the legacy dict bridge.

### 3. Lark And Ramp Refresh Orchestration

Primary methods:

- `ask_initial_lark_refresh`
- `ask_manual_data_refresh`
- `refresh_active`
- `start_lark_data_refresh`
- `_start_next_lark_source_refresh`
- `_create_source_refresh_worker`
- `set_refresh_ui`
- `restore_after_refresh`
- `on_lark_refresh_progress`
- `update_lark_refresh_stage`
- `on_lark_source_refresh_progress`
- `set_source_refresh_progress`
- `on_ramp_refresh_progress`
- `update_ramp_refresh_stage`
- `show_lark_refresh_login_warning`
- `show_ramp_refresh_action_warning`
- `confirm_ramp_manual_download_link`
- `on_source_refresh_succeeded`
- `on_source_refresh_failed`
- `schedule_refresh_reload`
- `_run_scheduled_refresh_reload`
- `finish_combined_refresh_if_ready`
- `start_deferred_workbook_recalculate`
- `on_deferred_recalculate_succeeded`
- `on_deferred_recalculate_failed`

Dependencies:

- `SpeedLarkRefreshWorker`
- `PaymentLarkRefreshWorker`
- `RampDataRefreshWorker`
- `WorkbookRecalculateWorker`
- `AutoCacheService`
- Workbook path/source metadata state

Future target:

- `app/controllers/refresh_controller.py`
- `integrations/lark_export/`
- `integrations/ramp_export/`

### 4. Project And Vendor Resolution

Primary methods:

- `_refresh_project_filter_candidates`
- `_auto_resolve_project_addresses`
- `_dropdown_options`
- `_load_custom_projects`
- `_save_custom_projects`
- `_register_custom_project_value`
- `_v2_project_aliases`
- `_v2_project_alias_ignores`
- `_v2_vendor_aliases`
- `_v2_save_project_alias`
- `_v2_project_resolver`
- `_v2_vendor_resolver`
- `_v2_adjust_project_mapping`

Dependencies:

- `lark_pro.project_map.ProjectResolver`
- `lark_pro.project_map.VendorResolver`
- `SettingsDAO`
- `ProjectFilterWidget`

Future target:

- `app/controllers/project_resolution_controller.py`

### 5. Filtering, Header State, And Search

Primary methods:

- `apply_filters`
- `_v2_apply_filters`
- `_v2_project_filter_signature`
- `_v2_handle_project_filter_change`
- `_v2_clear_project_scoped_state`
- `_v2_show_project_select_hint`
- `_v2_combo_field_values`
- `_v2_record_matches_combo`
- `_v2_record_matches_combo_condition`
- `_v2_project_filter_match`
- `_v2_compute_project_hide_ids`
- `_v2_show_grid_header_menu`
- `_v2_apply_header_filters`
- `_v2_update_header_markers`
- `_v2_update_sort_status_label`
- `_v2_clear_all_header_sorts`
- `_v2_apply_header_filters_to_rows`
- `_v2_persist_active_filters`
- `_v2_flush_active_filters`
- `_v2_collect_project_filter_payload`
- `_v2_collect_combo_filter_payload`
- `_v2_collect_source_filter_payload`
- `_v2_collect_header_filter_payload`
- `_v2_restore_active_filters`
- `_v2_restore_source_filter`
- `_v2_restore_header_filter`
- `_v2_restore_combo_filter`
- `_v2_restore_project_filter`
- `show_search_dialog`
- `jump_to_cell`
- `_v2_jump_to_cell`

Dependencies:

- `ProjectFilterWidget`
- `ComboFilterPanel`
- `ExcelHeaderMenu`
- `RecordTableModel` and hidden legacy table state

Future target:

- `app/controllers/filter_controller.py`

### 6. Grid Rendering, Matrix Mode, And Column State

Primary methods:

- `_v2_refresh_grid`
- `_v2_on_view_mode_changed`
- `_v2_update_flow_group_cost_button`
- `_v2_on_flow_group_cost_toggled`
- `_v2_update_metric_mode_button`
- `_v2_on_metric_mode_toggled`
- `_v2_update_subject_group_buttons`
- `_v2_column_keys_for_group`
- `_v2_current_column_group_id`
- `_v2_on_group_toggle`
- `_v2_apply_grid_column_state_only`
- `_v2_collapsed_groups_for_mode`
- `_v2_matrix_eligible_projects`
- `_v2_matrix_groups`
- `_v2_matrix_canonical_projects`
- `_v2_matrix_expanded_for_mode`
- `_v2_toggle_matrix_project`
- `_v2_persist_matrix_expanded`
- `_v2_toggle_matrix_disabled`
- `_v2_matrix_expand_all`
- `_v2_matrix_collapse_all`
- `_v2_matrix_detail_keys_for_mode`
- `_v2_open_matrix_detail_dialog`
- `_v2_matrix_anchor_count`
- `_v2_update_matrix_ui`
- `_v2_restore_matrix_expanded`
- `_v2_persist_matrix_disabled`
- `_v2_persist_matrix_detail_keys`
- `_v2_persist_collapsed_groups`
- `_v2_freeze_at_current`
- `_v2_unfreeze`
- `_v2_update_freeze_status`
- `_v2_apply_frozen_count_for_mode`
- `_v2_remember_frozen_count_for_mode`
- `_v2_persist_frozen_counts`
- `_v2_remember_header_state_for_mode`
- `_v2_load_header_state_for_mode`
- `_v2_open_column_dialog`
- `_v2_default_hidden_keys_for_mode`
- `_v2_hidden_keys_for_mode`
- `_v2_remember_hidden_keys_for_mode`
- `_v2_persist_hidden_keys`

Dependencies:

- `lark_pro.views.grid.Grid`
- `lark_pro.views.grid_columns`
- `lark_pro.views.presenter.build_rows`, `build_matrix_rows`, `build_footer_row`
- `SplitEngine`
- Cost code/project/vendor resolvers

Future target:

- `app/controllers/grid_controller.py`

### 7. Persistence, Cache, And Local Save

Primary methods:

- `_v2_mark_db_dirty`
- `_v2_cached_refresh_input`
- `_v2_user_modified_cells`
- `_v2_user_modified_cells_uncached`
- `_v2_adjustment_logs`
- `_v2_adjustment_logs_uncached`
- `_v2_current_user_name`
- `_v2_log_adjustment`
- `_v2_persist_split_records`
- `_v2_save_local`
- `_cloud_sync_action`
- `_v2_open_cache_folder`
- `_v2_snapshot_now`
- `_v2_export_latest_snapshot`
- `_v2_show_protected_cells_dialog`

Dependencies:

- `lark_pro.db.*DAO`
- `AutoCacheService`
- `SplitCacheService`
- `lark_pro.services.local_save.save_user_edits_to_workbook`
- `lark_pro.services.cloud.CloudClient`

Future target:

- `app/controllers/persistence_controller.py`

### 8. Cell Editing, Split Rows, Contracts, And Undo

Primary methods:

- `_v2_on_cell_edited`
- `_v2_write_cell`
- `_v2_split_cell_value`
- `_v2_ensure_splits_for_records`
- `_v2_open_current_project_split_parents`
- `_v2_save_contract_name`
- `_v2_save_contract_planned`
- `_v2_save_contract_planned_text`
- `_v2_contract_meta_for_row`
- `_v2_save_contract_amount`
- `_v2_save_contract_split`
- `_v2_save_contract_split_row`
- `_v2_insert_contract_split_row`
- `_v2_save_contract_flags`
- `_v2_row_id_to_record_id`
- `_record_by_id`
- `_mirror_record_to_legacy`
- `_v2_insert_split_child`
- `_v2_delete_split_row`
- `_v2_open_batch_replace`
- `CellEditCommand`

Dependencies:

- `SplitEngine`
- `ContractEngine`
- `CellStateDAO`
- `AdjustmentLogDAO`
- `SplitRowDAO`
- `QUndoStack`
- Legacy dict bridge

Future target:

- `app/controllers/edit_controller.py`
- `app/legacy_adapter.py`

### 9. Summary Views, Imports, AI, And Translation

Primary methods:

- `_build_v2_home_view_bar`
- `_v2_create_summary_filter_button`
- `_v2_toggle_summary_filter`
- `_v2_set_home_view_mode`
- `_v2_summary_record_allowed`
- `_v2_default_summary_projects`
- `_v2_load_summary_project_filter`
- `_v2_save_summary_project_filter`
- `_v2_rebuild_summary_project_menu`
- `_v2_set_all_summary_projects`
- `_v2_toggle_summary_project`
- `_v2_project_filter_key`
- `_v2_filter_cost_summary_rows`
- `_v2_on_toolbar_action`
- `_open_ai_settings`
- `_v2_prepare_ai_analysis`
- `_v2_read_ai_config`
- `_v2_ai_payload_for_record`
- `_v2_ai_cost_code_reference`
- `_v2_ai_project_reference`
- `_v2_start_ai_worker`
- `_v2_on_ai_progress`
- `_v2_on_ai_finished`
- `_v2_on_ai_failed`
- `_v2_show_ai_results`
- `_v2_apply_ai_suggestions`
- `_v2_translate_selected_cells`
- `_v2_import_scope_file`
- `_v2_import_budget_file`
- `_v2_import_external_cost_file`
- `_v2_import_external_cost_feishu`
- `_start_data_source_import`
- `_on_data_source_import_finished`
- `_on_data_source_import_failed`
- `_v2_load_budgets`
- `_v2_load_budgets_uncached`
- `_v2_load_external_costs`
- `_v2_load_external_costs_uncached`
- `_v2_valid_cost_codes`
- `_v2_analysis_overrides`
- `_v2_analysis_overrides_uncached`
- `_v2_save_analysis_override`

Dependencies:

- `AIAnalyzeWorker`
- `TranslationWorker`
- `DataSourceImportWorker`
- `lark_pro.services.ai`
- `lark_pro.services.translate`
- `lark_pro.services.budget_import`
- `lark_pro.services.data_sources`

Future target:

- `app/controllers/analysis_controller.py`
- `app/controllers/import_controller.py`

### 10. Download Workflow And Legacy Table Bridge

Primary methods:

- `select_directory`
- `check_ready`
- `_download_source_records`
- `_v2_download_records_from_grid`
- `build_worker_data`
- `connect_download_worker`
- `prepare_download_ui`
- `start_download_initial`
- `start_download`
- `download_single_record`
- `_v2_download_single_row`
- `_v2_open_row_folder`
- `pause_download`
- `resume_download`
- `cancel_download`
- `confirm_cancel_for_refilter`
- `show_login_warning`
- `on_download_finished`
- `auto_execute_retry`
- `retry_failed_tasks`
- `open_link`
- `open_task_folder`
- `update_row_status`
- `update_row_file_count`
- `update_row_actual_count`
- `update_row_validation`
- `update_row_progress`
- `_update_v2_download_status`
- `_v2_refresh_download_cells`
- `update_global_dash`
- `format_seconds`

Dependencies:

- `DownloadWorker`
- legacy `all_records` / `filtered_records`
- hidden `RecordTableModel`
- `_record_to_legacy_dict`

Future target:

- `app/controllers/download_controller.py`
- `integrations/download/`

## Recommended Extraction Order

1. Move thin worker wrappers that already delegate into `lark_pro`.
2. Extract filter/grid state helpers only after presenter golden tests exist.
3. Extract persistence/local save helpers after DAO/local-save tests exist.
4. Extract download controller only after legacy adapter behavior is covered.
5. Extract Lark/Ramp browser automation last because it needs Playwright/xlwings fixtures.

## Guardrails

- Keep `CostFlow.py -> lark_pro` as the dependency direction during migration.
- Do not let `lark_pro` import `CostFlow.py`.
- Keep `_record_to_legacy_dict` until `DownloadWorker` consumes `Record` directly.
- Keep feature-flag fallback branches until the product decision gate says they are no longer needed.

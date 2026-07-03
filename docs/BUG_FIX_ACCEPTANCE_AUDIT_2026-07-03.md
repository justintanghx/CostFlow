# CostFlow bug-fix acceptance audit (2026-07-03)

Scope: fixes landed through the current `main` branch after commit `63aee75`
and the follow-up 2.1.21/2.1.22 release-prep commits. This audit applies the
mandatory rules in `AGENTS.md` §6.1 and `docs/DEVELOPMENT.md` §9.

Legend:
- **Pass:** user-facing path or equivalent UI entry is covered, and persistence
  or repaint behavior is asserted.
- **Partial:** lower-layer/service behavior is covered, but live UI entry,
  browser automation, real import/export, or manual app validation is still
  needed.
- **Needs follow-up:** a material acceptance layer is missing or unverified.

| Area | User-path expectation | Evidence found | Status | Follow-up |
| --- | --- | --- | --- | --- |
| Contract ledger right-click add/delete detail line | Right-click add/delete on a ledger row changes the selected detail line immediately and never fails silently. | `tests/test_contract_ledger.py` covers line add/delete persistence, `ledger-ct-*` row IDs, and stale-row visible refresh branches; `tests/test_grid_context_menu.py` covers extra QAction handlers ignoring Qt `checked`. | **Partial** | Manually verify in the packaged app with the same right-click menu path; current tests do not execute a real popup menu selection in a running workbench. |
| Split subject parent dialog | Inserted split rows render immediately, start blank/manual, leaf split rows do not open grandchild multi-split, and the dialog shows one parent plus its children. | `docs/DEVELOPMENT.md` §9 matrix points to `test_split_engine.py`, `test_split_cache.py`, `test_split_persist.py`, `test_batch_edit_dialog_pause.py`, and `test_recognition_edit.py`. | **Partial** | Re-open the actual parent-row dialog in app and verify insert/delete/edit repaint and parent row count. Add a direct dialog test if a real popup regression is found. |
| Non-admin source-field lock | Non-admin users cannot edit existing source fields; admin can edit the allowed persisted source fields. | `tests/test_admin_edit.py` and `tests/test_recognition_edit.py` cover flow amount/source-field editability. | **Pass** | Manual spot check one non-admin account before release because this is permission-sensitive. |
| Purple edited-cell state | User-edited project, Cost Code, amount, split amount, ledger and budget cells stay state-colored. | `tests/test_bugfix_batch_0623b.py`, `tests/test_db.py`, and `tests/test_project_budget_workbook.py` cover several user-modified states. | **Partial** | UI visual color should be checked in app for each reported column; tests mainly assert state/model behavior. |
| Attachment display/count and open-link | Speed/Payment Lark show `有/N` when a count is available, `有` when only a link is available, `无` otherwise; Payment rows with URL missing from older imports still open by resolving the source workbook formula text lazily. Ramp remains `有/无`. | `tests/test_source_ingestion.py` now covers legacy `N attachment(s)` normalization, Payment `HYPERLINK(...)` URL extraction, internal-reference backfill into final flow rows, and controller lazy URL recovery; `tests/test_presenter.py` covers flow-view display from cached `N attachment(s)` text; `tests/test_text_utils.py` covers the shared display helper. A real local DB sample with `无 + 1 attachment(s)` now resolves to `有/1`, `有 + 2 attachment(s)` resolves to `有/2`, and Payment request `202606250065` lazily resolves a Lark preview URL from its original source workbook. | **Partial** | Packaged-app visual/right-click validation is still required, but the previous code/test gaps for cached Lark count text and missing Payment URL recovery are closed. |
| Attachment download target count | Duplicate page rescans cannot inflate the target count beyond source-reported attachment count. | Existing download tests cover helper import, download-index recording, grid-record extraction and surfaced failure cause; no focused source-count cap test was found. | **Needs follow-up** | Add an offline download count-policy test for source-reported attachment caps. |
| Contract ledger import column matching | Supplier/project/scope columns import into the correct fields; incomplete source facts do not auto-generate recognized split project/code/amount. | `tests/test_contract_ledger_import.py` covers column detection/vendor fallback; `tests/test_contract_ledger.py` covers import preservation/incomplete behavior. | **Partial** | Validate with the user's real contract ledger import file because the original bug was a column-match false positive. |
| Contract attribution | Subject-view contract attribution requires both Cost Code and payee/vendor, not Cost Code alone. | `tests/test_contract_index.py`, `tests/test_flow_contract_align.py`, and `tests/test_contract_matching.py` cover vendor match and mismatch paths. | **Pass** | Manual spot check one same-code/different-vendor example. |
| Project info add row and display gate | `新增项目` appends editable draft rows; `是否展示` controls only cost-summary visibility. | `tests/test_project_views.py` covers draft row and `show_in_cost_summary`; service output includes ADU exterior/roof fields. | **Partial** | Need click-path validation from the toolbar button in the actual app. |
| Project info Chinese labels and area editability | Chinese mode labels are corrected, old columns hidden, plot area and main 3F editable, ADU exterior/roof included in area totals. | `tests/test_project_views.py` covers values and ADU formulas. | **Partial** | UI header/visibility and editability need app screenshot/manual validation. |
| Status-bar current-display text | `当前展示` appears only in subject and flow views; selection statistics remain elsewhere. | `docs/DEVELOPMENT.md` feature matrix describes behavior, but no focused test was found in this pass. | **Needs follow-up** | Add a focused UI/model test for per-view status-bar visibility or manually validate every listed view before release. |
| Worker Cost Code attribution | Worker rules only fill blank recognized Cost Code and do not overwrite existing recognized codes. | `tests/test_worker_roster.py` and `tests/test_subject_m4.py` cover keeping existing codes and filling blanks. | **Pass** | None beyond normal regression. |
| Indicator 建面/基准 budget rollups | Budget columns aggregate with the same hierarchy口径 as dynamic cost and show L1/L2 values. | `tests/test_indicator_views.py`, `tests/test_view_footer_dedup.py`, and `docs/DEVELOPMENT.md` matrix cover metrics budget hierarchy rollups. | **Partial** | App-level visual validation still needed for the exact screenshots reported by the user. |
| Indicator 合同单方 | One row per project + Cost Code, multiple contracts aggregate, suppliers/scopes join with `/`, multi-code contracts split into rows, first column is sequence, filter is compact triangle. | `tests/test_indicator_views.py` and `tests/test_metrics_widget.py` cover contract-unit aggregation/splitting, current-tab export, and filter button behavior. | **Partial** | UI visual validation needed for the tab label dropdown placement and sequence column. |
| Indicator export current page | Export current visible metrics sub-tab, not the project-info table. | `tests/test_metrics_widget.py::test_export_current_sheet_uses_active_metrics_tab` covers active metrics tab export. | **Pass** | Manual smoke export one Excel file before release. |
| Cloud/newer-data authority | Cloud/newer source wins; local stale manual split changes become conflict drafts/logs instead of silently blocking cloud data. | `tests/test_audit_round2.py`, `tests/test_sync_entity_flow.py`, `tests/test_conflict_inbox.py`, and sync tests cover conflict/adopt paths. | **Partial** | Multi-machine live cloud validation is still required before claiming production-grade sync behavior. |

Immediate acceptance gaps to close before a release claim:

1. Add the missing attachment download count-policy regression test.
2. Perform live packaged-app validation for contract ledger right-click
   add/delete because the original failure was on the user menu path.
3. Add or run focused status-bar visibility validation for views where
   `当前展示` should be hidden.
4. Manually validate real-file contract ledger import and packaged-app
   Speed/Payment attachment display because both bugs came from real source data
   shape.

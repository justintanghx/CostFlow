# Test Coverage Index

This is the architecture-refactor coverage index for the next windows.

| Feature | Must stay covered | Current anchors | Gap |
| --- | --- | --- | --- |
| Project master decoupling | display-number edit does not re-identify or migrate ownership | `test_project_vendor_use_cases.py`, `test_master_number_decoupling.py`, `test_master_editing_in_views.py` | add more UI-entry assertions if controller path changes again |
| Vendor master decoupling | display-number edit stays lightweight, hidden UID immutable | `test_project_vendor_use_cases.py`, `test_master_number_decoupling.py`, `test_master_editing_in_views.py` | blank-row creation path could use one extra focused regression |
| Sync / conflict | conflict inbox, OCC stale-write retirement, status counts | `test_conflict_inbox.py`, `test_sync_engine.py`, `test_occ_multimachine_drill.py`, `test_multimachine_sync_drill.py` | no live cloud run in CI |
| Source import | desktop uploads raw files to `business_api /imports/files`; retired local source sync stays removed | `test_source_ingestion.py`, `test_source_import_buttons.py`, `test_business_api_contracts.py`, `test_invariants.py` | remaining import types still need cloud parser coverage |
| Cost summary | formulas, filters, pending cost, metrics interactions | `test_project_views.py`, `test_project_budgets_wiring.py`, `test_metrics_view.py` | old presenter fallback still under-covered |
| Split cache | user-owned rows never lost | `test_split_cache.py`, `test_split_persist.py`, `test_invariants.py` | more targeted cache invalidation tests are still useful |
| Project budget | workbook import, versioning, summary wiring | `test_project_budget_workbook.py`, `test_project_budgets_wiring.py`, `test_metrics_view.py` | no cloud cutover test yet |
| Contract ledger | import, detail-line behavior, matching, subject-view projection | `test_contract_ledger.py`, `test_contract_matching.py`, `test_subject_view_contract_columns.py` | service seam still thin |
| Off-process cost | synthetic rows and totals | `test_off_process_cost.py`, `test_metrics_view.py` | more export-path assertions would help |
| Readiness report | table classification, orphan detection, artifact generation | `test_cloud_migration_readiness.py` | run against a real migrated user DB before final cloud window |

## Guard tests introduced in this phase

- `tests/test_feature_map_integrity.py`
- `tests/test_architecture_boundaries.py`
- `tests/test_project_vendor_use_cases.py`
- `tests/test_cloud_migration_readiness.py`

# Duplicate Paths

This list is intentionally conservative. The goal in this window is to classify
duplicate paths, not to delete every old path immediately.

| Area | Current paths | User-facing risk | Tests | Action |
| --- | --- | --- | --- | --- |
| Cost summary presenter | `CostSummaryPresenter.build_view` vs `views.presenter._build_cost_summary_view` | Financial totals can drift if both paths evolve separately. | `test_project_views.py`, `test_project_budgets_wiring.py` | `keep_primary` for service path, `legacy_pending_removal` for fallback |
| Supplier analytical view | main grid supplier path vs scoped-workbench uncached supplier path | Same vendor can render with different grouping or stale totals. | `test_vendor_fuzzy_recognition.py`, `test_master_editing_in_views.py` | `keep_primary` main path, `legacy_pending_removal` scoped uncached path |
| Source import | desktop file upload vs retired local source-row sync | Local source writes can hide the true cloud authority boundary. | `test_source_ingestion.py`, `test_source_import_buttons.py`, `test_invariants.py` | `keep_primary` `/imports/files`, `removed` local source sync |
| Split cache ownership | `SplitCacheService` vs inline split persistence branches | Manual split rows are high-risk user data. | `test_split_cache.py`, `test_split_persist.py` | `blocked_do_not_touch` before any removal |
| Cost summary cache | `CacheCoordinator` vs `_v2_cost_summary_cache` | Cached stale totals are one of the visible lag sources. | `test_cache_coordinator.py`, `test_grid_rows_cache.py` | `keep_primary` coordinator, `legacy_pending_removal` legacy tuple cache |
| Local save / restore | explicit restore dialog path vs scattered settings-driven local state | User recovery behavior can diverge between entry paths. | `test_project_restore.py`, `test_project_restore_apply.py` | `blocked_do_not_touch` for further consolidation |
| Flow transaction reads | multiple direct `flow_transactions` reads in controllers and views | Scope mismatches and stale exports become hard to reason about. | `test_project_views.py`, `test_payment_timeline.py`, `test_sync_engine.py` | `keep_primary` declared read-model seams, `legacy_pending_removal` direct SQL reads |

## Removal policy in this phase

- Safe to remove now: only low-risk, test-covered, no-user-entry leftovers.
- Default for finance, sync, source and recognition paths: do not delete yet.
- Every retained legacy path must stay declared either in this document or in
  `feature_map.json`.

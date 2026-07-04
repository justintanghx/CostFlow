# Architecture Refactor Handoff

This handoff is for the windows that come after the architecture-prep window.

## What this window completed

- refreshed the detached worktree to the post-decoupling baseline
- added machine-readable feature map: `docs/architecture/feature_map.json`
- added direct SQL baseline guard: `docs/architecture/direct_sql_allowlist.json`
- added first-batch ports and adapters:
  - `costflow/services/ports.py`
  - `costflow/services/repository_adapters.py`
- added first-batch use cases:
  - `ProjectMasterEditUseCase`
  - `VendorMasterEditUseCase`
  - `SyncStatusUseCase`
  - `ConflictResolutionUseCase`
- routed:
  - project master edit through `ProjectMasterEditUseCase`
  - vendor master edit through `VendorMasterEditUseCase`
  - MainWindow sync counts through `SyncStatusUseCase`
  - conflict inbox overwrite/adopt actions through `ConflictResolutionUseCase`
- added cloud migration readiness diagnostics:
  - `costflow/services/cloud_migration_readiness.py`
  - `scripts/cloud_migration_readiness.py`
- removed the unwired L3 session-cache stub instead of carrying a fake seam
- added first-batch perf/diagnostic naming for:
  - `use_case.*.total`
  - `repository.*.read` / `repository.*.write`
  - `cache.presenter.hit` / `cache.presenter.miss`
  - `cache.invalidate.*`
  - `cache.cost_summary_legacy.hit` / `cache.cost_summary_legacy.miss`
  - `view_build.cost_summary.total`

## Invariants the next windows must not break

- hidden UIDs remain `project_id` / `vendor_id`
- display numbers remain `project_number` / `vendor_number`
- names remain business identity
- translation window must not edit schema, repositories or use-case semantics
- final cloud window must start from the readiness report, not from blind table copying

## What still remains intentionally legacy

- many direct SQL reads still exist in `analysis.py`, `grid_controller.py`,
  `main_window.py`, `persistence.py`
- `services/master_data_edit.py` still exists as a compatibility seam while the
  controller migration settles
- cost summary still has a legacy presenter fallback path
- source sync still retains batch fallback compatibility next to row-delta staging

## If a later window opens in an older or detached worktree

Before doing anything else:

1. run `git status --short --branch`
2. run `git log -1 --oneline --decorate HEAD`
3. compare with local `main`
4. if clean and behind `main`, refresh to the latest local main first

Do not continue coding on a stale detached baseline.

## Recommended next-window order

1. translation / i18n completion
2. final full-cloud implementation based on readiness diagnostics

## Final-cloud starting point

Use the newest readiness report under `data/diagnostics/` and reconcile:

- all `critical` blocker tables
- any non-zero orphan counts
- any pending/dead `sync_queue` rows
- any unresolved `conflict_log` rows

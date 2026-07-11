# CostFlow Feature Map

This document is the human-readable companion to
[`docs/architecture/feature_map.json`](architecture/feature_map.json) and the
code-level anchor registry in `costflow/feature_map.py`.

The point of the map is not to prove the architecture is already clean. The
point is to give each major feature one declared primary controller, one
primary write seam, one primary read-model seam, and an explicit list of legacy
paths that still exist.

## Current invariants

- `project_id` / `vendor_id` are hidden technical UIDs.
- `project_number` / `vendor_number` are editable display fields.
- Project and vendor business identity follows names, not numbers.
- Editing display numbers must not re-recognize, re-key ownership, rebuild
  split structure, or migrate history.

## Feature Coverage

The machine-readable source of truth is
[`docs/architecture/feature_map.json`](architecture/feature_map.json). It
currently covers:

- project master
- vendor master
- recognition
- source import
- split cache
- cost summary
- project info
- subject / cost-code view
- supplier view
- payment view
- metrics view
- project budget
- contract ledger
- off-process cost
- reports / snapshots
- permissions / accounts
- sync / conflict / audit
- download / export
- AI / document intelligence
- translation / i18n

## Primary Seams

| Feature | Primary controller | Primary write/use-case seam | Primary read-model seam | Status |
| --- | --- | --- | --- | --- |
| Project master | `EditingMixin._v2_save_project_master_field` | `ProjectMasterEditUseCase` | `build_project_info_rows` | First-batch use-case landed |
| Vendor master | `EditingMixin._v2_save_vendor_master_field` | `VendorMasterEditUseCase` | `build_rows` | First-batch use-case landed |
| Sync status | `MainWindow._v2_sync_status_snapshot` | `SyncStatusUseCase` | `SyncStatusUseCase` | MainWindow count path moved |
| Conflict resolution | `ConflictInboxDialog._on_force_local` | `ConflictResolutionUseCase` | `SyncStatusUseCase` | Dialog action path moved |
| Source import | `RefreshMixin._import_source_artifact_manual` | `BusinessApiFlowSourceImportAdapter` | `business_api /imports/files` | Desktop uploads files; cloud source write paths are authoritative |
| Cost summary | `MainWindow._v2_open_cost_summary_project` | `CostSummaryPresenter.build_view` | `build_cost_summary_rows` | Read seam declared; legacy fallback remains |
| Project info | `EditingMixin._v2_save_project_info_field` | `ProjectProfileService.save_profile` | `ProjectInfoPresenter.build_view` | Existing service seam retained |

## Duplicate Path Policy

Declared duplicate-path statuses in the JSON map are restricted to:

- `keep_primary`
- `compat_fallback`
- `legacy_pending_removal`
- `test_only`
- `blocked_do_not_touch`

Anything else is intentionally rejected by `tests/test_feature_map_integrity.py`.

## Hotspots

These files still carry the most architecture debt and are the first targets
for controller thinning:

| File | Why it remains hot |
| --- | --- |
| `costflow/app/controllers/analysis.py` | Too many responsibilities: custom columns, imports, reports, AI, settings, restore paths. |
| `costflow/app/controllers/editing.py` | Still mixes split edits, master edits, contract edits, overrides, audit and sync side effects. |
| `costflow/app/controllers/grid_controller.py` | Still mixes view routing, read-model assembly, cache handling and scoped helpers. |
| `costflow/app/main_window.py` | Runtime shell still owns shared orchestration and legacy DB reach-through. |
| `costflow/app/controllers/persistence.py` | Audit, sync and mutation bookkeeping still converge here. |

## How to use this map

1. Start from `docs/architecture/feature_map.json` when choosing where a
   change belongs.
2. If a feature already has a primary write seam, route new business logic
   through that seam instead of adding another inline controller branch.
3. If a legacy path is still needed, keep it listed in JSON and document why in
   [`docs/architecture/duplicate_paths.md`](architecture/duplicate_paths.md).
4. If a new controller or read-model seam is introduced, update the JSON, this
   document, tests and handoff docs in the same change.

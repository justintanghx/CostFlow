# Call Graph Index

`CodeGraph` was not required for this worktree handoff. This index is built
from the feature map, `docs/SYMBOLS.md`, and direct source inspection.

## First-batch traced features

| Feature | User entry | Controller | Use-case / service | Repository / DAO | Cache / refresh edge |
| --- | --- | --- | --- | --- | --- |
| Project master | Project Info grid edit | `EditingMixin._v2_save_project_master_field` | `ProjectMasterEditUseCase` | `SQLiteProjectRepositoryAdapter`, `SQLiteBusinessMutationAdapter`, `SQLitePermissionReadAdapter` | `master.display_number`, `master.business_name`, `master.relationship` |
| Vendor master | Supplier grid edit | `EditingMixin._v2_save_vendor_master_field` | `VendorMasterEditUseCase` | `SQLiteVendorRepositoryAdapter`, `SQLiteBusinessMutationAdapter`, `SQLitePermissionReadAdapter` | `master.display_number`, `master.business_name`, `master.scope` |
| Sync status | window badge / close guard | `MainWindow._v2_sync_status_snapshot` | `SyncStatusUseCase` | `SQLiteSyncStatusAdapter` | status-only refresh |
| Conflict resolution | conflict inbox buttons | `ConflictInboxDialog._on_adopt_cloud`, `_on_force_local` | `ConflictResolutionUseCase` | `SQLiteConflictMutationAdapter` | status-only refresh |
| Source import | manual import / refresh | `RefreshMixin._import_source_artifact_manual` | `BusinessApiFlowSourceImportAdapter` | `business_api /imports/files`, `source_transactions` | cloud import result invalidates desktop read-model cache |
| Cost summary | summary drill / refresh | `MainWindow._v2_open_cost_summary_project` | `CostSummaryPresenter.build_view` | project/profile and custom-column DAOs | `cost_summary`, `presenter_cache` |

## Known gaps

- `analysis.py`, `grid_controller.py` and `main_window.py` still fan out into
  too many DB-backed helper branches.
- Subject/cost-code and supplier view still rely on shared presenter plumbing
  rather than fully separated read-model adapters.
- Report generation is still controller-heavy and should gain a dedicated
  service seam before the final cloud window.

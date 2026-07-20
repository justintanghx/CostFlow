# CostFlow business API phase 2

> **SUPERSEDED DESIGN SLICE — DO NOT EXECUTE FOR COSTFLOW 2.2.2**
>
> This document records an intermediate API cutover in which local SQLite
> caches and fallback still existed. Those boundaries are not valid for the
> 2.2.2 shipping runtime. The current contract is PostgreSQL-only shared
> business authority, zero local shared-business fallback/sync, and
> revision/hash-verified snapshots. Follow
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md);
> do not use the staged flags, bootstrap database or follow-up list below as
> current execution instructions.

This phase turns the API from a write-only contract skeleton into a usable
read path for the desktop client.

## Scope

- versioned `read-model` envelopes for project master, vendor master,
  permissions, project info and cost summary
- `BUSINESS_READ_DB_PATH` bootstrap provider for local verification and
  migration-time replay
- desktop `BusinessApiClient` with token injection, client-version header and
  typed error handling
- desktop `business_api_read_models` helpers that cache API envelopes locally
  and switch master-data indexes (`projects` / `vendors`) behind a feature flag

## Boundary

The desktop client now has a staged read-path cutover. When the
`cloud.business_api_read_models` feature flag (or the
`COSTFLOW_BUSINESS_API_READ_MODELS=1` environment override) is enabled:

- main-window and reload-time master-data indexes (`projects` / `vendors`)
  prefer API envelopes, cache them in local SQLite settings, and fall back to
  cached envelopes or direct SQLite reads
- main-window `project-info` / `cost-summary` rows and scoped workbench
  `project-info` / `cost-summary` rows prefer API read-model envelopes and fall
  back to the local presenters when the API is unavailable
- budget workbook summary rows, the main-window "current display" cost totals,
  and the asynchronous cost-summary warm path now reuse the same desktop
  `business_api_read_models` adapter instead of calling the local presenters
  directly
- scoped workbench metrics rows can now be derived from the scoped
  `cost_summary` API read model before falling back to the legacy local
  analysis presenter
- local master-data edits, workbook reload/import completion, and presenter
  cache invalidation now also clear the matching desktop read-model envelopes,
  so an unavailable API cannot keep serving stale cached snapshots after local
  SQLite business data changes

Still on the legacy local-presenter path:

- export/report paths that do not currently hold a live cloud session token
- permission-aware edit gating beyond the existing local DB checks

The first staged desktop write cut now sits on top of that read path:

- `project master` edits in `EditingMixin` can now use a live `business_api`
  mutation instead of writing local SQLite directly when the staged business
  API feature flag is enabled
- `vendor master` edits in the supplier view now use the same staged
  `business_api` mutation path, including inline blank-row supplier creation
  with a client-assigned stable `vendor_uid`
- the desktop project-mutation adapter reads the current project row revision
  from the API envelope, commits the write through `POST /mutations`, and then
  invalidates the affected read-model caches so the next grid refresh comes
  back through API authority instead of stale local cache
- the desktop vendor-mutation adapter reads the current vendor row revision
  from the vendor envelope, commits rename/number/scope edits through
  `POST /mutations`, and creates new supplier rows by assigning the UID on the
  client before the API write so revision tracking stays entity-scoped instead
  of falling back to a global placeholder key
- non-custom `project-info` profile edits now use the same staged
  `business_api` mutation path: the desktop reads the current
  `project_profile` revision from the `project_info` envelope's
  `entity_revisions` map, commits the field edit through `POST /mutations`,
  and invalidates cached read-model envelopes so the next refresh comes back
  through API authority
- `project-info` custom-cell edits now also use staged `custom_cell_value`
  mutations: the desktop reads the current per-cell revision from the
  `project_info` envelope's `entity_revisions` map, commits the custom value
  through `POST /mutations`, and invalidates cached read-model envelopes so
  the next refresh comes back through API authority
- non-custom `cost-summary` profile edits now use the same staged
  `business_api` mutation path instead of writing local
  `ProjectProfileService.update_field(...)`
- pending-cost and pending-cost-note edits in cost summary now use staged
  `project_cost_override` mutations: the desktop reads the current override
  revision from `cost_summary.payload.entity_revisions`, commits the override
  through `POST /mutations`, and invalidates cached read-model envelopes so
  the next refresh comes back through API authority
- `cost-summary` custom-cell edits now also use staged `custom_cell_value`
  mutations: the desktop reads the current per-cell revision from
  `cost_summary.payload.entity_revisions`, commits the custom value through
  `POST /mutations`, and invalidates cached read-model envelopes so the next
  refresh comes back through API authority
- flow-row `attributed_contract` edits now also use staged
  `contract_row_override` mutations: the desktop maps the selected contract
  label back to contract IDs, commits the row override through `POST /mutations`,
  and preserves the existing "clear means forced empty override []" semantics
  instead of reverting to auto-recognition
- `project-info` custom-column add / soft-delete / restore now also use staged
  `custom_column` mutations: the desktop reads the current column revision and
  restore metadata from the `project_info` envelope's `custom_columns` /
  `all_custom_columns` payload, commits the structural change through
  `POST /mutations`, and invalidates cached read-model envelopes so the next
  refresh comes back through API authority
- `cost-summary` custom-column add / soft-delete / restore now also use staged
  `custom_column` mutations: the desktop reads the current column revision and
  restore metadata from the `cost_summary` envelope's `custom_columns` /
  `all_custom_columns` payload, commits the structural change through
  `POST /mutations`, and invalidates cached read-model envelopes so the next
  refresh comes back through API authority
- if the business API is unavailable in that mode, the project-master edit is
  blocked as read-only instead of silently falling back to a local write
- the same read-only block now applies to supplier master edits and blank-row
  supplier creation when the staged business API is unavailable
- the same read-only block now also applies to non-custom project-profile
  edits in the `project-info` view when the staged business API is unavailable
- the same read-only block now also applies to `project-info` custom-cell
  edits when the staged business API is unavailable
- the same read-only block now also applies to non-custom cost-summary
  profile edits and pending-cost override edits when the staged business API
  is unavailable
- the same read-only block now also applies to `cost-summary` custom-cell
  edits when the staged business API is unavailable
- the same read-only block now also applies to flow-row attributed-contract
  edits when the staged business API is unavailable
- the same read-only block now also applies to `project-info` /
  `cost-summary` custom-column add/delete/restore operations when the staged
  business API is unavailable
- staged runtime custom-column rendering in the main grid now prefers the
  read-model payload's `custom_columns` list; direct local
  `cloud_custom_columns` SQL is only the final fallback when no staged view
  payload is available
- persisted `business_compute_jobs` rows now carry `project_ids`, so
  project-scoped API callers can safely list/read project-bound `/jobs` rows
  while global/unscoped jobs remain admin-only
- persisted source-import jobs now also carry `source_key` plus a stable
  `source_batch_id`, and staged `GET /jobs` accepts those filters so admins can
  inspect one import batch or one source scope directly
- persisted source-import jobs now also keep `source_detail`, `rows_imported`,
  and `rows_skipped`, so `/jobs` detail and the admin cloud-jobs dialog can
  review exactly which staged import batch ran and how many rows were accepted
- the desktop account menu now exposes an admin-only `CloudJobsDialog` for
  staged `GET /jobs` / `GET /jobs/{id}` visibility, with auto-refreshing list
  rows and per-job detail payload inspection
- the staged source-import bridge now accepts `source_kind="source_rows"` for
  Speed Lark / Payment Lark / Ramp flow-row imports, so file/download parsing
  can move toward `/imports/files` while authoritative source-row writes and
  queued-job lineage stay behind the business API
- the earlier staged `external_costs` / `scope.dynamic_cost` bridge has been
  retired; the API no longer exposes `GET /read-models/external-costs`, and
  production imports must not write `external_cost_snapshots`
- the staged read bridge now also adds `GET /read-models/off-process-costs`
  plus a desktop `load_off_process_costs_for_desktop(...)` helper, so the
  off-process table view, payment timeline supplement, and dynamic synthetic
  injection can all share one API-live/cache/fail-closed read path
- the same staged flag now routes single-row off-process table saves,
  selected-row soft deletes, and the existing Excel-driven off-process import
  entry path through `POST /mutations`; the desktop keeps the current local
  parse / project-resolve / vendor-resolve UX, but in API-authoritative mode it
  skips the legacy full-table mirror push and stays read-only/no-local-fallback
  when the business API cannot be prepared
- the staged write bridge now also routes the live project-budget workbook
  import entry path through `POST /mutations` as `project_budget_version`
  writes; the desktop still does workbook scan / match confirmation /
  `build_version_payload(...)` locally, but in API-authoritative mode it no
  longer writes `cloud_project_budget_versions` / `cloud_project_budget_tabs`
  directly and stays no-local-fallback when the business API cannot be prepared
- the same staged `project_budget_version` mutation family now also routes the
  version-history "set current execution version" action through
  `POST /mutations`; the desktop keeps the existing local history dialog,
  workbook reload, and recalc flow, but in API-authoritative mode it no longer
  flips `is_current` through `ProjectBudgetVersionDAO.set_current(...)` and
  stays no-local-fallback when the business API is unavailable
- the same staged `project_budget_version` mutation family now also routes the
  workbook tab soft-delete and restore entry paths through `POST /mutations`;
  the desktop keeps the existing local confirm/picker UX, workbook reload, and
  tab reselect flow, but in API-authoritative mode it no longer flips the tab
  deleted state through `ProjectBudgetVersionDAO.soft_delete_tab(...)` /
  `restore_tab(...)` and stays no-local-fallback when the business API is
  unavailable
- the same staged `project_budget_version` mutation family now also routes the
  workbook tab hard-delete entry path through `POST /mutations`; the desktop
  keeps the existing local confirm/reload/recalc UX, but in API-authoritative
  mode it no longer runs `ProjectBudgetVersionDAO.hard_delete_tab(...)`
  locally and instead mirrors the DAO's delete+tombstone semantics through the
  business API
- the same staged `project_budget_version` mutation family now also routes the
  live budget-sheet in-place persist path through `POST /mutations`; the
  desktop keeps the existing local cell-edit / recognition / label-strip /
  summary-row UX, but in API-authoritative mode it no longer calls
  `ProjectBudgetVersionDAO.update_current(...)` directly and instead warns plus
  restores the persisted current version when the authoritative save fails
- the same staged `project_budget_version` mutation family now also routes the
  workbook tab rename entry path through `POST /mutations`; the desktop keeps
  the existing target-project picker / reload / tab-reselect UX, but in
  API-authoritative mode it no longer runs `ProjectBudgetVersionDAO.rename_tab(...)`
  locally and instead commits one guarded-revision mutation that protects both
  the old and new project budget authority keys while mirroring the DAO's
  move+tombstone semantics through the business API
- dynamic external-cost import has been removed from the cloud cutover surface;
  source uploads should use the `/imports/files` family and dispatch by
  `import_type` to the relevant parser
- each successful staged `POST /imports/files` source upload returns a stable
  `source_batch_id`, and the queued-job payload echoes that source/batch scope
  so cutover review can trace a single import operation across `/jobs`
- the same no-local-fallback rule now also applies to staged Speed Lark /
  Payment Lark / Ramp flow-source imports and refresh ingestion, so a cloud
  setup failure cannot silently fall back to local `flow_transactions`
  authority

Phase 2.5 now adds the first report-snapshot bridge for those legacy report
paths:

- `POST /reports/generate-snapshot`, `GET /reports`, and `GET /reports/{id}`
  persist, list, and read immutable report payload snapshots in `business_api`
- the desktop client can now push generated dynamic/post-eval report payloads to
  the business API when the staged full-cloud feature flag is enabled and a live
  cloud session token exists
- the report-history dialog now prefers the cloud snapshot list and falls back
  to the local `ReportVersionDAO` cache only when the API list is unavailable or
  empty
- when the staged cloud feature flag is on, local report-version cache rows are
  only kept for reports that actually obtained a business snapshot ID; local
  preview-only reports are no longer treated as formal history entries
- generated local report history rows now keep the returned business snapshot
  metadata (`report_id`, `snapshot_version`, `project_ids`,
  `source_snapshot_versions`), and rendered report HTML now embeds the snapshot
  version / report ID line so exported files remain traceable to the formal
  cloud snapshot
- formal report export now checks the current report tab for a cloud snapshot ID
  and snapshot version before allowing PDF/Word output, so staged full-cloud
  mode can no longer export a report that exists only as local HTML
- current report math is still produced by the existing desktop report builder;
  server-side authoritative report recomputation is the next slice, not part of
  this bootstrap step

## Next implementation slices

1. After landing staged `rename_tab(...)` with guarded old/new project
   revisions, decide which remaining source/import/job-orchestration seam is
   still required for the first cloud release instead of follow-up work.
2. Replace `BUSINESS_READ_DB_PATH` bootstrap reads with cloud-authoritative
   Postgres read tables and snapshots.
3. Move report snapshot generation itself from the desktop bootstrap builder to
   server-side authoritative recomputation from cloud read tables / source
   inputs.

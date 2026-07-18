# CostFlow — Development Document
> The single source of truth for how CostFlow is built. Any AI or developer that
> changes the code MUST keep this document in sync (see
> [Maintenance contract](#11-maintenance-contract-read-this-first) and
> [`AGENTS.md`](../AGENTS.md)).
## 0. Document metadata
| Item | Value |
| --- | --- |
| **Audience** | Contributors, reviewers, AI agents and automated tools |
| **Language** | English primary; bilingual UI terms in [§10.5 Glossary](#105-glossary) |
| **Companion docs** | [`AGENTS.md`](../AGENTS.md), [`docs/SYMBOLS.md`](SYMBOLS.md), [`docs/ui_redesign/README.md`](ui_redesign/README.md) |
| **Regeneration** | `python scripts/gen_docs.py` updates §8 and [`SYMBOLS.md`](SYMBOLS.md) |
| **Verification** | `python scripts/gen_docs.py --check` (also in `check.ps1`, pre-commit, CI) |
| **Verified against** | `SCHEMA_VERSION=34` in `costflow/db.py`; module counts from §8 autogen block |
Table of contents
0. [Document metadata](#0-document-metadata)
0.5. [AI and contributor onboarding](#05-ai-and-contributor-onboarding)
1. [What CostFlow is](#1-what-costflow-is)
2. [Feature catalogue and feature logic](#2-feature-catalogue-and-feature-logic)
3. [High-level architecture](#3-high-level-architecture)
4. [Data analysis logic](#4-data-analysis-logic)
5. [User-interface display logic](#5-user-interface-display-logic)
6. [Folder & file layout](#6-folder--file-layout)
7. [Path resolution rules](#7-path-resolution-rules)
7.5. [Domain model reference](#75-domain-model-reference)
7.6. [Redesign phase map](#76-redesign-phase-map)
8. [Project structure (auto-generated)](#8-project-structure-auto-generated)
8.5. [Symbol index (auto-generated)](#85-symbol-index-auto-generated)
8.6. [Curated public entry points](#86-curated-public-entry-points)
9. [Testing logic](#9-testing-logic)
10. [Build, run & quality gate](#10-build-run--quality-gate)
10.5. [Glossary](#105-glossary)
11. [Maintenance contract (read this first)](#11-maintenance-contract-read-this-first)
---
## 0.5 AI and contributor onboarding
**Recommended read order**
1. [`AGENTS.md`](../AGENTS.md) — placement rules, quality gate, frozen files
2. This document §0.5, §3, §7.5 — architecture and domain model
3. §2 feature row for the area you are changing
4. [`docs/SYMBOLS.md`](SYMBOLS.md) — locate classes and functions by name
5. Matching `docs/ui_redesign/*.md` before changing fields, formulas or roles
**Where to put new code** (from [`AGENTS.md`](../AGENTS.md) §1):
```mermaid
flowchart TD
  start["New code / change"] --> q1{"Only about launching / installing deps?"}
  q1 -- yes --> launcher["CostFlow.py or costflow/app/bootstrap.py"]
  q1 -- no --> q2{"Pure logic, no Qt, no I/O side effects?"}
  q2 -- yes --> helpers["costflow/*.py domain modules or costflow/services/"]
  q2 -- no --> q3{"Long-running / browser / network / Excel work?"}
  q3 -- yes --> workers["costflow/workers/ or costflow/integrations/"]
  q3 -- no --> q4{"Reusable widget or dialog?"}
  q4 -- yes --> views["costflow/views/"]
  q4 -- no --> q5{"A MainWindow feature / orchestration?"}
  q5 -- yes --> controllers["costflow/app/controllers/ mixin"]
  q5 -- no --> mw["costflow/app/main_window.py widget wiring ONLY"]
```
**CodeGraph** (optional, see [`AGENTS.md`](../AGENTS.md) §7): prefer MCP tools
(`codegraph_context`, `codegraph_search`, `codegraph_trace`, `codegraph_impact`)
for call-chain and impact questions before broad file scans. Run `codegraph sync`
after structural refactors. The `.codegraph/` directory may exist only on local
machines.
**Detached worktree handoff rule:** if a handoff window opens in a detached
worktree, check `git status --short --branch`, `git log -1 --oneline --decorate
HEAD`, and `git rev-list --left-right --count HEAD...main` before doing any
analysis. When the worktree is clean and simply behind local `main`, refresh
with `git checkout --detach main` first. If it is dirty, ahead, or diverged,
stop and report the blocker instead of guessing.
**Key entry points**
| Task | Start file | Key symbols |
| --- | --- | --- |
| App boot | `CostFlow.py` → `costflow/app/bootstrap.py` → `main_window.py` | `main()`, `_run_startup_login_gate()`, `MainWindow` |
| Load data | `app/controllers/workbook.py` -> `services/business_api_read_models.py` / `loader.py` | `_v2_load_workbook`, `_on_v2_loaded`, API read-model cache hydration |
| Show grid | `app/controllers/grid_controller.py` → `views/presenter.py` → `views/grid.py` | `_v2_refresh_grid`, `build_rows`, `Grid.apply_state` |
| Edit cell | `app/controllers/editing.py` | `CellEditCommand`, split/contract edit handlers |
| Filter / search | `app/controllers/filtering.py` | `_v2_apply_filters` (200 ms debounce), `_v2_apply_filters_impl` |
| Online refresh | `app/controllers/refresh.py` -> `integrations/*` -> `business_api /imports/files` | `RefreshMixin`, `ingest_source_artifact`, `BusinessApiFlowSourceImportAdapter.import_file` |
| Redesign writes | `services/project_views.py` | `CostSummaryPresenter`, `ProjectProfileService`, `ProjectMappingService` |
| Permissions | `services/permissions.py` | `PermissionService.check_action` |
| Scoped windows | `views/scoped_workbench_dialog.py` | `ScopedWorkbenchDialog`, `ScopedViewService` |
| Feature map / refactor anchor | `costflow/feature_map.py` | `FEATURE_ROUTES`, `feature_route_by_id` |
**Shared runtime state** (on `MainWindow`)
| Attribute | Role | Set by | Invalidated by |
| --- | --- | --- | --- |
| `_costflow_records` | v2 `List[Record]` | `_on_v2_loaded` | reload, ingest |
| `all_records` | legacy `List[dict]` mirror | `_on_v2_loaded` via `legacy_adapter` | same |
| `_costflow_split_engine` | `SplitEngine` instance | load worker / hydrate | reload, split precompute |
| `_v2_db_generation` | stamp for memoized DB reads | `PersistenceMixin` | edits, ingest |
| `_v2_cost_summary_cache` | ad-hoc tuple cache for legacy fallback path; emits `cache.cost_summary_legacy.hit/miss` | `GridMixin` | view/filter change |
---
## 1. What CostFlow is
CostFlow is a Windows desktop application (PyQt6) for construction cost / payment
analysis. It refreshes online Speed Lark, Payment Lark and Ramp exports into
SQLite through the legacy Lark/Ramp transformer, loads every row into a typed
`Record`, resolves each row to a project and vendor, splits and classifies
amounts, and presents the result through several interactive analytical views.
If online download fails, users can manually import the original source files
instead of using `Lark&Ramp.xlsm`.
- Language/runtime: Python 3.13+, PyQt6 GUI.
- External engines: `openpyxl`/`pandas` for tabular files, `playwright` for
  browser automation, `keyring` for secrets, SQLite for the local cache and
  canonical online transaction store.
- Entry point: `python CostFlow.py` (thin launcher) or `python -m costflow`.
The planned UI/data redesign is specified under `docs/ui_redesign/`. Those
documents freeze the shared field dictionary, Supabase schema, formulas,
permissions, report model, source-version strategy and implementation phases
that future code changes must follow.
**Design contract index** (do not change code without updating the matching doc):
| Document | Governs |
| --- | --- |
| [`DATA_DICTIONARY.md`](ui_redesign/DATA_DICTIONARY.md) | Field keys, prefixes, terminology, source columns |
| [`SUPABASE_SCHEMA.md`](ui_redesign/SUPABASE_SCHEMA.md) | Cloud schema, local `cloud_*` mirrors, sync/audit keys |
| [`UI_ARCHITECTURE.md`](ui_redesign/UI_ARCHITECTURE.md) | Screens, menus, toolbars, scoped windows, right-click actions |
| [`FORMULAS_AND_LINEAGE.md`](ui_redesign/FORMULAS_AND_LINEAGE.md) | Cost formulas, split rollups, formula lineage |
| [`REPORTS.md`](ui_redesign/REPORTS.md) | Weekly/monthly reports, snapshots, revisions |
| [`PERMISSIONS.md`](ui_redesign/PERMISSIONS.md) | Roles, approval, project permissions, conflicts |
| [`SPECIAL_MODULES.md`](ui_redesign/SPECIAL_MODULES.md) | Labor, contract ledger, worker/supplier maintenance |
| [`SOURCE_VERSIONING.md`](ui_redesign/SOURCE_VERSIONING.md) | Source versions, fingerprints, incremental import |
| [`HEADLESS_BROWSER_REFRESH.md`](ui_redesign/HEADLESS_BROWSER_REFRESH.md) | Login vs headless refresh, session fallback |
| [`IMPLEMENTATION_PHASES.md`](ui_redesign/IMPLEMENTATION_PHASES.md) | Phases 0–15 deliverables and acceptance criteria |
| [`FEATURE_MAP.md`](FEATURE_MAP.md) | Primary feature entry points, use-case service ownership and sync rules |
See [§7.6](#76-redesign-phase-map) for the code/test mapping per phase.
## 2. Feature catalogue and feature logic
| Feature | Where it lives | Logic summary |
| --- | --- | --- |
| Data load | `costflow/app/controllers/cloud_authority.py`, `costflow/app/controllers/workbook.py`, `costflow/services/cloud_view_authority.py`, `costflow/services/business_api_read_models.py` | The 2.2.2 client publishes all 14 business views only from an active-session cloud snapshot whose account/org/project/view scope, revision and content hash validate. Source transactions use revision-bound cursor pagination and publish only after every page shares the same projection revision and aggregate hash; the default 500-row page therefore continues until the complete revision is present. While a replacement revision loads, the last complete verified publication remains visible with a loading status; the replacement is published atomically only after validation, preventing a first-empty/second-present race. A structurally flat confirmed revision with the same schema and row count replaces model data in place, remaps the current row by identity and repaints only the visible viewport, avoiding a full Qt model reset while preserving the user's focus and scroll position even when row order changes. Invalid, incomplete or unavailable snapshots clear the business UI only when no prior verified publication exists, and never consult local business tables. Legacy loaders remain migration/test-only. |
| Read-only source inspection | `business_api/source_data_read.py`, `costflow/services/source_data_read.py`, `costflow/app/controllers/source_data.py`, `costflow/views/source_data_dialog.py` | A source-row action reads the authoritative raw headers/values, canonical fields, provenance, link, recognition result, revision and content hash from PostgreSQL. A project action uses exact `recognized_project_id`, authenticated project scope and revision-bound keyset pages with explicit Speed Lark/Payment Lark/Ramp filters. Both paths run through cancellable workers, never read or write a local business table, and fail visibly when authority or permission is unavailable. |
| Cloud desktop authority lifecycle | `costflow/app/controllers/cloud_authority.py`, `costflow/app/main_window.py`, `costflow/app/controllers/workbook.py`, `costflow/db.py` | `CloudAuthorityMixin` owns startup admission, presence/session-loss handling and cloud-runtime generations; `main_window.py` only wires the queued Qt signal and delegates startup. The hidden startup path opens SQLite for local-private state, admits only an active heartbeat-confirmed login that attaches `CloudRuntime`, permanently enables the shared-business SQLite write guard, and starts the first authoritative snapshot before `main()` may show the window. Cloud-mode `ensure_costflow()` never starts legacy business caches or `SyncEngine`. Session loss and window close cancel snapshot, mutation, job and SSE generations, clear all published business UI, and keep local business fallback disabled. |
| Project / vendor resolution | `costflow/project_map.py`, `costflow/app/controllers/project_resolution.py` | Match each record's project/vendor text to a known master row by business name, alias and fuzzy rules; expose a project filter. Project/vendor numbers are display fields, while hidden `project_id` / `vendor_id` values are technical keys. |
| Amount split & classification | `costflow/split_engine.py`, `costflow/amount_classifier.py`, `costflow/workers/split_worker.py` | Decompose each amount into typed components (hard/soft cost, fees) and precompute split rows in the background. |
| Cost rollups & summaries | `business_api/project_rollup_jobs.py`, `business_api/postgres_read_models.py`, `costflow/services/cloud_financial_display.py`, `costflow/app/controllers/cloud_authority.py`, `costflow/views/grid_columns.py` | PostgreSQL jobs persist complete immutable project-rollup revisions with a canonical hash. Scoped source/project/split/cost changes recompute only affected projects and copy unchanged projects forward; opening, filtering or sorting a view never triggers a rebuild. Contract-rollup jobs reuse the shared pure contract matcher and persist its leaf attribution projection; explicit row overrides remain the higher-priority input. Cost-code dictionary scans exclude any record containing a manual leaf, while flow projection overlays leaf-only manual rows onto the automatic tree so unmodified siblings remain authoritative. Exact project-master fallback applies only to a single-leaf source row, and calculated splits retain the mature 2.1.27 per-leaf amount and rounding semantics. The semantic-parity baseline rebuilds project resolution, leaf rows, vendor resolution, supplier/contract/project rollups and cost-report snapshots in dependency order before readback, preventing stale projections from omitting manual leaves or their automatic siblings. After session readiness, the desktop loads the complete revision asynchronously and atomically publishes the same verified rows to the grid, footer, current-display summary, metric cards and export. Missing or inconsistent projection evidence clears the view and never invokes the legacy local presenter. Subject/cost-code and other detail projections retain their existing financial definitions while the shared `financial_contract.v1` supplies same-name project metrics at one revision across views; the desktop validates the contract's USD currency as part of the same immutable identity and hash. |
| Interactive grid | `costflow/views/grid.py`, `costflow/views/grid_columns.py`, `costflow/services/grid_clipboard.py`, `costflow/app/controllers/grid_controller.py`, `costflow/app/controllers/navigation.py` | Render rows/matrices, grouped headers, column visibility, copy/paste, sorting. Copying a visually merged selection emits matching HTML and plain-text clipboard tables in which each shared value appears only at its merge origin and continuation rows remain blank. Scoped master views such as contract ledger force a grid refresh when the scope changes but the view mode is already active, and contract-ledger async results carry a scope signature so stale rows are discarded instead of repainting the wrong project. |
| Cell editing + undo | `costflow/app/controllers/cloud_authority.py`, `costflow/app/controllers/editing.py`, `costflow/workers/cloud_runtime_worker.py` | In the 2.2.2 cloud runtime, an edit immediately shows pending state, then enqueues an idempotent typed mutation off the UI thread with the verified field/row revision. Accepted mutations run serially and are never cancelled by a later edit; failures remain visible and authority reloads after the queue drains. Conflicts require an explicit adopt-cloud or retry-from-current-revision choice. No normal cloud edit writes `cell_state`, a sync queue or another shared-business SQLite table. Legacy undo/local persistence remains outside the configured cloud runtime. |
| Filtering & search | `costflow/app/controllers/filtering.py`, `costflow/filter_terms.py`, `costflow/views/combo_filter.py`, `costflow/views/excel_header_menu.py`, `costflow/services/grid_filter_sort.py` | Multi-term project/source/header filters persisted per OS user in `user_prefs` (including `HeaderFilterSpec` round-trip); shared header sort/filter helpers power the main grid, scoped workbench and pop-out grid.
| Lark / Ramp data refresh | `costflow/app/controllers/refresh.py`, `costflow/integrations/lark_refresh.py`, `costflow/integrations/ramp_refresh.py`, `costflow/integrations/ramp_canonical.py`, `costflow/integrations/legacy_lark_ramp_transformer.py`, `business_api/file_imports.py` | Local browser automation may acquire/download Speed Lark, Payment Lark and Ramp source files when it depends on the user machine session. The authoritative import boundary is `POST /imports/files`: the desktop uploads the file, and `business_api` parses, validates, audits, writes cloud `source_transactions`, and queues compute work. Ramp tables are independently mapped by exact header aliases before canonical rows are combined; multiset occurrence identities preserve every logical expense row. No production import path may fall back to local `flow_transactions` writes. |
| Attachment download | 	est_text_utils.py, 	est_download_index_record.py, 	est_download_records_dict_eq.py, 	est_refresh_download_surface.py, 	est_source_ingestion.py | **Partial** - offline tests cover text helpers, download-index recording, grid-record extraction, surfaced failure cause, and batch task construction that lazily resolves missing Speed/Payment links before skipping rows; source attachment-count caps still need a focused regression test and no Playwright controller tests run in CI |
| Authoritative row and contract links | `costflow/services/link_opening.py`, `costflow/app/controllers/download_controller.py`, `costflow/app/controllers/grid_interaction.py`, `costflow/views/grid.py` | Speed Lark, Payment Lark and Ramp row actions dispatch only the normalized link already present in the authoritative cloud projection; a click never reopens a source workbook, scans a database or performs network validation. Invalid links produce an immediate diagnostic. Contract actions match the selected contract exactly, deduplicate by contract id/normalized URL and prompt before opening one of several distinct links. Dynamic Cost exports append an unmerged row-level **Link** column backed by the same authoritative URL and a real Excel hyperlink. |
| AI analysis | `costflow/app/controllers/analysis.py`, `costflow/services/cloud_ai_result_authority.py`, `costflow/workers/ai_cost_worker.py`, `costflow/workers/cloud_ai_result_worker.py` | The desktop may read a user-selected attachment, but cloud-active analysis takes the flow and Cost Code dictionary only from verified cloud snapshots. Pending/discard operations are typed `ai_cost_analysis` mutations; apply sends only the analysis id and authoritative revision to the server-owned `apply_ai_cost_analysis` job, then reloads the verified snapshot. The client never constructs shared split rows or reads/writes the local AI-result DAO in cloud mode. The local DAO/SplitEngine lifecycle remains only when no cloud runtime is configured. |
| Translation | `costflow/services/translate.py`, `costflow/workers/translate_worker.py`, `costflow/i18n_strings.py` | Translate text fields via a provider; key stored in keyring. Registered UI terminology keeps **Dynamic Cost**, **Off-process Payments**, source-row commands, export-link labels and the application close confirmation consistent instead of embedding widget-local strings. The close dialog explicitly labels its Yes/No buttons from the active CostFlow language rather than inheriting the Windows locale. |
| File imports | `costflow/services/business_api_source_imports.py`, `business_api/file_imports.py`, `costflow/services/budget_import.py`, `costflow/services/project_budget_import.py` | All production imports use `POST /imports/files` with type-specific parsers: Speed/Payment/Ramp source files, project budget, off-process cost, project/vendor master (including optional supplier `scope_of_work`), project area, contract ledger, worker roster, and cost-code dictionary. Before preview, the desktop reads the current cloud revision for that source or business-import identity; stale local cache state is never used as the write guard. Project-budget confirmation retires the prior current version with a monotonic row revision before publishing the new current version. Source imports default to incremental upsert and never tombstone omitted rows; complete snapshot replacement requires an explicit Ramp UI choice plus preview/confirm and limits tombstones to that source key. The preview reports actual headers, canonical mappings, reliable identity matches, omissions and manual-state migration risks. The background UI lifecycle preserves a failed import's server error code and diagnostics ID rather than replacing them with a worker-finished fallback. Contract scope recognition remains part of contract ledger/cost-code processing, not a standalone import. The former `external_costs` / `scope.dynamic_cost` import surface is retired. |
| Local data foundation | `costflow/db.py`, `costflow/services/business_api_read_cache.py` | Legacy business/mirror tables remain available only to migration, rollback and tests. Once the authoritative runtime is attached, startup skips legacy AutoCache, SplitCache, local Cost Code seeding and `SyncEngine`. Normal 2.2.2 runtime uses only the encrypted account/org/project/view/revision/hash-scoped display cache after online revalidation; no shared-business SQLite table is a read, write, compute or fallback authority. |
| Feature-map registry | 	est_feature_map.py | **Strong** - feature ids, primary entries and symbol paths stay unique and resolvable, so multi-window refactors have one canonical navigation spine |
| Shared field catalog | `costflow/field_catalog.py`, `costflow/views/grid_columns.py` | Define the frozen UI redesign field keys, prefixes, source-column mappings and legacy grid-column bridge so presenters, grids, imports, filters, formulas and reports can share one dictionary. |
| Master data sync & recognition cache | `costflow/master_data_sync.py`, `costflow/project_map.py`, `costflow/db.py` | Mirror Project/Vendor master rows into local SQLite, including display-only `project_number` / `vendor_number` columns, reuse the existing project/vendor name resolvers, and write automatic recognition results into `flow_transactions.recognized_*` cache columns. `replace_projects()` / `replace_vendors()` now preserve the hidden `project_id` / `vendor_id` when an import keeps the same business name and only changes the visible number, so number edits do not recreate the entity or emit delete tombstones. |
| Project cost summary / project info redesign services | `business_api/project_rollup_jobs.py`, `business_api/postgres_read_models.py`, `costflow/services/cloud_financial_display.py`, `costflow/app/controllers/cloud_authority.py`, `costflow/views/grid_columns.py` | The 2.2.2 cost-summary runtime is PostgreSQL-authoritative: migration 036 stores immutable complete rollup revisions, the read model verifies row count and content hash, and the cloud controller publishes one complete revision off the UI thread. Footer, current-display text, metric cards and export reuse the same filtered authoritative row collection. Project profile and pending-cost edits remain typed cloud mutations; normal runtime neither reads nor writes the legacy SQLite presenter path. |
| Unified analysis redesign presenters | `business_api/analysis_projections.py`, `business_api/vendor_supplier_jobs.py`, `costflow/services/business_api_read_models.py`, `costflow/app/controllers/analysis.py`, `costflow/app/controllers/grid_controller.py` | Server jobs resolve vendor identities and materialize supplier rollups, while the scoped analysis API publishes cost-code, fee-category, supplier and metrics projections. The desktop loads those projections through the validated encrypted read cache and wires them into the existing analysis grid modes; it does not recompute shared analysis from local flow rows when cloud data is unavailable. Metrics jump-to-project filters retain project type and cost-owner metadata. |
| Report versions and snapshots | `costflow/services/reports.py`, `costflow/views/report_browser.py`, `costflow/app/controllers/analysis.py` | Generate Phase 9 weekly/monthly report versions, immutable revisions and snapshot payloads for global, project, cost-owner and project-type scopes using the local report mirror tables; expose a real PyQt report browser with scoped generation, time-version/revision browsing, formatted snapshot sections, an editable final report surface, Word/PDF export and automatic generation rule settings. |
| Auth, permissions and scoped windows | `costflow/services/permissions.py`, `costflow/services/scoped_views.py`, `costflow/views/scoped_workbench_dialog.py` | Provide Phase 10 local Supabase Auth mirror services, account approval, role/project permission checks with allow/deny reasons, and Phase 13 cost-owner/project-type/project scoped presenter filtering plus a non-modal PyQt scoped workbench that reuses existing cost summary, report and analysis services. In the Phase 9A cloud cutover, admin-service write operations require a recently issued Supabase `aal2` token, so account/user/session changes need fresh MFA step-up rather than only a remembered admin session. |
| Source acquisition metadata | `costflow/services/source_versioning.py` | Retained only for local acquisition metadata, migration diagnostics and tests. It must not publish authoritative source rows or replace cloud source state; production source imports go through `business_api /imports/files`. |
| Special business modules | `costflow/services/special_modules.py`, `costflow/views/contract_ledger_dialog.py`, `costflow/views/supplier_maintenance_dialog.py`, `costflow/app/controllers/analysis.py` | Provide Phase 12 labor recognition, worker master maintenance, contract ledger manual entry/import and supplier mapping services with local audit/sync writes and recognition cache updates; expose PyQt entries for contract ledger, labor analysis, worker maintenance and a full supplier maintenance workbench. Contract ledger import only auto-generates split detail lines when source project, scope and vendor are all present; incomplete source facts keep user-owned lines but do not create recognized split project/code/amount values. Contract-ledger detail-line add/delete actions accept contract-block row IDs, insert manual rows with unique line ids so repeated adds never overwrite an edited former blank row, and surface stale-row misses instead of failing silently. |
| Unified right-click actions | `costflow/services/right_click_actions.py`, `costflow/views/grid_context_menu.py`, `costflow/app/controllers/grid_interaction.py` | Phase 14 selection normalization and shared translate/download/AI/modify-details actions; `grid_context_menu.py` renders the standard PyQt menu layout and `GridInteractionMixin` wires it into the main grid and scoped workbench with multi-cell selection support. Extra view-specific actions explicitly ignore Qt's `checked` argument so no-argument handlers such as contract detail-line deletion run reliably. |
| Plan consistency acceptance | `costflow/services/plan_acceptance.py`, `costflow/views/plan_acceptance_dialog.py`, `costflow/app/controllers/plan_acceptance.py`, `costflow/views/toolbar.py` | Final redesign acceptance workbench: registry of plan/UI_ARCHITECTURE requirements, runtime MainWindow probes classifying each item as UI-operable vs service-only vs missing, filterable PyQt checklist with refresh/copy/open-shortcut, toolbar **计划验收** entry. |
| Auto-cache & recovery | `costflow/services/cache.py` | Snapshot DB+state to `data/state/auto_cache` every 10 min; offer recovery after an unclean exit. |
| Split-row cache (L1) | `costflow/services/split_cache.py` | Persist `SplitEngine` output in SQLite; fingerprint Excel via mtime/sha1 or SQLite via `flow_transactions` revision + master-data revision; hydrate on startup (stale-while-revalidate) and background incremental precompute. |
| Presenter cache (L2) | `costflow/services/cache_coordinator.py` | Revision-keyed in-memory (+ optional `presenter_cache` table) cache for `CostSummaryPresenter` and `UnifiedAnalysisPresenter` builds; fine-lock state, key locks, and built values are shared by coordinators using the same live `Database`, while each fresh coordinator recomputes its revision so authoritative tombstone and reimport writes cannot reuse stale values. |
| Filter debounce | `costflow/app/controllers/filtering.py` | `FilteringMixin` debounces `_v2_apply_filters` with a 200 ms `QTimer` so rapid filter changes coalesce before grid refresh. |
| View session cache (L3) | — | Removed in the architecture-prep window instead of carrying an unwired stub. Filter debouncing remains separate (see row above). |
| Cloud sync | `test_sync_engine.py`, `test_sync_entity_flow.py`, `test_sync_driver.py`, `test_audit_sync.py`, `test_invariants.py` | **Moderate** - offline fakes cover mirror/audit lanes and cloud-authoritative conflict handling; legacy source-sync tests are retired because source data is no longer a sync lane. |
| Desktop cloud authority runtime | `costflow/services/cloud_runtime.py`, `costflow/workers/cloud_session.py`, `costflow/views/cloud_login_dialog.py`, `costflow/views/cloud_revision_conflict_dialog.py` | Exposes the five shared-business capabilities behind one production HTTP/SSE adapter and one in-memory test adapter. Login publishes identity only after an active heartbeat whose account, organization and authorized-project scope match the server response. All 14 views require complete, scope-matching `cloud_ui_snapshot.v1` manifests and canonical business hashes; account-specific preferences carry their own revision and content hash. The encrypted DPAPI cache activates only after online validation. A failed cross-view load cannot publish the prior view's rows, and mutations fail closed while the requested view lacks a verified snapshot. HTTP/SSE sends the mandatory client-version header, retries only one exact `session_unknown`, resumes from `Last-Event-ID`, and fails closed on malformed jobs, events, hashes or unknown view keys. |
| Cloud business API | `business_api/app.py`, `business_api/ai_analysis_jobs.py`, `business_api/financial_consistency.py`, `business_api/file_imports.py`, `business_api/impact.py`, `business_api/auth.py`, `business_api/read_models.py`, `business_api/sqlite_read_models.py`, `business_api/sqlite_repository.py`, `business_api/repository.py`, `business_api/postgres_repository.py`, `business_api/postgres_pool.py`, `business_api/models.py`, `costflow/services/business_api_client.py`, `costflow/services/business_api_read_models.py`, `costflow/services/business_api_master_mutations.py`, `costflow/services/business_api_reports.py`, `costflow/services/business_api_source_imports.py`, `costflow/views/cloud_jobs_dialog.py` | Full-cloud service boundary for business writes, read models, diagnostics, compute jobs, reports and file imports. Production async database paths share one bounded PostgreSQL pool. Every runtime view carries the same scope-bound `financial_contract.v1`, built only from persisted project-rollup rows: budget contributes once per project and budget/dynamic/incurred/pending/overrun/surplus/remaining-unpaid metrics share one revision and content hash across views. Duplicate project identities or cross-view drift fail closed with evidence naming view, metric, scope, revision, detail/summary totals and record keys. The payment and metrics widget budgets read the current, non-deleted `cloud_project_budget_versions` snapshot; desktop and server share `project_budget_projection` for row normalization and double-count prevention, while the version's `budget_amount` remains the authoritative project total. The cost-code projection also publishes PostgreSQL-only `contract_links.v1` metadata containing contract id/name/preview/download URLs; the link set participates in the canonical projection revision, and pagination fails closed if it changes mid-snapshot. Runtime snapshot normalization publishes canonical flow `contract_ids` through the retained `attributed_contract` UI field so its value, revision and typed mutation descriptor remain one authority contract. Organization-aggregated Project Budget snapshots preserve the authorized `project_ids` in both snapshot metadata and `project_budget_widget.v1`, so the fail-closed desktop widget receives the same exact multi-project identity as the normalized rows. The `apply_ai_cost_analysis` worker locks the server-owned analysis and rebuilds the authoritative split tree and projections; the desktop supplies only the analysis id and expected revision. Production imports use `POST /imports/files` and dispatch by `import_type` to server-side parsers for source files, project budget, off-process cost, project/vendor master (including optional supplier scope), project area, contract ledger, worker roster and cost-code dictionary. The former `external_costs` / `scope.dynamic_cost` bridge, standalone vendor/contract scope import types, and `POST /source/import` normalized-row public endpoint are retired. |
| Cloud migration readiness/export | `costflow/services/cloud_migration_readiness.py`, `costflow/services/cloud_migration_export.py`, `costflow/services/cloud_migration_compare.py`, `costflow/services/cloud_migration_bundle_verify.py`, `costflow/services/cloud_migration_cutover_evidence.py`, `costflow/services/cloud_migration_cutover_packet.py`, `scripts/cloud_migration_readiness.py`, `scripts/cloud_migration_export_bundle.py`, `scripts/cloud_migration_compare_bundles.py`, `scripts/cloud_migration_verify_bundle.py`, `scripts/cloud_migration_cutover_evidence.py`, `scripts/cloud_migration_cutover_packet.py` | Read-only local SQLite migration tooling for the full-cloud cutover. Readiness classifies tables, blockers, duplicates, orphans, pending sync and conflicts, and now also summarizes blocker tables by severity plus the specific tables still carrying pending sync or unresolved conflicts for cutover triage. Export writes a manifest plus per-table JSONL files only for exportable cloud/user-data classes, skipping local-only caches such as translation/download state; the manifest now also records whether the bundle is the main-machine `inventory` bundle or a `comparison` bundle, the operator-provided machine label, and the embedded readiness summary needed for first-release cutover review. A bundle-verification tool now checks that every table file referenced by a manifest exists and still matches the manifest row count and SHA-256 digest. A separate compare tool now diff-checks the authority inventory manifest against a comparison manifest and emits JSON/Markdown table-diff reports for manual cutover review before import. A cutover-evidence wrapper now consumes the readiness JSON plus the authority/comparison manifests, runs bundle verification, and emits one JSON/Markdown verdict artifact that flags blocking readiness issues, broken bundle artifacts, required manual comparison review, and whether the current evidence set is actually ready for cutover. A final cutover-packet tool then combines that verdict with operator-recorded backup and release references so one JSON/Markdown artifact can prove both go/no-go status and rollback anchors for the exact release attempt. |
| 2.2.2 authority-cutover plan | `costflow/services/full_cloud_cutover.py`, `costflow/services/full_cloud_cutover_apply.py`, `costflow/services/postgres_cutover_target.py`, `scripts/phase9_full_cloud_cutover_plan.py`, `scripts/phase9_full_cloud_cutover_apply.py`, `scripts/phase9_full_cloud_cutover_rollback.py`, `config/full_cloud_cutover_policy_v1.json` | Builds the fail-closed, SHA-256-bound plan and streaming JSONL bundle for the one-time local-to-PostgreSQL authority cutover. Every live SQLite table needs an explicit durable/history/cache/runtime/derived/sync-control disposition; a non-empty WAL, an unknown table, unresolved sync/conflict control row without the approved source-authority discard decision, ambiguous target mapping, invalid history timestamp or protected platform-table tombstone prevents target authorization. The policy records that retired sync/conflict rows are control state superseded only after this computer's durable facts are captured; it does not upload those rows as business data. Source and canonical policy hashes bind the manifest; each exported count/hash must equal the plan, a verifier rechecks all JSONL paths/content, and the source hash/WAL boundary is checked again before publishing the bundle directory. Before target I/O, the apply planner binds every source column to an introspected target column, requires a complete primary key and reversible tombstone columns, requires an explicit authoritative organization identity, and rejects any skipped field. The PostgreSQL adapter COPY-stages one table at a time, journals before and applied row SHA-256 hashes, applies scoped upserts/tombstones, and can commit only after persisted row-set hash plus source-active count match. A committed rollback first proves every target row still equals its applied hash, then restores the before-images in reverse journal order and verifies each restored hash; any intervening mutation fails closed. Runtime reads from the quarantined source are forbidden; deletion remains gated on cloud parity plus the 30-day quarantine period. |
| Local data rescue | `costflow/services/local_rescue_service.py`, `costflow/views/local_rescue_dialog.py` | Lets a user package project-scoped local mirror data into `cloud_rescue_requests`; an admin must approve the request before accepted rows are applied locally and re-enqueued through the normal `ChangeEnvelope`/`sync_queue` path. |
| Local save | `costflow/services/local_save.py` | Legacy helper for workbook save-back; new online source flow stores edits in SQLite. |
| Auto update / Velopack | `CostFlow.py`, `costflow/services/update_checker.py`, `costflow/services/velopack_bridge.py`, `costflow/app/main_window.py` | Checks software versions against the remote Velopack feed, downloads full/delta packages, and applies them through `Update.exe`. Velopack lifecycle hook arguments exit in `CostFlow.py` before app bootstrap; manual and forced update apply paths stop presence, sync, caches, timers and background workers before spawning Velopack apply so old processes do not keep package files locked and prompt for the same software version again. Normal window close reuses the same bounded worker-stop discipline for download/import/refresh/grid-build QThreads before WAL checkpoint, preventing `QThread: Destroyed while thread is still running` exits. Installs under `Program Files` or other non-user-writable roots launch `Update.exe apply` through UAC elevation and pass the downloaded package path directly instead of first copying into protected `packages/`. |
| Crash guard | `costflow/services/error_guard.py` | Global excepthook + per-thread guard logging to `data/logs`. |
| UI/data redesign contract | `docs/ui_redesign/` | Frozen design documents for the next CostFlow interface, Supabase data model, formulas, permissions, source versioning and rollout phases. |
Phase 9A production cloud-client note: when the desktop is running with the
business API read-model flag enabled, the user-facing shell no longer wires the
legacy local sync conflict inbox, sync-failed queue, local data rescue, local
data restore/reconcile actions, or the pause-recompute escape controls. The old
pause-recompute state, menu action and refresh short-circuit path are removed
from the normal client code instead of only being hidden. The remaining legacy
local paths are limited to lower-level migration, rollback, or test utilities;
they are not part of the normal cloud client surface.
Phase 9A desktop-startup note: `main()` keeps the business window hidden until
`_run_startup_login_gate()` has completed DB-only bootstrap, active login/runtime
attachment, permanent SQLite shared-business write protection and dispatch of
the first authoritative view request. A failure at any synchronous step exits
before `window.show()`. Heartbeat loss and normal window close share the same
authority cleanup, which invalidates every cloud worker generation and clears
all business publications without re-enabling a local fallback.
The 2.2.2 UI authority composition is explicit and fail-closed. Startup passes
the server-authoritative account, organization and selected project scope to
`MainWindow._v2_configure_cloud_runtime()`; organization-wide views use the
literal `__org__`, while Project Budget remains empty and read-only until the
user selects an authorized project. The client never substitutes a local
organization or chooses a project by list position. All fourteen `ViewMode`
entries share one generation-guarded runtime boundary: view switching cancels
stale publication, verified rows publish atomically, and local presenter/DAO
gathering is unreachable while cloud authority is active.
After publication, one cancellable scope listener resumes from the snapshot's
event sequence. Qt receives only a generation-bound invalidation and reloads a
fresh verified snapshot; it never renders event payloads. Scope, project,
session and close transitions cancel the former listener. Mutations are queued
exactly once and durable jobs allow one visible active job per scope; stopping a
local poller never marks the server job cancelled. Composite payload rejection
clears all retained rows, widgets and action descriptors so an older revision
cannot remain readable behind an empty view.
Synchronous desktop Business API calls and all live-staging HTTP,
authentication and SSE samples use the configured timeout as a hard wall-clock
deadline. The deadline does not renew when an HTTPS CONNECT tunnel or origin
keeps producing small chunks; timeout returns a diagnosable error to the caller,
closes the response
or HTTPX client through a separately bounded best-effort close, and never falls
back to local business data. The staging sampler fsyncs secret-free monotonic
phase markers through client construction, jobs, desktop construction,
authentication and cleanup; cleanup cancels queued executor work without joining
a blocked network task. Its offscreen teardown accepts only the harness-owned
close confirmation and records separate desktop, Qt, executor and HTTP-client
close boundaries; the product's normal user close confirmation is unchanged.
The measured login sends the same committed client-version header as the desktop,
so the server's minimum-client gate remains part of the live acceptance path. TLS
hostname verification, active-session enforcement and the measured CONNECT
profile remain unchanged. The live filter probe follows current row order to use
the first non-empty value for its configured column and fails closed only when
the entire published view has no usable sample.
AI cost analysis follows the same authority boundary. Single and batch results
become typed cloud mutations, the summary is populated from the verified
internal `ai_cost_analysis` snapshot, and apply delegates the split rebuild to
the server job. Project and Cost Code picklists come from verified snapshots;
`AICostAnalysisDAO`, local record reload, SQLite Cost Code data, `SplitEngine`
and local split-row replacement are unreachable in the configured cloud mode.
Phase 9A cloud diagnostics note: production clients upload redacted structured
diagnostic events instead of raw local log files. The business API records
server-side `/auth/login` success/failure/lockout events, authenticated desktop
clients upload API request metadata, login-success, exception and performance
events with machine id, app version and operation/diagnostic ids, and failed
uploads are kept in a short-term local JSONL queue. Admin users can query
`GET /diagnostics/client-events`; ordinary users cannot. Passwords, tokens,
service keys, DSNs, PFX material and full local paths are redacted before
upload.
Phase 9A PostgreSQL runtime contract note: the `costflow_business` runtime role
can select, insert and update the typed mutation, compute-job, flow-output,
diagnostics and durable-history relations needed by the API and workers, but
cannot create schema objects or directly delete those rows. Migration/admin
identities remain separate for schema setup, migration metadata and cleanup;
diagnostic pruning runs through its security-definer function rather than a
runtime DELETE grant.
The active-session boundary grants that role only `SELECT` on
`cloud_sessions(session_id, user_id, revoked_at, login_at)` and `UPDATE` on
`revoked_at`, with role-scoped RLS policies. Typed project/vendor master
creation and soft deletion use explicit role-scoped INSERT/UPDATE RLS policies;
neither path grants runtime DELETE. Migration 032 also closes the measured
typed-mutation ACL gaps for budget rows, contracts and contract lines, contract
row overrides, Cost Codes, off-process costs and workers. Direct DELETE remains
revoked there except for the three budget tables used by the explicit
project-budget permanent-delete operation and the two authoritative job row
tables whose refresh handlers replace only their scoped fingerprint or
contract-rollup output before inserting the next revision. Their append-only
output ledgers remain non-deletable by the runtime role.
Migration 037 gives each off-process parent a stable UUID and adds the
RLS-protected `cloud_off_process_payments` child relation. Runtime mutations can
insert, update or soft-delete only project-authorized payments. The parent
shape migration fails closed when any active or deleted legacy parent exists,
until the batch preflight provides explicit count and batch evidence.
For the 2.2.2 cutover this existing runtime identity remains `LOGIN`; the
application-restore gate proves it is simultaneously `NOSUPERUSER`,
`NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION` and `NOBYPASSRLS`, together with
its exact RLS, object-permission, 43-table, count and content-hash contracts.
Splitting it into a separate LOGIN service identity plus a
`costflow_business NOLOGIN` group role belongs to the deferred full-platform DR
exercise and is not performed during this release.
Authoritative PostgreSQL mutation snapshots normalize database time, decimal and
UUID scalars before they are written to JSONB audit history, so the committed
audit row remains replayable across typed project/profile and master writes.
Phase 9A write-contract note: business API mutation commits, file imports and report-snapshot creation now require an actor session and an idempotency key. Mutation commits carry guarded revisions; source file imports use the authorization-first `/imports/files` router plus server-side import revision checks for source replacement; report snapshots are append-only, so their retry contract is duplicate prevention rather than stale-overwrite prevention. File-import retries retain the raw-file hash for audit while comparing a canonical server-parsed import fingerprint and the full request metadata, so semantically identical workbook re-serializations replay safely but changed import content or request identifiers remain conflicts. `BusinessApiClient` sends `X-CostFlow-Actor-Session-Id` and `Idempotency-Key` for `/mutations`, `/imports/files` and `/reports/generate-snapshot`, and the API stores the cleaned actor/idempotency values before repository execution. Release-sanity verifies the mounted router, its authorization-before-stream boundary, and the persisted server-side compute-projection registry rather than retired desktop worker names.

Compute-job receipt evidence owns an advisory worker gate and claims only its
exact target jobs, so a concurrently running shipping worker cannot consume a
fault probe. Source-fingerprint outputs use `job_id` identity and a
`(source_key, output_revision)` uniqueness boundary, allowing independent
source projections to advance from the same revision without collision.
The full-cloud authority terminal consumes that exact ten-job receipt matrix,
including lease, retry, dead-letter, audit and output-revision proof, rather
than synthesizing unresolved job results from success-only polling.

CostFlow 2.2.2 server authority adds a complete `cloud_ui_snapshot.v1`
runtime boundary for all 14 desktop views, including `__org__` snapshots that
retain exact project identity in project-budget rows and widget payloads.
Provider keyset pages and their HTTP envelopes retain one unchanged projection
revision across the complete cursor chain, are hashed only after completion, and publish entity identity, editable
fields, typed mutation descriptors, row actions and cloud preferences.
An integer preference revision of zero is the authoritative empty-preference
state; missing, blank or malformed revisions still fail before publication.
Contract-ledger contract and detail rows publish their editable `led_*` display
keys, including award status, from the same canonical PostgreSQL values used by
their typed mutations,
so desktop authority validation never has to infer or locally rebuild them.
The Cost Code dictionary, project information, supplier, worker roster and
off-process cost views apply the same rule to their editable `ccd_*`,
`project_info_*`, supplier, `wk_*` and `op_*` display keys. The runtime snapshot
boundary projects each display key from the exact canonical PostgreSQL value
used by its typed mutation; worker recognized names are read from their durable
worker JSON rather than reconstructed on the desktop.
The off-process paid amount is read-only in the grid and is derived from active
authoritative child payments. Double-clicking that paid cell, or choosing its
context-menu action, opens the bilingual child-payment dialog; add, edit and
delete actions use typed cloud mutations and refresh the authoritative view,
with no SQLite shared-business write or local paid-total fallback.
Server flow-leaf projection also gives an exact active project master name or
number match precedence over an ambiguous token-only split result, keeping the
leaf scope aligned with the authoritative flow detail projection.
Payment, metrics, project-budget and cost-report views additionally receive explicit
server-built widget payloads; metrics benchmark choices and contract remarks
are shared typed PostgreSQL writes, while cost-report capture is a persisted
server job. Durable change events use SSE replay plus `LISTEN/NOTIFY`; an
organization subscription combines `__org__` events with only the caller's
authorized project events. Mutation-backed events expose the persisted
`client_mutation_id` through one indexed audit join, while non-mutation events
retain an explicit empty value, so clients can correlate an exact write without
accepting an adjacent event. PostgreSQL notification waits use bounded native
`notifies(timeout=..., stop_after=1)` intervals, and cancellation finishes the
active interval, stops before the original heartbeat timeout, and then returns
the shared pool lease, so a closed SSE client cannot hand an `ACTIVE`
connection to the next mutation or retain scarce pool capacity. Sessions have a
server-side seven-day absolute age,
and every async database component shares one bounded PostgreSQL pool with
pool-wait metrics. Full flow-leaf rebuilds partition the stable source order
across at most four spawn-isolated compute processes, retain the established
recognition oracle, join the shards only after every process succeeds, and then
publish the complete leaf set through one PostgreSQL `COPY`. A bounded persistent
pool is reused only for the same worker count, while every task receives the full
current source/master/rule inputs; workers return compact preformatted COPY
chunks and a failed shard is discarded before any database write. Small scoped
jobs remain inline so ordinary edits do not pay process-startup cost. The staging
performance collector runs the real rebuild in an exact 4-core/8-GiB cgroup,
uses one warm-up plus three measured runs for both 30,141 active sources and a
distribution-preserving independent-key 2x set, and fails closed on the 43,315
split-row inventory, absolute hard limits, the exact unrounded median ratio, or
any full-field difference from the same-H unoptimized recognition oracle. The
collector is copied into the Business API image so formal measurements execute
the immutable image bytes without a host source bind; only the evidence output
directory is mounted. Build-time commit/tree/archive labels must match the
requested evidence binding, mountinfo must prove the image source root is not
covered, planner statistics are refreshed after constructing the independent-key
2x set, and every one of the three measured count/hash results must match the
oracle rather than only the first sample.
Source-transaction
manifests and rows come from one
repeatable-read snapshot, reject the retired nonzero offset, and publish only
revision-bound keyset cursors. The `apply_ai_cost_analysis` job accepts only an
analysis id and expected revision, derives authorization from the authenticated
user context, locks the analysis, rebuilds the authoritative split hierarchy
and projections on the server, and emits one durable event for each affected
project. The operator cutover journal is not a runtime API: it records both the
before-image hash and the applied-row hash so a committed rollback fails closed
if a later writer changed the row.

The 2.2.2 SQL remains a backward-compatible increment over the approved
production business-schema baseline. Migration 031 creates only the measured
missing authority targets: source metadata, knowledge/reconciliation/AI
analysis, source version/import history, report definition/revision/snapshots,
and labor rules/entries. It also adds organization scope and tombstones to the
source/import/split bridges and backfills source snapshot manifests. API startup
then machine-checks the exact 25-table
authority baseline contract instead of assuming that an accidentally present
or similarly named table is sufficient. The conditional real-Postgres cutover
test expands the server-contained 66-policy contract into a 39/39 PK,
required-column and tombstone-capability matrix. Release validation restores the
exact production dump into an isolated database, accounts for each of its 43
`TABLE DATA public` entries, applies all candidate migrations, and runs focused
runtime-role tests without connecting to production. Vanilla PostgreSQL without
the approved baseline is expected to fail this precondition rather than receive
invented reduced tables. Change-event and diagnostic retention is 180 days and
runs once daily through the resource-bounded compose worker.

The application-level restore hard gate uses
`scripts/phase9_local_dump_restore.py`. Its default plan mode hashes an
explicitly supplied local `pg_dump`, binds the exact source commit/tree/archive,
and requires an exact `repository@sha256:<digest>` image reference without
calling Docker. `--apply` first verifies that the local image ID is immutable
and that the requested RepoDigest is present, then starts one uniquely labelled
disposable container on a dynamically allocated `127.0.0.1` port. Owner and ACL
restoration remain enabled unless the operator explicitly passes `--no-owner`
and/or `--no-acl`. When an exact dump TOC names platform object owners that the
pinned image does not initialize, repeatable `--ensure-nologin-owner-role`
arguments create or converge only those named roles to `NOLOGIN`,
`NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION` and
`NOBYPASSRLS` before restore. These isolated owner/ACL placeholders neither
grant platform capability nor alter the separate `costflow_business LOGIN`
runtime-role contract. A schema-filtered restore may explicitly repeat
`--ensure-restore-schema` for a missing selected schema such as `auth`; after
creating the disposable target database, the runner creates only that validated
identifier with `supabase_admin` ownership and verifies its `pg_namespace`
owner before `pg_restore`. It does not infer or initialize other platform
schemas. The native verifier argument array must publish the same
immutable `costflow.application_restore_gate.v1` bytes that it writes to disk;
that gate binds the independently captured expected authority, the frozen 43
CostFlow business `TABLE DATA public` relations from the current pre-release
production authority dump, CostFlow
role/RLS/permission and account UUID/MFA hashes, migration ledger 013-039, and
rollback/reapply state hashes. The 43-table data comparison deliberately
excludes the 21 later CostFlow application/history/projection relations in the
same 64-table production dump, whose
schema and rollback/reapply state are instead proved by the 013-039 migration
gate. Expected-authority capture remains DSN-based by default; its explicit
`ssh_admin` mode validates the Phase 9 SSH host/port/user/key inputs, then keeps
one `REPEATABLE READ READ ONLY` session through fixed
`sudo -n docker exec -i supabase-db psql --username=postgres
--dbname=postgres` argv. It never reads `POSTGRES_PASSWORD`, invokes a local
shell, prints raw rows/account identifiers/policy text, or persists remote
stderr; framed CSV stays in process and failures expose only a sanitized code
or SQLSTATE category. The bounded 64 MiB CSV field ceiling accommodates the
measured production authority rows without removing a memory safety limit. The runner
passes the temporary DSN/password only through its environment and records only
artifact sizes/hashes. It never lists or inspects unrelated containers and
removes only the exact container ID whose generated name, image ID, run label
and dump-hash label all match this run. Identity mismatch therefore fails
closed without targeting staging or production. Full Supabase platform
bare-metal reconstruction is a separate post-release DR exercise and does not
replace or weaken this release hard gate.

The disposable verifier connects as the validated restore executor
`supabase_admin`, rather than assuming that the platform `postgres` role can
initialize the application migration ledger. Migration failures retain only a
sanitized migration basename/version, SQLSTATE class and operation category in
child evidence; SQL text, DSNs and credentials are never persisted.

The committed `tests/fixtures/phase9_nonproduction_authority/` baseline is the deterministic non-production parity fixture: existing bundle verification, comparison and authority-audit tools validate its five authority layers. JSON/JSONL fixture hashes use canonical LF-normalized bytes so a Git LF/CRLF checkout has one identity, while SQLite remains raw-binary hashed. `phase9_durable_delta.py --baseline-manifest` binds its SQLite source, necessary-conflict input and target to frozen SHA-256 values before any target connection is opened; it is not a substitute for actual production counts or migration evidence.
imports and report-snapshot creation now require an actor session and an
idempotency key. Mutation and source-import writes also carry `base_revision`;
report snapshots are append-only, so their retry contract is duplicate
prevention rather than stale-overwrite prevention. `BusinessApiClient` sends
`X-CostFlow-Actor-Session-Id` and `Idempotency-Key` for `/mutations`,
Postgres repositories return the original audit/revision, source-batch or report
snapshot response for duplicate idempotency keys instead of incrementing
revisions, enqueuing compute jobs again or creating duplicate reports. Mutation
and import responses preserve each persisted compute job's live queue,
lease, running or terminal status when an idempotent replay races the worker.
Migration 033 makes compute-job cancellation and progress durable. Authorized
owners (or admins within the same scope) can cancel queued work atomically or
request cancellation of leased/running work through `POST /jobs/{job_id}/cancel`.
The worker observes active cancellation on a separate control connection every
250 ms, persists real handler stages and counters, rolls back uncommitted domain
output at the next safe checkpoint, and cannot publish a stale output revision
after cancellation. The same small `job_control.checkpoint_job` boundary is used
by sequential and bounded-parallel projection implementations.
Migration 034 adds a partial composite index over immutable leaf projection rows
for the real project-scoped flow, metrics, payment and cost-summary read path.
The query-plan collector chooses one deterministic, populated project scope (the
largest real project by leaf count) instead of treating a 250-project majority of
the table as a selective UI request; production acceptance still requires
`EXPLAIN (ANALYZE, BUFFERS)` to use the migration 034 index rather than merely
shrinking the sample below the full-scan threshold. Cost-summary helper queries
push the requested project IDs into PostgreSQL instead of filtering an
organization-wide aggregate in Python.
Migration 035 records revision-fenced Cost Code dictionary projection scans.
Dictionary changes enqueue one background scan bound to the Cost Code, project
master/mapping and recognition-rule identities. The scan reuses the existing
SplitEngine and publishes only records whose canonical leaf projection changed;
it locks only those changed source rows for the final revision check, so a newer
source or authority revision supersedes stale work instead of being overwritten.
Startup, login, navigation, sorting and filtering never enqueue this scan.
Migration 036 records immutable project-rollup snapshot rows and a manifest
row count/content hash. Every output covers the complete authorized project set
at one revision; scoped jobs recompute only impacted projects, copy unchanged
projects forward and advance the current pointer only after the complete
snapshot is durable. A stale worker cannot publish over a newer revision.
Existing Postgres databases are upgraded by
`business_api/sql/010_business_mutation_write_contract.sql` and
`business_api/sql/011_report_snapshot_write_contract.sql`.
## 3. High-level architecture
```mermaid
flowchart TD
  launcher["CostFlow.py / python -m costflow"] --> bootstrap["costflow.app.bootstrap.install_requirements"]
  bootstrap --> mw["costflow.app.main_window.MainWindow"]
  mw --> mixins["controller mixins (costflow/app/controllers)"]
  mixins --> services["services (DB cache, AI, translate, cloud, local save)"]
  mixins --> workers["QThread workers (load / split / AI / translate / recalc)"]
  mixins --> integrations["Playwright integrations (Lark / Ramp / download)"]
  mixins --> views["views (grid, dialogs, presenter)"]
  services --> db[("SQLite: data/costflow.db")]
  workers --> domain["domain modules (loader, schema, split_engine, project_map, cost_*)"]
  integrations --> transformer["legacy_lark_ramp_transformer"]
  transformer --> db
```
`MainWindow` is a thin shell: it owns Qt widgets and wiring, but its behavior is
composed from single-responsibility **controller mixins**. Domain logic (parsing,
splitting, rollups, resolution) is Qt-free and lives in package-root modules so
it is unit-testable without a GUI.
### 3.1 Layering and dependency rules
```
CostFlow.py                    # launcher only — no feature logic
  costflow/app/                # Qt shell + controller mixins
    controllers/               # MainWindow behavior (one concern each)
  costflow/views/              # reusable PyQt widgets and dialogs
  costflow/workers/            # QThread wrappers (load, split, AI, translate)
  costflow/integrations/       # Playwright / network (lazy-import in run())
  costflow/services/           # presenters, cache, permissions, reports
  costflow/*.py                # Qt-free domain (loader, split_engine, schema, …)
    db.py, paths.py            # persistence and path anchors
```
- Domain modules at package root must **not** import PyQt6.
- `costflow` must **never** import `CostFlow.py` (one-way dependency).
- Playwright and network I/O live only under `integrations/` with lazy imports
  inside worker `run()` methods.
- Redesign **presenters** build `PresentedView` in `services/`; `views/presenter.py`
  adapts them to `GridRow` for PyQt — do not put business formulas in views.
### 3.2 MainWindow mixin composition
Inheritance order (leftmost wins on method name conflicts):
| Order | Mixin | Module | Primary responsibility |
| --- | --- | --- | --- |
| 1 | `ProjectResolutionMixin` | `project_resolution.py` | Project/vendor resolution, filter candidates |
| 2 | `PersistenceMixin` | `persistence.py` | DB generation stamp, refresh-input memoization, save/sync |
| 3 | `PlanAcceptanceMixin` | `plan_acceptance.py` | Plan acceptance dialog entry |
| 4 | `EditingMixin` | `editing.py` | Cell edits, undo stack, lazy split, contract mutations |
| 5 | `FilteringMixin` | `filtering.py` | Filter chain, 200 ms debounce, search, filter persistence |
| 6 | `GridInteractionMixin` | `grid_interaction.py` | Right-click menu, selection, header sort/filter channel |
| 7 | `GridMixin` | `grid_controller.py` | Grid refresh, matrix mode, column/view state |
| 8 | `AnalysisMixin` | `analysis.py` | Summaries, imports, AI, translation, reports |
| 9 | `WorkbookMixin` | `workbook.py` | v2 load pipeline, costflow init, split precompute |
| 10 | `RefreshMixin` | `refresh.py` | Lark/Ramp online refresh orchestration |
| 11 | `DownloadMixin` | `download_controller.py` | Attachment downloads, legacy dict bridge |
The shell in `main_window.py` still owns widget creation (`initUI`), shared
attributes (`_costflow_*`, `_v2_*`), the hidden legacy `QTableView`, and startup
timers.
### 3.3 Runtime load sequence
```mermaid
sequenceDiagram
  participant WB as WorkbookMixin
  participant API as business_api read models
  participant L as loader/read-model cache
  participant SC as SplitCacheService
  participant UI as MainWindow UI thread
  participant SP as SplitPrecomputeWorker
  WB->>API: _v2_load_workbook
  API->>L: load records, indices, SplitEngine
  L->>SC: try_hydrate on worker thread
  L->>UI: loaded result
  UI->>UI: sync_master_indexes_to_local
  UI->>UI: mirror legacy all_records
  UI->>UI: debounced _v2_apply_filters
  UI->>UI: _v2_refresh_grid
  UI->>SP: _maybe_start_split_precompute if cache stale
  SP->>UI: incremental split rows
```
On v2 load failure for non-SQLite paths, `_on_v2_load_failed` falls back to
`ExcelLoadWorker` so the grid is not blank.
### 3.4 Cache tiers
| Tier | Module | Status | Invalidation |
| --- | --- | --- | --- |
| L0 crash recovery | `services/cache.py` (`AutoCacheService`) | Active | Periodic snapshot to `data/state/auto_cache` |
| L1 split rows | `services/split_cache.py` | Active | `compute_cache_fingerprint` (Excel mtime/sha1 or SQLite revision) |
| L2 presenters | `services/cache_coordinator.py` | Active | Shared fingerprint + budget/override revision for `cost_summary` namespace |
| L3 view session | — | Removed in architecture prep | — |
| Ad-hoc | `_v2_cost_summary_cache` on `MainWindow` | Active | Inline tuple key for legacy cost-summary fallback path with `cache.cost_summary_legacy.hit/miss` perf events |
**Stale-while-revalidate:** hydrated split rows render immediately; background
`SplitPrecomputeWorker` fills gaps when the fingerprint is stale. Lazy split:
fewer than 50 missing records → sync `auto_split` on UI thread; 50 or more →
worker thread.
### 3.5 Dual record model and legacy bridge
- **v2 path:** `List[Record]` in `_costflow_records` plus `SplitEngine`.
- **Legacy mirror:** `all_records: List[dict]` built via
  [`legacy_adapter.py`](costflow/app/legacy_adapter.py) for downloads, door
  filter and the hidden `RecordTableModel` / `QTableView`.
- **Presenter safety net:** `build_rows` may call `split_engine.auto_split(rec)`
  when no cached split rows exist for a record.
- **Matrix mode:** when two or more projects are selected in supported view
  modes, `GridMixin` uses `build_matrix_rows` instead of flat `build_rows`.
## 4. Data analysis logic
```mermaid
flowchart LR
  online["Speed Lark / Payment Lark / Ramp"] --> exports["downloaded source files"]
  exports --> transformer["legacy_lark_ramp_transformer"]
  transformer --> upload["POST /imports/files"]
  upload --> cloud_source[("cloud source_transactions")]
  cloud_source --> records["business API read models"]
  records --> resolve["project_map resolvers"]
  records --> split["split_engine + amount_classifier"]
  split --> cache["services.split_cache (SQLite)"]
  resolve --> rollup["cost_rollup / cost_logic"]
  split --> rollup
  rollup --> presenter["views.presenter build_* views"]
  presenter --> grid["views.grid"]
```
1. **Online refresh / manual source import**: integration workers or toolbar
   import actions provide Speed Lark, Payment Lark and Ramp source files to
   `source_ingestion.ingest_source_artifact`.
   Speed Lark browser export must open the "下载的数据范围" dropdown and select
   `Construction Cost Request / 全部数据表`, producing a workbook with all three
   Construction Cost Request sheets.
2. **Transform**: `legacy_lark_ramp_transformer.analyze_workbook` reads the raw
   source workbook directly and returns canonical Lark/Ramp analysis rows.
   `business_api /imports/files` maps those rows into cloud `source_transactions`; there is no
   `legacy_output.xlsx`/`Lark&Ramp_total` staging file in the normal Excel path.
   The manual desktop entry runs the server preview/confirm/cancel lifecycle in
   `BusinessApiSourceImportWorker`; only the confirmation prompt and the
   authoritative repaint run on the UI thread. Each callback is bound to its
   originating worker so a stale terminal callback cannot affect a later import.
   Cloud flow-projection repaint also clears local split engine/cache state before
   presenting the read-only authoritative projection.
   `source_ingestion.find_suspicious_amounts` flags rows whose 流程金额 is
   implausibly large (door/zip digits concatenated into the amount by the frozen
   transformer, > `SUSPICIOUS_AMOUNT_THRESHOLD`) into `SourceIngestionReport`; the
   import handler **warns for manual review only** — it never rewrites the value
   and never edits the frozen transformer (owner 2026-06-08).
3. **Load**: `loader.load_flow_transactions` reads `flow_transactions` and maps
   columns via `schema.COLUMN_KEYS`.
4. **Reference data**: cost codes (`cost_code.load_cost_codes`), projects and
   vendors (`project_map.load_projects`/`load_vendors`) are loaded from
   `inputs/` and indexed for O(1) lookups. `master_data_sync.sync_master_indexes_to_local`
   mirrors loaded Project/Vendor rows into local `cloud_project_master` and
   `cloud_vendor_master` tables without connecting to Supabase. `project_id` and
   `vendor_id` are hidden technical keys in the mirror tables; `project_number`
   and `vendor_number` are visible display fields.
5. **Resolve**: `master_data_sync.FlowRecognitionService` extracts source
   project tokens / project text / payee values from `flow_transactions` rows or
   `Record`s, then delegates matching to `project_map.ProjectResolver` and
   `project_map.VendorResolver`. Project recognition uses project names/address
   text (`exact_name`, `norm_core`, door and fuzzy methods), with `confirmed`,
   `suggested`, `ambiguous` and `unmatched` states; the visible Project Number is
   not an automatic-recognition key. Vendor recognition likewise uses vendor/payee
   names, not Vendor Number. Explicit user mapping rows may still point a source
   token to a hidden technical id after user confirmation. Results are cached in
   `flow_transactions.recognized_project_*` and
   `flow_transactions.recognized_vendor_*`; future user-confirmed
   `project_mapping` / `vendor_mapping` overrides can replace these automatic
   cache values.
6. **Split & classify**: `split_engine.SplitEngine` + `amount_classifier`
   decompose each flow row into 一级/二级/三级 split rows; results cache in SQLite
   so restarts hydrate without recomputing (see `split_cache.compute_cache_fingerprint`
   for `SQLite:flow_transactions`; bump `_SPLIT_ALGORITHM_VERSION` whenever
   `auto_split` output can change so caches rebuild — currently `split-rules-v6`).
   - **Stable `record_id`**: a globally-unique 63-bit hash of the business
     `record_key` via `schema.record_id_for_key` — **not** `source_row`, which
     drifted on re-import and collided across sources (payment_lark and speed_lark
     share `source_row` ranges, so a payment row and a speed row could map to the
     same id). Every flow→record_id derivation routes through that one helper.
     `split_rows.record_key` (schema v15+) anchors targeted invalidation and
     `SplitCacheService.try_hydrate` re-alignment; **schema v16 now only backfills
     `split_rows.record_key`** — its earlier `record_id`→`source_row` remap was
     removed because `_ensure_current_schema` re-runs it on every open and it
     clobbered the freshly-rebuilt hash ids.
   - **二级行项目名 (1C)**: come from `sw_project_addr` (L1 — the frozen
     transformer's authoritative clean project list), never re-parsed from
     `desc_details`. `split_engine.project_name_from_detail` strips labour wording
     from each `desc_details` segment — **both** the leading "N days/hours…at"
     prefix (`"6 days at 1585"` → `"1585"`) **and the trailing "N hrs/days" suffix**
     (`"1049 Woodland Ave 9 hrs"` → `"1049 Woodland Ave"`, owner 2026-06-08) — and
     maps the remainder back to its matching L1 token (so a 二级行 shows the clean
     address, not the raw labour text, which also broke the 项目筛选 exact-match and
     could hide a whole flow from the main grid). 金额/成本码按 `desc_details` 内容归到对应项目。
   - **二级行金额**: `amount_classifier.classify_and_split` distributes the flow
     amount by per-project 工天 (workdays; **8h = 1 workday**; days + hours/8
     combined, incl. 个工作日/工作日/half day/半天). The per-project breakdown is read
     from `desc_details` or, when insufficient, falls back to `desc_reason`
     (breakdowns often live in the reason newlines); delimiters `|`/newline/`/`.
     A rate from the reason (`*N` / `每天N`) yields exact "计算拆分"; otherwise the
     total is split proportionally ("比例拆分"). When the source gives no
     per-project quantity (~45% of multi-project rows: 材料采购/加油/客服补录 etc.)
     it splits evenly, marks `amount_assumed_average`, and the presenter reds the
     split_amount cell for confirmation. 拆分金额依据 surfaces 3 classes:
     **分析计算拆分** (any code-derived split) / **平均拆分** / **人工拆分** (user edit).
   - **User edits are protected per-record**: once any split row of a record is
     `is_user_modified` (edit/insert/delete — `delete_row` marks the survivors),
     `clear_auto_rows`/`store_all` skip that whole record (`_DELETE_AUTO_ROWS_SQL`)
     and it is not re-split, so manual corrections survive re-import / version-bump
     rebuilds (user-priority, matching `cell_state`).
   - **Open parent-row dialogs refresh locally**: split insert/delete and split
     amount/project/code edits refresh the open rowset dialog immediately while
     deferring the heavy main-grid rebuild until the dialog closes. Inserted split
     rows are blank manual leaf rows for recognized project, recognized Cost Code
     and recognized split amount; leaf split rows use single-select Cost Code
     editing and never create grandchild rows.
   Incremental precompute uses `update_for_records` (not full `store_all`);
   hydrate runs on the load worker thread before the UI paints.
7. **Roll up**: `cost_rollup`/`cost_logic` aggregate by cost code, supplier,
   contract, fee category and metrics.
8. **Present**: `views.presenter.build_*` turns aggregates into row/matrix
   structures for the grid. In the subject Cost Code view, `(未分类)` is an
   independent top-level outline group: its detail flows can still collapse, but
   its subtotal row remains visible at row outline levels 1/2 so footer totals do
   not include amounts that have no visible subtotal in the folded grid.
Manual source import accepts Speed/Payment `.xlsx/.xlsm/.csv` exports and Ramp
`.xlsx/.xlsm/.csv/.zip` exports. Excel workbooks with expected source sheets are
passed directly to the analyzer. Speed Lark Excel workbooks are rejected unless
they contain `Construction Cost Request`, `Construction Cost Request（1）` and
`Construction Cost Request（1）（2）`, preventing a single-table export from being
silently analyzed as complete data. Ramp ZIP files are unpacked safely, and CSV
or renamed single-sheet inputs use a small temporary workbook only when the raw
artifact is not already a readable source workbook.
Each Ramp file/table is read against its own actual header row before any rows
are combined. The exact aliases `Cost Code ID` and `Sage Intacct Cost Code ID`
map to canonical `cost_code_id`; duplicate headers, missing required columns or
conflicting simultaneous aliases fail the preview. Every canonical logical row
is retained. A stable business-field fingerprint plus deterministic occurrence
ordinal represents duplicate-row multiplicity without using physical row,
column order, file name, export time or full attachment URL as business identity.
The separate content hash still records content changes. The default incremental
mode adds/updates reliable identities and preserves omissions. Complete snapshot
replacement is explicit, source-key scoped and displays omitted identities plus
any manual split/adjustment state that cannot be migrated safely before confirm.
Speed and Payment Lark imports additionally scan the source workbook attachment
columns for external hyperlinks, `HYPERLINK(...)` formulas, internal
`#'Sheet'!$AP512`-style references and `N attachment(s)` display text by request
number. They backfill `url`, normalize `N attachment(s)` into numeric
`attachment_count`, and force `has_attachment=Yes` whenever a positive count is
known, including rows where the unchanged legacy transformer returned `无`.
Display code also parses older cached `N attachment(s)` values, so existing
imports render `有/N`; rows with only an attachment flag render `有`, and rows
without an attachment render `无`. Ramp remains `有/无` because its source does
not expose a reliable count. If older Payment rows already in SQLite have a
blank `url`, the open-link path lazily resolves the original source workbook's
`HYPERLINK(...)` formula text by request number, updates the in-memory row and
persists the recovered URL locally before opening it.
`flow_transactions` columns are split into business fields, recognition cache
fields and sync/audit fields. Business fields mirror `schema.COLUMN_KEYS`: `flow_type`, `request_no`,
`status`, `desc_project`, `has_attachment`, `url`, `attachment_count`,
`desc_reason`, `desc_details`, `desc_cost_code`, `sw_cost_code`, `payer`,
`payee`, `amount`, `flow_split_amount`, `sw_split_amount`, `d_door_numbers`,
`fg_door_numbers`, `desc_project_addr`, `sw_project_addr`, `split_row_type`,
`split_basis`, and `remark`. Recognition cache fields are
`recognized_project_id`, `recognized_project_name`, `recognized_project_state`,
`recognized_project_method`, `recognized_project_score`,
`recognized_vendor_id`, `recognized_vendor_name`, `recognized_vendor_state`,
`recognized_vendor_method`, and `recognized_vendor_score`. Sync/audit fields
are `record_key`, `source_key`, `source_artifact_path`, `source_sheet`,
`source_row`, `source_record_id`, `imported_at`, `updated_at`, and `raw_json`.
SQLite **schema version 34** (`SCHEMA_VERSION` in `costflow/db.py`) is the
current local data foundation for the UI redesign. Version 12 introduced
`cloud_*` mirror tables for the Supabase business tables defined in
`docs/ui_redesign/SUPABASE_SCHEMA.md`, plus `sync_queue`, `audit_log` and
`conflict_log`. Later migrations added recognition cache columns, split-row
`record_key` (v15+), a `split_rows.record_key` backfill (v16 — its earlier
`record_id`→`source_row` remap was removed once `record_id` became a
`record_key` hash), idempotent repair indexes (v14–v15 release hardening), and
v32 project-profile columns `show_in_cost_summary`, `adu_exterior_wall_area`
and `adu_roof_area`, and v34 display-only `project_number` / `vendor_number`
columns on master rows. v34 backfills null number fields from legacy ids but
preserves explicit blank strings, so clearing a number remains a real user state.
See [§7.5](#75-domain-model-reference) for table groups.

CostFlow 2.2.2 adds a connection-level, fail-closed SQLite authority guard. It
is enabled only after the authenticated cloud-session barrier and local schema
startup have completed. From that point onward SQLite rejects every data or
schema mutation outside the explicit device-only allowlist (`settings`,
`downloads_index`, and `translation_cache`), including writes issued through
legacy DAOs, raw transaction connections, triggers, outbox suppression, and
future tables. The guard is permanent for that connection and its allowlist
cannot be expanded at runtime; shared business mutations must use the cloud
runtime instead.

`field_catalog.FIELD_CATALOG` is the shared field dictionary for the redesign.
It registers the frozen `flow`, `source`, `recognized`, `project`, `vendor`,
`scope`, `budget`, `contract`, `labor`, `report`, `override` and `audit`
prefixes from `docs/ui_redesign/DATA_DICTIONARY.md`, and stores source-column
mappings for downstream presenters, grid columns, imports/exports,
filters/sorts, formulas and reports. It deliberately keeps `scope_cost_code`
and `flow_cost_code` as separate keys: `scope_cost_code` is the canonical
Explanation-of-Scope/category code, while `flow_cost_code` traces source flow
codes from `flow_transactions.sw_cost_code`, `flow_transactions.desc_cost_code`
or split rows. `views/grid_columns.py` now exposes an optional `field_key`
metadata bridge so existing column keys can migrate to the shared catalog
gradually without changing current rendering behavior.
The standard cost-code dictionary loader orders active rows by normalized Cost
Code before `sort_index`, so manually added subjects appear in their code
position instead of at append order.
Phase 4-6 introduce `services.project_views` as the local-first data service for
the redesigned project-level views. `CostSummaryPresenter` always starts from
`cloud_project_master`, so every Project master row appears even when there are
no matching flow rows. Source rows whose project token is blank, unmatched,
ambiguous, or resolves to a project missing from Project master are grouped into
bottom unconfirmed rows. Amount formulas use leaf `split_rows.split_amount` only
and never source `flow_transactions.amount` for project paid totals; parent split
rows are skipped by checking whether another row points to them as
`parent_row_id`. Cost summary display is gated by
`cloud_project_profile.show_in_cost_summary`: an explicit `是` shows the project,
an explicit `否` hides it, and the default is `是` only when a cost owner exists.
Cost summary formulas now have a code-level lineage object. Budget comes from
`cloud_budget_rows`, signed contract amount from signed/closed
`cloud_contract_ledger` rows, uncontracted direct payment from unlinked leaf
split rows, and pending cost from `cloud_project_cost_overrides` when an
`override_pending_cost` exists. Otherwise pending cost defaults to
`max(budget_amount - incurred_cost, 0)`. Dynamic cost, overrun, remaining
payment, paid/dynamic ratio and area unit metrics are calculated from those
inputs; blank or zero project area returns blank metrics instead of raising.
For subject-view hierarchy rows, missing or zero budget is treated as a zero
budget for L1/L2 overrun and remaining display when dynamic cost exists; L3
leaf rows remain blank for those two columns.
Phase 5 write APIs keep business edits outside presenters. `ProjectProfileService`
writes editable profile fields (`project_type`, `cost_owner`, `latest_progress`,
`area_type` and project info area fields) to `cloud_project_profile`, pending
cost overrides and notes to `cloud_project_cost_overrides`, and appends
`audit_log` plus `sync_queue` entries. `ColumnPreferenceService` persists
show/hide state per user/view. `CustomColumnService` stores view-scoped custom
columns, rejects deletion of fixed columns and soft-deletes user-defined
columns. `ProjectMappingService` implements the mapping editor's data API. In
cloud read-model mode it commits add/remove/restore decisions as typed Business
API mutations, requires the canonical revisioned mapping response, invalidates
the encrypted read-model cache and leaves the local mirror/sync queue untouched.
The local recognition-cache path remains only for explicit local/test service
construction. The PyQt mapping editor builds this service with the active
`FlowRecognitionService`, so “恢复系统自动识别” recalculates affected flow rows
instead of leaving them in a pending placeholder state.
`ProjectInfoPresenter` builds its rows from the same Project master source as
cost summary and shares the first visible fields (`project_number`,
`project_name`, `project_type`, `cost_owner`, `latest_progress`) while keeping
hidden `project_id` as the technical row key. It also exposes the editable
area-type choice in the Project Info grid; the UI displays `建筑面积` / `生活面积`
while `ProjectProfileService` stores normalized `building_area` / `living_area`
keys. Formula fields compute main/ADU/building/living/garage/porch-balcony-deck/
exterior-wall/roof areas from `cloud_project_profile`, with exterior wall and
roof totals now summing main-house plus ADU inputs. The grid supports direct
draft-row project creation, editable plot area and main-house 3F area, and a
`是否展示` dropdown that drives only the cost-summary display gate. Cost summary
uses the normalized `area_type` key to choose `building_area` or `living_area`
for area and unit metric formulas. The Project Info `面积求和` band shows
`主屋+ADU建筑面积求和`, `主屋建筑面积求和`, `ADU建筑面积求和`, then
`生活面积求和` before the main-house and ADU input bands.
Phase 7 adds `services.project_budget_import` for project-level budget imports.
It reads CSV/Excel workbooks offline, scans candidate header rows instead of
assuming row 1, supports manual header-row override and maps aliases for Cost
Code, item, description, quantity, unit, unit price, budget and remark. Cost Code
is normalized as `scope_cost_code` only. Multi-sheet workbooks match each sheet
through the Project resolver; single-project files require a confirmed
`project_id`. Preview results include project matches, column matches,
`header_row_number`, warnings and errors. Successful commits write
`cloud_budget_import_batches` plus `cloud_budget_rows` with an import batch id,
so the same project/scope code can remain traceable across batches rather than
being silently overwritten. Subject-view reconciliation sums all budget rows
that share the same Cost Code instead of taking only the first matching row.
Phase 8 adds `services.analysis_views` as a service-level bridge toward unified
analysis screens. Flow rows can be grouped by cost owner, project type, project
id, `flow_cost_code` or time. Scope cost-code rows use `scope_cost_code` as the
main dimension while preserving flow cost-code details; flow codes that cannot
resolve through the scope code index are returned in an unmatched scope section.
The cloud runtime now materializes vendor resolution and supplier rollup
projections in PostgreSQL and serves supplier, cost-code, fee-category and
metrics analysis through scoped, revisioned API pages. Desktop analysis modes
consume those pages through the encrypted read cache; the legacy local
presenters remain recovery/test references rather than production authority.
The same manifest/revision/content-hash gate also admits the internal
`ai_cost_analysis` authority snapshot used by AI result orchestration. It is
deliberately not a fifteenth visible `ViewMode`: callers must request it through
the shared runtime, and arbitrary internal snapshot keys remain rejected before
cache activation or network-dependent UI publication.
Contract planning rows use linked contract data where available and otherwise
show leaf split amount as uncontracted payment. Supplier rows prefer
`cloud_vendor_mapping` and then `flow_transactions.recognized_vendor_*`.
Fee-category rows classify contract-linked rows as subcontractor cost and use
scope cost-code rules for labor/material/other. Cost metrics reuse
`CostSummaryPresenter`, including Phase 6 area handling and blank metrics for
zero area. The active metrics widget renders 建面单方, 基准单方 and 合同单方 tabs:
建面/基准 rows roll budget columns up with the same hierarchy口径 as dynamic
cost, while 合同单方 is grouped as one row per project + Cost Code. Multiple
contracts on the same project/code are summed, supplier and contract names are
joined with `/`, one contract spanning multiple Cost Codes is split into
separate rows, project names are resolved through 项目信息标准项目名称 (including
short-name aliases to longer parenthetical standard names), duplicate active
contracts with the same canonical business signature are counted once, and the
tab label carries a small dropdown filter for Cost Code + 科目中文描述. Exporting
“当前显示页” from the metrics view uses the active metrics
sub-tab snapshot instead of the main grid.
Phase 9 adds `services.reports` for local report generation. It creates or
reuses report definitions and time versions in `cloud_report_*` tables, then
stores each generation as a new revision (`v1`, `v2`, ...). Snapshots are JSON
payloads containing report metadata, scope, source version info, budget import
batches, cost summary rows, totals, warnings and exceptions. Old snapshots are
read back from `cloud_report_snapshots`, so they remain reproducible after source
data or budgets change. The service now also returns report time-version rows,
revision rows and formatted snapshot sections for the PyQt browser: homepage
summary, project details, revision-to-revision changes, risk/exception rows,
data-source rows and raw JSON. Automatic generation rules are stored on report
definitions so administrators have a visible local configuration surface even
before a background scheduler is enabled.
Phase 10 adds `services.permissions` as a local Supabase Auth/permission
abstraction. It mirrors account requests, profiles, roles and
`user_project_permissions` in SQLite, supports the frozen roles
`super_admin`, `admin`, `special_editor`, `editor` and `guest`, and exposes a
permission-aware action API returning allow/deny plus a human-readable reason.
The service keeps guests blocked until approval, treats approved guests as
read-only by default, lets editors act only on authorized project scopes and
prevents admins from removing super admins or changing protected system
configuration.
Phase 11 adds `services.source_versioning` for local source version metadata and
incremental imports. It records `cloud_source_version_records`,
`cloud_source_row_fingerprints` and `cloud_source_import_versions`, computes
stable row hashes by `record_key`, classifies rows as new/updated/missing
candidate/unchanged, never auto-deletes missing rows, and emits overwrite prompt
payloads when incoming source changes touch cells already marked as user-edited.
Rollback payloads are stored with the import version. Background download is
represented by a mockable adapter that reports session-valid/login-required,
download success/failure and headless-blocked fallback states while redacting
token/cookie/password-like values from messages.
Phase 9A retires `services.source_change_service` and `services.source_sync`: source data is no longer a sync lane. Explicit source import/refresh actions upload files through `business_api /imports/files`, and idle sync ticks must not scan `flow_transactions` to publish source data.
Phase 11.2 adds `services.business_edit_service` as the first shared
`ChangeEnvelope` builder for business edits. `ProjectProfileService.update_field`,
pending-cost override writes, project mapping changes, user column preferences
and custom-column definitions still update the local mirror table first, but
their `sync_queue` payloads now include `_change_envelope` metadata: actor,
action, primary key, patch, base revision, source module and request id. Any
remaining legacy path that calls `SyncQueueDAO.enqueue` without an explicit
envelope receives a conservative inferred envelope at the queue boundary. This is
the migration bridge toward cloud API/outbox writes without changing current UI
behavior.
Phase 11.3 adds local-data rescue for pre-fix clients whose user edits were left
in local SQLite after old sync queue items reached `dead`. Users submit a
project-scoped rescue request from the account menu; the request syncs as
`cloud_rescue_requests` and contains only the package explicitly selected by
that user. Admin approval applies the package to the admin client and creates
normal business queue entries (`project_master`, `project_profile`, `split_row`,
`cost_code_override`, `project_cost_override`) so the accepted recovery follows
the same cloud write path as current edits.
Production `cloud_source_batches` is now read-only fallback for desktop clients:
authenticated users keep `SELECT`, anon/authenticated write grants are revoked,
and service-role/postgres maintenance remains available. Whole-source client
publishing stays disabled; explicit source imports use `cloud_source_rows`.
Phase 12 adds `services.special_modules` for the first service-layer version of
the labor, worker, contract and supplier modules. Labor recognition parses payee,
reason and detail text into atomic labor entries and returns low-confidence
`pending` rows instead of dropping ambiguous text. Worker master rows allow the
same worker name under different `scope_cost_code` values and effective dates,
and labor parsing uses those rows to fill missing trade, rate and
`scope_cost_code` defaults before the UI confirmation step. Labor Project ID
defaults use the same project contract as the rest of the UI: active
`cloud_project_mapping` rows first, then `flow_transactions.recognized_project_*`
cache values, then Project master name matches from `cloud_project_master`.
The resolver only fills labor confirmation rows and does not create a separate
mapping source, so cost summary and analysis views stay consistent. Contract
ledger import performs flexible column matching/preflight, duplicate
contract-no update/skip decisions and writes contracts plus split lines using
`scope_cost_code`. The service also lists ledger rows with project-name joins so
the PyQt ledger browser does not query SQLite ad hoc. Contract ledger detail
rows are user-owned once edited, inserted or deleted: recognition refresh/import
keeps active user-edited lines, keeps deleted user lines as tombstones, and does
not regenerate over those keys. Automatic flow-to-contract attribution requires
both Cost Code and payee/vendor to match. Supplier mapping writes
`cloud_vendor_mapping`, updates `flow_transactions.recognized_vendor_*` cache
columns, appends audit/sync records and mirrors the mapping into the legacy
vendor-alias setting so the current supplier grid refresh can reflect the
confirmed Vendor ID immediately. The same service now provides supplier
maintenance read models: Vendor master rows, raw-payee mappings, flow counts,
leaf split-amount totals, last editor information and unmapped payees.
Phase 13 adds `services.scoped_views` for independent scoped window data access.
It models `cost_owner`, `project_type` and `project_id` scopes, supports both
single-value and multi-value cost-owner/project-type windows, derives the
matching project set from `cloud_project_profile`, and applies that scope to the
existing cost summary presenter and Phase 8 analysis views instead of copying
formula logic. `ScopedWorkbenchDialog` is the non-modal PyQt shell: it exposes
the same major view navigation as the main grid, keeps local filter/sort/hidden
column state per sub-window (persisted through `ColumnPreferenceService` with
`scoped:{scope_type}:{keys}:{mode}` view keys), opens scoped reports and business
modules, routes cost-summary/project-info edits back through the main edit services
so the writes land in the same SQLite/Supabase mirror tables, and uses the same
right-click menu/actions as the main grid (including `RightClickActionService`).
It also produces matching report scopes and checks edit access through the Phase 10
permission service so scoped windows cannot bypass project permissions. UI labels
use **成本经办人** consistently (see `DATA_DICTIONARY.md`).
Phase 14 adds `services.right_click_actions` as the unified service layer for
right-click actions across future grids and scoped windows. `SelectionResolver`
normalizes single cells, multi-cell ranges, Ctrl-selected cells and selected rows
into cells and affected rows carrying `record_key`, `source_key`, `request_no`,
`row_id`, `field_key`, display text and project/url trace metadata. The action
service exposes one registry for translate, download, AI analyze and modify
details. Translation writes cache/results but does not overwrite source cells
unless explicitly requested; download resolves selected rows to URL/record-key
requests and records successful downloads in `downloads_index`; AI payloads carry
trace fields instead of only visible text. Modify-details returns manual audit
history, formula lineage, override default/override values and conflict records.
All actions call the Phase 10 permission service, with local offline use allowed
through the `local` user fallback when Supabase/Auth is not configured.
Phase 15 hardens migrations and release readiness. `Database._ensure_current_schema`
now re-runs idempotent table/column/index creation for current-schema databases
as well as old databases, so missing mirror, audit, conflict, permission, report,
source-version and recognition structures are repaired without dropping data.
Schema version 14 adds safe indexes for source rows, split-row parent lookups,
project profile scope filters, project mappings, source versions, user project
permissions, reports and signed contract lookups. The release tests verify empty
and older DB migration, idempotent re-open, local services without Supabase
configuration, and large synthetic rollups that continue to ignore parent split
rows.
## 5. User-interface display logic
- **Shell**: `costflow/app/main_window.py` builds the toolbar/ribbon, the
  project filter, the data grid and status widgets, then mixes in the
  controllers so each concern stays isolated. The lower-left load status reports
  imported source-row count; the top summary bar reports the current displayed
  flow count after active view/filter scope. The bottom selection statistics
  count visible selected amount cells only; collapsed rows and merged-cell
  covered indexes are excluded from duplicate totals. The pinned footer total is
  rebuilt from the current filtered grid rows on every apply; only row
  construction and expensive footer anchors are cached, so footer totals and the
  subject-view summary bar stay aligned with visible details after startup,
  view switches, filters and edits. In the subject view the summary bar keeps
  flow count and Lark/Ramp counts, but omits flow amount and flow split amount;
  the flow view still shows those two flow amount totals.
- **View modes**: the toolbar switches between project-level views (cost summary
  and project info) and analytical views (supplier, cost code, contract, fee
  category, metrics), each available as a flat table or a matrix where supported.
  Supplier, cost-code, fee-category and metrics selections request their cloud
  analysis projection asynchronously. Live or validated cached rows repaint the
  shared grid; unavailable or invalid projections show an explicit unavailable
  state instead of invoking local flow analysis.
  Metrics jump-to-project dialogs keep project type and cost-owner metadata in
  their selectable project choices so both combo filters remain usable after the
  dialog opens.
- **Cost summary UI**: the `成本汇总` view loads the latest complete immutable
  PostgreSQL project-rollup revision through the session-ready cloud worker. It
  shows progress until row count, revision and content hash validate, then
  atomically publishes the rows into the shared PyQt grid. It shows the planned fixed columns from
  `docs/ui_redesign/UI_ARCHITECTURE.md`, keeps unmatched tokens in a bottom
  unconfirmed section, sorts confirmed Project rows by owner/type/project id,
  and lets users edit project type, cost owner, latest progress, area type,
  pending cost and pending-cost notes through typed `business_api` mutations.
  Missing or invalid projection evidence clears the view; there is no local
  presenter fallback. Confirmed rows now surface their
  mapping status, and the PyQt layer respects
  `ColumnPreferenceService` hidden-column preferences for cost summary columns.
  The grid footer, current-display label, summary cards and export all reuse one
  `CloudFinancialDisplay` derived from the same filtered authoritative rows.
  In PostgreSQL authority mode, incurred and paid totals aggregate the durable
  `business_flow_projection_leaf_rows` leaf projection; the legacy `split_rows`
  table is not a runtime cost-summary authority. The persisted project-rollup
  job derives dynamic cost from eligible authoritative flow leaves plus enabled
  off-process costs rather than from previously captured report snapshots.
  Confirmed project rows are shown only when `show_in_cost_summary` resolves to
  `是` (explicit yes, or the default for projects with a cost owner); the bottom
  unconfirmed section remains available for unmatched source tokens and selection
  statistics.
  The summary menu exposes the planned summary-display filter dialog,
  cost-summary custom-column insertion and a custom-column manager that can
  hide/show, soft-delete and restore cost-summary custom columns while fixed
  columns remain non-deletable. If only an ad-hoc workbook is loaded and no local
  mirror rows exist, the grid falls back to the legacy in-memory presenter so the
  app remains usable; that fallback is explicitly not considered full redesign
  completion.
- **Project info UI**: the `项目信息` view adapts
  `ProjectInfoPresenter` rows into the shared grid. It shows Project master
  display number, Project master name, editable profile fields such as
  type/owner/progress/area type/house type and area inputs, plus formula columns
  for main/ADU/building/living/garage/porch-balcony-deck/exterior-wall/roof
  areas. Edits call
  `ProjectProfileService`, so profile audit and sync queue writes stay in the
  service layer; permission checks run before both UI edit enabling and save.
  The toolbar **新增项目** action appends one editable draft row directly in the
  grid; the row is created with a hidden generated `project_id` after a project
  name is filled, and any entered Project Number is saved only as
  `project_number`. Editing Project Number updates that display column only: it
  does not migrate profile/custom-cell row keys, soft-delete old ids or trigger
  automatic re-recognition. Editing Project Name remains the business-identity
  change path and refreshes recognition-dependent views. The grid includes the
  editable `是否展示` dropdown, editable plot area and main-house 3F fields, hides
  legacy Construction Type / Zone / Occupancy Group columns, and labels the
  visible area summary fields in Chinese.
  The grid now has its own `项目信息列` menu for Project Info custom columns:
  users can insert, edit custom cells, hide/show, soft-delete and restore columns
  scoped to `view_key='project_info'`, independent of cost summary custom
  columns. Project Info hidden-column preferences are persisted through
  `ColumnPreferenceService`, and formula columns carry lineage under their grid
  keys so the right-click details popup can show readable formula sources.
- **Project mapping UI**: the cost-summary Source Project Tokens editor keeps a
  user-preference override for immediate rerouting and refresh, shows mapping
  state/method/confidence/count/amount metadata where available, can filter
  unmatched or low-confidence tokens, previews affected flow rows and commits
  add/remove/restore changes through `ProjectMappingService`. In cloud mode,
  these are typed Business API mutations with a canonical mapping revision and
  affected-source/projection refresh contract; failures remain visible in the
  editor rather than falling back to a local write. Mapping edit entry points
  run the local permission service before opening or saving.
- **Reports UI**: the toolbar exposes `ReportBrowserDialog`, a real PyQt
  weekly/monthly browser. Users can generate weekly or monthly reports for the
  current scope, type a period key, browse time versions, click a time version to
  see its revisions, and select a revision to render homepage summary, project
  details, period changes, risk/exception rows, data-source rows and raw JSON.
  The first tab is the final editable report surface: selecting a revision
  renders the final weekly/monthly report as rich text, users can directly edit
  that visible output, then export the edited result to a Word-compatible `.doc`
  file or to PDF. The same dialog has an automatic generation rule tab for
  enabling a local weekly/monthly rule and setting its run time. The cost-summary
  Weekly Report cell opens this browser already filtered to that project scope.
- **Special module UI**: the `业务模块` toolbar menu remains visible in the main
  workbench and opens PyQt screens for contract ledger, labor analysis, worker
  maintenance and supplier maintenance. The online Lark contract table is labeled
  separately as `在线合同台账` so it is not confused with the local module.
  `ContractLedgerDialog` is the local contract-ledger UI: it exposes the full
  manual field set from the redesign plan, a read-only ledger list backed by
  `ContractLedgerService.list_contracts`, double-click-to-edit, Excel/CSV import
  column matching confirmation, project/vendor confirmation, Cost Code warning
  confirmation and duplicate contract-no update/skip choice before commit. The
  dialog checks `ACTION_EDIT_CONTRACTS`; users without edit permission can still
  browse rows but cannot save or import. `LaborAnalysisDialog` is the local
  labor-analysis UI: it parses current records into a full editable labor table
  with worker/trade/hours/cost/project/date/rate/Cost Code/status/confidence
  columns, highlights pending or low-confidence rows, filters pending and
  low-confidence entries, auto-fills Project ID/project name from the shared
  project mapping and recognition cache, confirms selected or visible rows into
  `cloud_labor_entries`, and refreshes a lower confirmed-records table so the
  user can verify the write. Worker maintenance writes `WorkerMasterService`.
  `SupplierMaintenanceDialog` is the local supplier-maintenance UI: it shows the
  Vendor master list, each vendor's mapped Lark/Ramp raw payee names, mapping
  state/method/confidence, flow count, leaf split-amount total, last update/user
  metadata and an unmapped-payee confirmation area. Saving a mapping calls
  `SupplierMappingService`, refreshes the dialog and refreshes the main grid so
  supplier view and related flow rows pick up the confirmed Vendor mapping.
  Supplier rows display `vendor_number` as the visible Vendor ID, keep hidden
  `vendor_id` as the technical key, and resolve/match vendors by vendor/payee
  name rather than by Vendor Number.
- **Metrics UI**: `MetricsViewWidget` owns the 建面单方 / 基准单方 / 合同单方
  sub-tabs. 建面/基准 keep the budget/dynamic/all column toggles, and 合同单方
  uses a compact dropdown triangle on the tab label for Cost Code + 科目中文描述
  filtering. The old visible “指标：单价” toggle is removed. Exporting the current
  visible page from 指标分析 snapshots the active sub-tab only.
- **Grid**: `views/grid.py` provides grouped headers, column visibility,
  copy/paste, sorting and inline editing; `views/grid_columns.py` defines the
  column groups/spans. Clicking a column header opens `ExcelHeaderMenu` for
  per-column sort and filter; active header filters/sorts are highlighted on the
  grouped header and summarized in the grid bar (`筛选` / `排序` labels). The
  English i18n label table is expected to cover all visible grid group/column
  labels, including the contract preview/download link columns.
- **Filter / sort channel (main grid)**: the grid bar shows live filter and sort
  summaries, a **查看筛选** dialog listing project/combo/source/header/summary-display
  conditions, **清空筛选** (clears combo/header/summary-display while keeping the
  mandatory project filter) and **清空排序**. Header filter/sort state persists
  per view mode in `user_prefs.active_filters`.
- **Filter / sort channel (scoped workbench)**: each `ScopedWorkbenchDialog` keeps
  independent text search, Excel-style header sort/filter (via the same
  `ExcelHeaderMenu`), filter/sort status labels, **查看筛选**, **清空筛选** and
  **清空排序** controls per scope/mode.
- **Dialogs/widgets**: search, column filter/mapping, AI settings, cloud login,
  startup prompt, import help and the embedded table viewer live under
  `costflow/views` and `costflow/views/app_widgets.py`. User/admin management,
  account requests, online sessions, conflict inbox and dead-queue dialogs use
  structured `costflow/i18n_strings.py` keys for all visible chrome, table
  headers, prompts and status text so Chinese and English modes render the same
  operational state instead of falling back to raw key names.
- **Right-click action entry point**: `views/grid_context_menu.py` builds the
  standard menu (修改详情 / 翻译 / 下载 / AI at the top, then clipboard utilities,
  then view-specific extras). `GridInteractionMixin` resolves multi-cell
  selections through `SelectionResolver`, dispatches service actions through
  `RightClickActionService`, and is shared by the main grid and scoped
  workbench. The modify-details popup formats formula lineage, participating
  split/budget/contract/override IDs, warnings, audit history and conflict
  counts into a readable PyQt message.
- **Branding**: the window icon comes from the bundled asset
  `costflow/assets/logo.png` via `paths.asset_path`.
- **Plan acceptance UI**: the main toolbar exposes **计划验收**, opening
  `PlanAcceptanceDialog` (non-modal). `PlanAcceptanceService.evaluate(MainWindow)`
  runs live probes against toolbar buttons, dialog classes, opener methods and
  known service-only modules (`ProjectBudgetImportService`, `SourceVersionService`,
  permission admin, field-catalog browser, etc.). Each row shows category, plan
  reference, tri-state status (**已有 UI 且可操作** / **仅 Service 未接 UI** /
  **未实现**), and evidence text. Users can filter by status/category, refresh
  after wiring changes, copy the full checklist to the clipboard, and use
  **打开相关界面** to dispatch existing toolbar actions for `ui_ready` rows.
  Only PyQt-visible operable features count as complete; service/repository/test
  alone do not. The static priority list below remains narrative context; treat
  the acceptance dialog as the live source of truth for completion status.
### UI Gap Checklist
- Priority 1 — Cost summary: main PyQt grid now consumes redesign service rows
  when local mirror data exists, exposes editable profile/pending-cost fields,
  custom-column insertion, custom-cell writes, custom-column hide/delete/restore,
  service-backed column hidden preferences, confirmed-row mapping status,
  permission-aware edit disabling, planned owner/type/project display filtering,
  default owner/type/project-id sorting, double-click project drilldown, project
  weekly-report entry and readable formula/audit detail popups. Remaining gaps
  are richer dropdown option editors, richer saved personal-view management and
  full permission-aware row invisibility at the query layer for non-super-admin
  users.
- Priority 2 — Project info table: connected to the main PyQt grid as
  `项目信息`, including editable profile fields, area-type dropdown, area inputs,
  formula columns, Project Info scoped custom-column insertion/cell editing/
  hide/delete/restore, service-backed column hidden preferences, permission-aware
  edit visibility and readable formula-lineage detail popups. Remaining gaps are
  richer saved personal-view management and full permission-aware row invisibility
  at the query layer for non-super-admin users.
- Priority 3 — Project mapping and project filter summary display: the active
  cost-summary grid has the planned PyQt summary-display filter dialog with
  cost-owner, project-type and project multi-select lists, one-click clear and
  per-user saved state. The mapping column opens the same project-recognition
  editor from double-click and right-click; it shows mapping metadata,
  unmatched/low-confidence filters, affected-flow preview, restore automatic
  recognition and `ProjectMappingService` persistence with recognition-cache and
  audit writes. Remaining gaps are richer named personal-view management and
  denser in-editor audit timeline display; the underlying right-click detail
  popup can show audit summaries, but the mapping editor itself still focuses on
  current mappings and affected rows.
- Priority 4 — Reports and cost weekly report: the PyQt report browser now lists
  scoped weekly/monthly time versions, shows revisions for the selected time
  version, generates global/project/cost-owner/project-type weekly or monthly
  reports, renders snapshot sections for homepage summary, project details,
  period changes, risks/exceptions and data sources, provides an editable final
  report page, exports the edited output to Word-compatible `.doc` and PDF
  files, stores automatic generation rule settings, and opens from the
  cost-summary Weekly Report cell in project scope. Remaining gaps are a real
  background scheduler, approval flow and richer cross-period comparison beyond
  revision-to-revision summary deltas.
- Priority 5 — Contract ledger, labor analysis, worker maintenance and supplier
  maintenance: all four modules now have PyQt entries. The local contract ledger
  is visible from `业务模块`, supports full-field manual entry, ledger browsing,
  import column matching confirmation, project/vendor confirmation, Cost Code
  warning confirmation, duplicate update/skip handling and permission-aware
  save/import controls. Labor analysis now has a full editable confirmation
  dialog with pending/low-confidence filters, selected-row confirmation,
  worker-master default completion, shared Project ID auto-fill and
  confirmed-entry browsing. Worker master rows are maintainable. Supplier
  maintenance now has a complete workbench that displays Vendor master rows,
  mapped raw payee names, unmapped payees and mapping statistics, and saves
  mappings through the service layer so `vendor_mapping`, recognition cache,
  audit, sync queue and the active supplier view stay aligned. Remaining gaps are
  supplier merge/undo flows and richer in-dialog audit timelines.
- Priority 6 — Independent scoped windows and unified right-click / filter /
  sort channel: cost-summary project-name double-click opens a non-modal
  single-project workbench; the summary menu opens single or multiple
  cost-owner/project-type workbenches. Each scoped workbench has main-view
  navigation for cost summary, project info, flow, cost-code, contract, supplier,
  metrics and fee-category views; applies the scope before rendering; keeps
  independent text filtering, Excel-style header sort/filter, readable filter/sort
  status labels, one-click clear and hidden-column state (persisted per scope/mode
  via `ColumnPreferenceService`); exposes report and business-module buttons;
  routes editable cost-summary/project-info cells through the same services as
  the main grid; and reuses the same standard PyQt right-click menu built by
  `grid_context_menu.py` plus `RightClickActionService`. The main grid bar now
  exposes the same filter/sort summary channel (status labels, view dialog,
  clear buttons) alongside the existing header menu and multi-level sort label.
  Remaining gaps are named personal-view save/load presets for filter/sort
  combinations and moving every legacy split-tree menu action to service
  execution.
The **计划验收** dialog also tracks cross-cutting gaps not repeated above:
redesign project-level budget import UI (§9), source-version browser/rollback UI
(§24), full permissions/user-approval admin UI (§21), aggregated §11.1 global
menus, field-catalog browser, query-layer permission row hiding, named personal
view presets, and a real report background scheduler.
## 6. Folder & file layout
The repository follows a clean, code/inputs/runtime/docs separation:
```
CostFlow/
  business_api/        # server-side business write API for full-cloud migration
  costflow/            # application package (CODE ONLY)
    assets/            # bundled static assets (logo.png)
    app/               # shell: bootstrap, main_window, legacy_adapter
      controllers/     # MainWindow controller mixins (one concern each)
    integrations/      # Playwright browser workers (Lark / Ramp / download)
    workers/           # background QThread workers
    services/          # DB cache, AI, translate, cloud, local save, ...
    views/             # PyQt widgets, dialogs, grid, presenter
    *.py               # domain/foundation modules (loader, schema, paths, ...)
    __main__.py        # `python -m costflow`
  tests/               # pytest suite (+ shared conftest fixtures)
  scripts/             # check.ps1, gen_docs.py, audit_code.py
  docs/                # documentation
    DEVELOPMENT.md     # THIS FILE (the full development document)
    SYMBOLS.md         # auto-generated class/function/method index
  inputs/              # user-supplied reference/manual files (gitignored)
    Master Data in Speed Sage.xlsx, Explanation of Scope 中英文.xlsx, optional Lark&Ramp_total workbook, ...
  data/                # generated runtime data (gitignored)
    costflow.db, chrome_profile/, logs/, downloads/, backups/, state/
  AGENTS.md            # cross-AI workflow contract
  CostFlow.py          # thin launcher (python CostFlow.py)
  pyproject.toml  requirements*.txt  README.md  .gitignore
```
Why this split: code is reviewable in `costflow/`; the user's data
(`inputs/`) and machine-generated artifacts (`data/`) are never committed and
never mixed with source; documentation and tooling have dedicated homes.
## 7. Path resolution rules
All filesystem locations are resolved through `costflow/paths.py` — never
hard-code `os.path.join(script_dir, "...")` in feature code.
- `resolve_script_dir()` / `project_root()` — the app root anchor.
- `inputs_dir(root)` — `<root>/inputs` (created on demand).
- `input_path(name, root)` — an input file, preferring `inputs/` but falling
  back to a legacy copy directly under the root, so upgrading users keep working.
- `workbook_path()`, `master_data_path()`, `scope_path()` — named input files.
- `data_dir(root)` and `logs_dir/downloads_dir/backups_dir/state_dir/chrome_profile_dir`
  — generated runtime data under `<root>/data` (created on demand).
- `db_path()` — `data/costflow.db`.
- `asset_path(name)` — a bundled asset under `costflow/assets`.
On-disk names that are NOT renamed for compatibility were intentionally aligned
to `costflow` in this revision: the database is `costflow.db` and the keyring
services are `costflow.ai` / `costflow.translation` / `costflow.feishu`.
## 7.5 Domain model reference
Condensed reference for the core data shapes. Full DDL lives in
[`SUPABASE_SCHEMA.md`](ui_redesign/SUPABASE_SCHEMA.md); physical SQLite DAOs in
[`costflow/db.py`](../costflow/db.py).
### Record and stable IDs
- **`Record`** ([`schema.py`](../costflow/schema.py)): in-memory row keyed by
  `schema.COLUMN_KEYS`. For SQLite loads, stable `record_id` uses
  `flow_transactions.source_row`.
- **Cell overrides:** `is_user_modified=1` is the business marker for an
  artificial/manual override. It is no longer the sync dirty flag. Local edits
  set `sync_dirty=1`; successful push clears it and stores `server_updated_at`.
  Pull applies the current cloud value to the display layer, logs any different
  local dirty value as a conflict draft, and keeps `is_user_modified=1` when the
  cloud value itself represents a manual override.
### flow_transactions column groups
| Group | Columns |
| --- | --- |
| Business | `flow_type`, `request_no`, `status`, `desc_project`, attachment fields, `desc_*`, `sw_*`, `amount`, split amounts, door numbers, addresses, `split_row_type`, `split_basis`, `remark` |
| Recognition cache | `recognized_project_*`, `recognized_vendor_*` (id, name, state, method, score) |
| Sync / provenance | `record_key`, `source_key`, `source_artifact_path`, `source_sheet`, `source_row`, `source_record_id`, `imported_at`, `updated_at`, `raw_json` |
`flow_transactions` is always local; it is **not** fully synced to Supabase
(per redesign source-versioning policy).
### split_rows tree
- Hierarchical **一级 / 二级 / 三级** rows produced by `SplitEngine`.
- **Rollups use leaf `split_amount` only** — parent rows are skipped when another
  row references them as `parent_row_id`.
- **`record_key`** (v15+): stable key for cache invalidation after ingest;
  v16 remaps legacy sequential `record_id` values to `source_row`.
### cloud_* mirror map (design name → SQLite → primary service)
| Supabase / design table | Local SQLite | Primary module |
| --- | --- | --- |
| `project_master`, `vendor_master` | `cloud_project_master`, `cloud_vendor_master` | `master_data_sync.py` |
| `project_profile`, `project_mapping`, `vendor_mapping` | `cloud_project_profile`, `cloud_project_mapping`, `cloud_vendor_mapping` | `project_views.py`, `special_modules.py` |
| `budget_import_batches`, `budget_rows` | `cloud_budget_import_batches`, `cloud_budget_rows` | `project_budget_import.py` |
| `project_cost_overrides`, custom columns / prefs | `cloud_project_cost_overrides`, `cloud_custom_*`, `cloud_user_column_preferences` | `project_views.py` |
| `report_*` | `cloud_report_definitions`, `cloud_report_versions`, … | `reports.py` |
| `source_version_*` | `cloud_source_version_records`, fingerprints, import versions | `source_versioning.py` |
| `contract_ledger` (+ lines) | `cloud_contract_ledger`, `cloud_contract_ledger_lines` | `special_modules.py` |
| `labor_*`, `worker_master` | `cloud_labor_*`, `cloud_worker_master` | `special_modules.py` |
| Auth / permissions | `cloud_profiles`, `cloud_user_roles`, `cloud_user_project_permissions`, `cloud_account_requests` | `permissions.py` |
| Audit / sync | `audit_log`, `conflict_log`, `sync_queue` | all write services via `db.py` |
### Shared field dictionary
[`field_catalog.FIELD_CATALOG`](../costflow/field_catalog.py) registers frozen
prefixes from [`DATA_DICTIONARY.md`](ui_redesign/DATA_DICTIONARY.md). Critical
distinction: **`scope_cost_code`** (canonical category) vs **`flow_cost_code`**
(source flow trace). Grid bridge: `views/grid_columns.standard_field_key_for_grid_key`.
## 7.6 Redesign phase map
Maps [`IMPLEMENTATION_PHASES.md`](ui_redesign/IMPLEMENTATION_PHASES.md) to code
and tests. **Note:** inline comments such as “Phase 18 AI settings” in older
modules refer to a **pre-redesign v2 plan**, not this phase list.
| Phase | Design doc(s) | Primary code | Primary tests |
| --- | --- | --- | --- |
| 0 | All `ui_redesign/*.md` | — | — |
| 1 | `SUPABASE_SCHEMA.md` | `db.py` | `test_db.py` |
| 2 | `DATA_DICTIONARY.md` | `field_catalog.py`, `grid_columns.py` | `test_field_catalog.py` |
| 3 | `DATA_DICTIONARY.md`, `SUPABASE_SCHEMA.md` | `master_data_sync.py`, `project_map.py` | `test_master_data_sync.py` |
| 4–6 | `FORMULAS_AND_LINEAGE.md`, `UI_ARCHITECTURE.md` | `services/project_views.py`, presenters, editing | `test_project_views.py`, smoke |
| 7 | `DATA_DICTIONARY.md`, `UI_ARCHITECTURE.md` | `project_budget_import.py` | `test_redesign_phase_7_8_9.py` |
| 8 | `FORMULAS_AND_LINEAGE.md`, `UI_ARCHITECTURE.md` | `analysis_views.py` | `test_redesign_phase_7_8_9.py` |
| 9 | `REPORTS.md` | `reports.py`, `report_browser.py` | `test_redesign_phase_7_8_9.py`, smoke |
| 10 | `PERMISSIONS.md` | `permissions.py` | `test_redesign_phase_10_13.py` |
| 11 | `SOURCE_VERSIONING.md`, `HEADLESS_BROWSER_REFRESH.md` | `source_versioning.py`, `source_ingestion.py` | `test_redesign_phase_10_13.py`, `test_source_ingestion.py` |
| 12 | `SPECIAL_MODULES.md` | `special_modules.py`, labor/contract/supplier dialogs | `test_redesign_phase_10_13.py`, smoke |
| 13 | `UI_ARCHITECTURE.md`, `PERMISSIONS.md` | `scoped_views.py`, `scoped_workbench_dialog.py` | `test_redesign_phase_10_13.py`, smoke |
| 14 | `UI_ARCHITECTURE.md`, `SPECIAL_MODULES.md` | `right_click_actions.py`, `grid_context_menu.py`, `grid_interaction.py` | `test_redesign_phase_14_15.py`, `test_grid_context_menu.py` |
| 15 | Release hardening | `db.py` idempotent schema repair | `test_redesign_phase_14_15.py` |
Live UI completion status: toolbar **计划验收** → `PlanAcceptanceService` (see §5).
**Item 1C — 拆分逻辑重做 (ongoing, outside the numbered phases above):** the
financial-core split rewrite — globally-unique `record_id` hash, L1-authoritative
二级行 project names, per-project 工天-based amounts (8h/workday, average+red-flag
fallback), 3-class 拆分依据, and whole-record protection of manual edits — lives in
`split_engine.py`, `amount_classifier.py`, `services/split_cache.py` and
`views/presenter.py`. See §4 step 6 for the current logic. Tests:
`test_split_engine.py`, `test_amount_classifier.py`, `test_split_cache.py`,
`test_db.py`. **Pending:** 1C-2 per-split-row recognition (识别项目名称/识别收款单位
columns + ambiguous highlight + admin-only edit).
## 8. Project structure (auto-generated)
The block below is produced by `scripts/gen_docs.py` (run it after any code
change). It lists every cluster, module, and the class/function/method counts.
<!-- BEGIN AUTOGEN: structure -->

_Auto-generated by `scripts/gen_docs.py`. Do not edit this block by hand; re-run the script after code changes._

### Totals

| Metric | Count |
| --- | --- |
| Clusters (top-level areas) | 8 |
| Packages (dirs with `__init__.py`) | 11 |
| Modules (`.py` files) | 260 |
| Classes | 508 |
| Module-level functions | 1486 |
| Methods (functions inside classes) | 3197 |

### Cluster: `costflow (root)`

_Foundation / domain modules (package root)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/__init__.py` | 0 | 0 | 0 | Lark Downloader Pro v2 package. |
| `costflow/__main__.py` | 0 | 0 | 0 | Enable ``python -m costflow`` as an alternative to ``python CostFlow.py``. |
| `costflow/about_content.py` | 0 | 2 | 0 | 「软件信息」窗口的中英文内容(单一来源)。 |
| `costflow/amount_classifier.py` | 1 | 24 | 1 | Classify a payment row's amount split (item 1.⑭). |
| `costflow/constants.py` | 0 | 0 | 0 | Pure-data constants shared across the app. |
| `costflow/contract_engine.py` | 3 | 0 | 15 | Contract bookkeeping for the 科目视角 contract columns (Phase 5). |
| `costflow/cost_code.py` | 2 | 5 | 8 | Loader and resolver for ``Explanation of Scope 中英文.xlsx``. |
| `costflow/cost_logic.py` | 1 | 10 | 0 | Shared cost-calculation rules for analysis views. |
| `costflow/cost_rollup.py` | 1 | 16 | 0 | Shared cost rollup helpers for all v2 grid views. |
| `costflow/db.py` | 32 | 5 | 275 | Local SQLite store for all user-writable state. |
| `costflow/dynamic_cost.py` | 0 | 6 | 0 | 「是否计入动态」(include-in-dynamic) 规则 —— 唯一口径, 供成本汇总/供应商求和与列展示共用。 |
| `costflow/feature_map.py` | 1 | 1 | 1 | Canonical feature map for architecture refactors and handoff work. |
| `costflow/field_catalog.py` | 2 | 6 | 0 | Shared field catalog for the CostFlow UI/data redesign. |
| `costflow/filter_terms.py` | 0 | 4 | 0 | Shared parsing for user-entered filter terms. |
| `costflow/i18n_strings.py` | 0 | 2 | 0 | 界面词条表(大改造III req#4, E 批) —— ``key → {"zh", "en"}``。 |
| `costflow/loader.py` | 1 | 10 | 0 | Load ``Lark&Ramp_total`` into in-memory ``Record`` objects. |
| `costflow/locks.py` | 0 | 0 | 0 | Process-wide locks shared by the browser-automation / Excel-write workers. |
| `costflow/master_data_sync.py` | 5 | 14 | 8 | Master-data mirror sync and flow recognition cache services. |
| `costflow/paths.py` | 0 | 24 | 0 | Application-root path resolution and the standard project folders. |
| `costflow/project_map.py` | 10 | 25 | 26 | Project sheet loader + fuzzy address-to-Name resolver. |
| `costflow/schema.py` | 1 | 15 | 7 | Canonical physical schema for ``Lark&Ramp_total``. |
| `costflow/split_engine.py` | 6 | 3 | 63 | Hierarchical 一级 / 二级 / 三级 row engine (item 1, bullets ①–⑭). |
| `costflow/text_utils.py` | 0 | 16 | 0 | Pure text / record parsing helpers. |
| `costflow/ui_colors.py` | 1 | 0 | 0 | CostFlow 单元格「颜色设计语言」——全应用唯一颜色来源 + 图例。 |
| `costflow/unit_loader.py` | 0 | 1 | 0 | Unit dropdown loader (Phase 6.4). |

### Cluster: `costflow/app`

_Application shell: window wiring, bootstrap, legacy adapter._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/app/__init__.py` | 0 | 0 | 0 | Application-layer helpers used while ``CostFlow.py`` remains the entry point. |
| `costflow/app/bootstrap.py` | 0 | 2 | 0 | Dependency bootstrap for the CostFlow desktop app. |
| `costflow/app/legacy_adapter.py` | 0 | 6 | 0 | Compatibility bridge from v2 ``Record`` objects to legacy dict rows. |
| `costflow/app/main_window.py` | 1 | 4 | 186 | CostFlow desktop application window and entry point. |

### Cluster: `costflow/app/controllers`

_MainWindow controller mixins (one responsibility each)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/app/controllers/__init__.py` | 0 | 0 | 0 | Application controllers extracted from the CostFlow main window. |
| `costflow/app/controllers/analysis.py` | 1 | 0 | 159 | Summary views, data imports, AI analysis and translation for the main window. |
| `costflow/app/controllers/cloud_authority.py` | 1 | 12 | 58 | Main-window orchestration for fail-closed cloud business authority. |
| `costflow/app/controllers/download_controller.py` | 1 | 2 | 39 | Download workflow and row bridge for the main window. |
| `costflow/app/controllers/editing.py` | 6 | 0 | 81 | Cell-editing, split-row, contract and undo behavior for the main window. |
| `costflow/app/controllers/filtering.py` | 1 | 0 | 45 | Filtering, header-state and search behavior for the CostFlow main window. |
| `costflow/app/controllers/grid_controller.py` | 1 | 0 | 126 | Grid rendering, matrix mode and column-state behavior for the main window. |
| `costflow/app/controllers/grid_interaction.py` | 1 | 0 | 17 | Unified grid context menu, sort/filter channel wiring for MainWindow. |
| `costflow/app/controllers/navigation.py` | 1 | 0 | 30 | 导航控制器（大改造 Part1 Phase3 起）。 |
| `costflow/app/controllers/persistence.py` | 1 | 0 | 24 | Persistence, cache and local-save behavior for the CostFlow main window. |
| `costflow/app/controllers/project_resolution.py` | 1 | 0 | 15 | Project- and vendor-resolution behavior for the CostFlow main window. |
| `costflow/app/controllers/refresh.py` | 1 | 3 | 34 | Lark / Ramp data-refresh orchestration for the main window. |
| `costflow/app/controllers/source_data.py` | 3 | 0 | 8 | Controller seam for read-only cloud source-data inspection. |
| `costflow/app/controllers/workbook.py` | 1 | 0 | 30 | Workbook loading and v2-state initialization for the main window. |

### Cluster: `costflow/integrations`

_Browser-automation workers (Lark / Ramp / downloads)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/integrations/__init__.py` | 0 | 0 | 0 | Browser-automation / external-service integration workers. |
| `costflow/integrations/download.py` | 1 | 1 | 28 | Attachment/document download worker (Playwright). |
| `costflow/integrations/lark_refresh.py` | 6 | 0 | 45 | Lark bitable export workers (Speed Lark / Payment Lark). |
| `costflow/integrations/legacy_lark_ramp_transformer.py` | 0 | 9 | 0 |  |
| `costflow/integrations/ramp_canonical.py` | 2 | 11 | 3 | Header-driven canonical Ramp row parsing and multiset identity. |
| `costflow/integrations/ramp_refresh.py` | 1 | 0 | 72 | Ramp transactions export worker. |
| `costflow/integrations/source_ingestion.py` | 1 | 36 | 1 | Prepare source artifacts for cloud import. |

### Cluster: `costflow/workers`

_Background QThread workers (load / split / AI / translate / recalc)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/workers/__init__.py` | 0 | 0 | 0 | Thin Qt worker wrappers used by the CostFlow application shell. |
| `costflow/workers/ai_cost_worker.py` | 2 | 0 | 5 | 「AI 分析此流程造价」后台 worker(owner 大改造III, P4·2026-06-25)。 |
| `costflow/workers/business_api_read_worker.py` | 4 | 0 | 13 | Generation-guarded background reads for Business API models. |
| `costflow/workers/business_api_source_import_worker.py` | 2 | 0 | 11 | Qt worker for an explicit Business API source-import lifecycle. |
| `costflow/workers/cloud_ai_result_worker.py` | 1 | 0 | 3 | Qt worker for cloud-authoritative AI result lifecycle operations. |
| `costflow/workers/cloud_runtime_worker.py` | 4 | 1 | 12 | Cancelable Qt workers for authoritative cloud snapshots, mutations and jobs. |
| `costflow/workers/cloud_session.py` | 1 | 0 | 2 | Background login/session registration worker for the cloud gate. |
| `costflow/workers/grid_build_worker.py` | 1 | 0 | 4 | 网格行后台构建 worker(卡顿根治 P1·异步)。 |
| `costflow/workers/import_worker.py` | 0 | 0 | 0 | Retired Phase 9 data-source import worker module. |
| `costflow/workers/recalc_worker.py` | 0 | 0 | 0 | Retired workbook recalculation worker module. |
| `costflow/workers/source_data_read_worker.py` | 1 | 0 | 3 | Cancellable off-UI-thread source-data reads. |
| `costflow/workers/split_worker.py` | 1 | 0 | 4 | Bulk auto-split + cache-persist worker for the v2 pipeline. |
| `costflow/workers/translate_worker.py` | 1 | 0 | 4 | Cell translation worker (runs the network call with a hard timeout). |

### Cluster: `costflow/services`

_Service layer (DB cache, AI, translation, cloud, local save, ...)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/services/__init__.py` | 0 | 0 | 0 |  |
| `costflow/services/ai.py` | 0 | 3 | 0 | HTTP 工具层：国内 AI/翻译 API 直连 + 本地回环绕代理的 JSON POST。 |
| `costflow/services/ai_cost_analysis.py` | 1 | 19 | 0 | 云端 AI 造价分析 —— 后端纯逻辑(owner 大改造III, 2026-06-24; 金额口径返工 2026-06-25)。 |
| `costflow/services/ai_cost_log.py` | 0 | 3 | 0 | AI 造价分析诊断日志(owner 真机报障·2026-06-26)。 |
| `costflow/services/analysis_views.py` | 3 | 7 | 15 | Unified analysis presenters for the UI redesign. |
| `costflow/services/audit_sync.py` | 1 | 1 | 5 | 审计账上云 (审计重做 Step2) —— 让各台机器**汇总全员**的改动记录(含单元格历史)。 |
| `costflow/services/browser_runtime.py` | 0 | 4 | 0 | Playwright 浏览器内核解析 —— 让 Lark/Ramp 抓取在「打包件没带 chromium」时也能跑。 |
| `costflow/services/budget_import.py` | 1 | 11 | 0 | Strict Budget CSV/Excel import. |
| `costflow/services/budget_recognition.py` | 1 | 23 | 2 | Dictionary-based Cost Code recognition for project-budget rows (Feature 2). |
| `costflow/services/business_api_client.py` | 7 | 7 | 38 | Desktop client for the CostFlow business API. |
| `costflow/services/business_api_master_mutations.py` | 11 | 3 | 78 | Desktop adapters for business-api-backed master-data mutations. |
| `costflow/services/business_api_read_cache.py` | 6 | 4 | 20 | Encrypted, independent cache for Business API read-model payloads. |
| `costflow/services/business_api_read_models.py` | 7 | 69 | 0 | Desktop-side helpers for business API read-model adoption. |
| `costflow/services/business_api_reports.py` | 3 | 9 | 0 | Desktop helpers for storing generated reports in the business API. |
| `costflow/services/business_api_source_imports.py` | 4 | 1 | 15 | Desktop adapters for business-api-backed source file imports. |
| `costflow/services/business_edit_service.py` | 1 | 4 | 3 | Cloud-ready envelopes for explicit business edits. |
| `costflow/services/cache.py` | 2 | 0 | 21 | Auto-cache service (item 14). |
| `costflow/services/cache_coordinator.py` | 3 | 6 | 10 | Unified presenter / view cache with revision-based invalidation. |
| `costflow/services/cert_installer.py` | 0 | 3 | 0 | 自签代码签名 CA 检测 + 安装到用户机信任库. |
| `costflow/services/cloud.py` | 5 | 7 | 81 | Supabase cloud sync + auth (item 13). |
| `costflow/services/cloud_ai.py` | 6 | 8 | 19 | 客户端 → AI 网关 调用层(大改造III F·req1/5)。 |
| `costflow/services/cloud_ai_result_authority.py` | 3 | 14 | 8 | Cloud-authoritative persistence for shared AI cost-analysis results. |
| `costflow/services/cloud_diagnostics.py` | 0 | 29 | 0 | Best-effort cloud diagnostics for the Phase 9 business API client. |
| `costflow/services/cloud_financial_display.py` | 2 | 16 | 0 | Pure binding from one verified cloud snapshot to every financial surface. |
| `costflow/services/cloud_migration_bundle_verify.py` | 2 | 7 | 1 | Verify cloud-migration export bundle integrity from its manifest. |
| `costflow/services/cloud_migration_compare.py` | 3 | 5 | 1 | Compare full-cloud migration export bundles for cutover review. |
| `costflow/services/cloud_migration_cutover_evidence.py` | 2 | 6 | 1 | Compose full-cloud cutover evidence from readiness and bundle artifacts. |
| `costflow/services/cloud_migration_cutover_packet.py` | 1 | 3 | 1 | Build a final full-cloud cutover packet from repo artifacts plus operator evidence. |
| `costflow/services/cloud_migration_export.py` | 2 | 5 | 1 | One-time SQLite export bundle for full-cloud migration. |
| `costflow/services/cloud_migration_readiness.py` | 4 | 16 | 2 | Cloud-migration readiness diagnostics for the local SQLite cache. |
| `costflow/services/cloud_runtime.py` | 19 | 22 | 54 | Single cloud-authority runtime used by every desktop business view. |
| `costflow/services/cloud_view_authority.py` | 3 | 6 | 8 | Fail-closed desktop authority state for the fourteen business views. |
| `costflow/services/conflict_resolution.py` | 0 | 5 | 0 | Explicit conflict resolution actions for cloud-authoritative sync. |
| `costflow/services/construction_glossary.py` | 0 | 4 | 0 | 造价/建筑 中英术语词表(大改造III F·本地翻译) —— 给 Hy-MT2 本地翻译"钉死"专业词。 |
| `costflow/services/contract_index.py` | 2 | 8 | 4 | 合同口径(owner 2026-06-20): 合同台账 → 识别索引(叶子码 + 识别收款单位 + 承诺额)。纯函数, 无 Qt。 |
| `costflow/services/contract_ledger_import.py` | 0 | 13 | 0 | 合同台账导入(owner #1): 识别 sheet 的表头行 + 列 → 解析合同头行。 |
| `costflow/services/contract_ledger_split.py` | 1 | 4 | 0 | 合同台账两层嵌套拆分（动态成本大改造 II, R1）— 纯函数, 无 Qt / 无 DB。 |
| `costflow/services/contract_matching.py` | 3 | 6 | 1 | 动态成本大改造 M4: 合同匹配引擎（纯函数, 无 Qt / 无 DB）。 |
| `costflow/services/correctness_oracle.py` | 2 | 7 | 1 | 正确性裁判 (correctness oracle) —— 卡顿提速的「分毫不差」守门人。 |
| `costflow/services/cost_code_override_service.py` | 1 | 1 | 10 | owner 2026-06-24 大改造: 科目码级覆盖三态切换服务。 |
| `costflow/services/cost_code_utils.py` | 0 | 2 | 0 | Shared helpers for importing and validating cost-code shaped values. |
| `costflow/services/cost_report_charts.py` | 0 | 11 | 0 | 成本报告图表渲染 —— 大改造III D-M2c。 |
| `costflow/services/cost_report_data.py` | 0 | 18 | 0 | 成本报告聚合数据层 —— 大改造III D-M2b。 |
| `costflow/services/cost_report_html.py` | 0 | 26 | 0 | 成本报告 HTML 渲染 —— 大改造III D。 |
| `costflow/services/cost_snapshot.py` | 0 | 7 | 0 | 成本拍照(snapshot)装配 —— 大改造III D-M1a。 |
| `costflow/services/doc_intelligence/__init__.py` | 0 | 0 | 0 | 文档智能 —— 纯函数件(大改造III F; 2026-06-24 瘦身)。 |
| `costflow/services/doc_intelligence/ai_cost_match.py` | 0 | 8 | 0 | 文档智能 —— AI 按「科目释义」逐行配 Cost Code(owner 2026-06-18 拍板)。 |
| `costflow/services/doc_intelligence/dispatch.py` | 1 | 2 | 0 | 文档智能 —— 三类分流(大改造III F, owner 流水线图)。 |
| `costflow/services/doc_intelligence/extract.py` | 1 | 8 | 0 | 文档智能 —— 文字抽取纯函数(大改造III F; 2026-06-24 瘦身)。 |
| `costflow/services/doc_intelligence/schema.py` | 4 | 5 | 0 | 文档智能 —— 统一结构化 schema + **代码做算术**校验(大改造III F)。 |
| `costflow/services/doc_intelligence/vision_eye.py` | 1 | 4 | 3 | 云视觉"眼睛"(大改造III F·req1; 2026-06-24 瘦身)。 |
| `costflow/services/error_guard.py` | 1 | 7 | 1 | Global exception guard for the PyQt application. |
| `costflow/services/excel_safe_read.py` | 0 | 6 | 0 | 健壮的 xlsx 读取(修复批·条3) —— openpyxl.load_workbook 的容错封装。 |
| `costflow/services/excel_workbook_export.py` | 4 | 5 | 0 | 所见即所得带样式工作簿导出 (大改造III B2a)。 |
| `costflow/services/filter_synonyms.py` | 0 | 8 | 0 | 中→英筛选同义词（动态成本大改造 II, 需求 R14）。 |
| `costflow/services/flow_identity.py` | 2 | 11 | 0 | R1 流程身份迁移(重导取数正确性·缺口A·owner D7) —— 无单号流程改金额/详情致"指纹身份"变时, 别丢用户手改。 |
| `costflow/services/formula_engine.py` | 2 | 8 | 0 | Lightweight Excel-style formula evaluator for the 预算栏 (Phase 6.3). |
| `costflow/services/full_cloud_cutover.py` | 6 | 13 | 1 | Fail-closed planning for the one-time local-to-cloud authority cutover. |
| `costflow/services/full_cloud_cutover_apply.py` | 6 | 16 | 6 | Fail-closed planning and parity checks for the 2.2.2 authority cutover. |
| `costflow/services/grid_clipboard.py` | 1 | 1 | 0 | Span-aware clipboard serialization for the dynamic grid. |
| `costflow/services/grid_filter_sort.py` | 0 | 6 | 0 | Pure header filter/sort helpers shared by main and scoped grids. |
| `costflow/services/i18n.py` | 1 | 16 | 18 | 界面中英切换(大改造III req#4, E 批) —— 轻量 JSON 词条机制(非 Qt .ts/.qm)。 |
| `costflow/services/indicator_views.py` | 0 | 11 | 0 | 指标分析(需求3)数据层 —— 大改造III C2。 |
| `costflow/services/link_opening.py` | 2 | 7 | 0 | Fast opening of links already persisted in authoritative cloud projections. |
| `costflow/services/local_ai.py` | 0 | 3 | 0 | 本地 Ollama 配置存取（2026-06-24 大改造·瘦身）。 |
| `costflow/services/local_rescue_service.py` | 1 | 5 | 14 | Local unsynced-data rescue workflow. |
| `costflow/services/local_save.py` | 1 | 2 | 2 | Persist user edits back to the source ``Lark&Ramp.xlsm`` (Phase 14.1). |
| `costflow/services/master_data_edit.py` | 11 | 6 | 8 | 主数据(标准项目 / 标准供应商)编辑的纯逻辑 + Excel 导入封装。 |
| `costflow/services/mirror_write.py` | 0 | 15 | 0 | 同步重做 集中写入闸 (gated mirror upsert) —— 没变就不写、不入队、不重盖时间章。 |
| `costflow/services/model_provision.py` | 0 | 7 | 0 | 把「随软件附带」的本地翻译模型移植进用户机器的 Ollama 仓库(纯本地、零下载)。 |
| `costflow/services/off_process_cost.py` | 0 | 7 | 0 | 无流程成本(off-process cost) → 虚拟流程合成。 |
| `costflow/services/ollama_runtime.py` | 0 | 9 | 0 | 内置 Ollama 引擎 —— 让翻译/本地 AI **彻底不依赖用户自己装 Ollama**(owner 2026-06-18)。 |
| `costflow/services/outbox_triggers.py` | 0 | 6 | 0 | 本地 SQLite「发件箱」触发器生成器(同步根治 第1层 —— 事务性 outbox / CDC)。 |
| `costflow/services/outline.py` | 0 | 2 | 0 | Excel/WPS 式大纲折叠的纯逻辑 (大改造III B1, 从 budget_sheet 抽出复用)。 |
| `costflow/services/payment_timeline.py` | 1 | 9 | 0 | 付款视角(需求1)按月支付金额聚合 —— 大改造III Batch C 数据层。 |
| `costflow/services/pdf_render.py` | 0 | 2 | 0 | PDF 栅格化 —— 从已删的 doc_intelligence/ocr.py 抢救出的纯 pymupdf 实现。 |
| `costflow/services/perf_log.py` | 0 | 4 | 0 | 性能日志落盘(卡顿根治·真实条件取证)。 |
| `costflow/services/permissions.py` | 4 | 4 | 21 | Local Supabase Auth and permission abstractions for the UI redesign. |
| `costflow/services/ports.py` | 18 | 0 | 21 | Repository and use-case port contracts for cloud-migration prep. |
| `costflow/services/postgres_cutover_target.py` | 1 | 10 | 20 | Transactional PostgreSQL target for the one-time 2.2.2 authority cutover. |
| `costflow/services/project_area_import.py` | 0 | 5 | 0 | 项目面积导入(owner #2 / M8): 解析「竖排」面积表 → 按 Project 列聚合到标准项目。 |
| `costflow/services/project_budget_import.py` | 6 | 9 | 6 | Project-level budget import service for the UI redesign. |
| `costflow/services/project_budget_projection.py` | 0 | 9 | 0 | Pure project-budget row normalization and contribution rules. |
| `costflow/services/project_budget_workbook.py` | 1 | 22 | 11 | Thin service for the 项目预算 工作簿 import wizard + Excel-faithful render (Feature 2). |
| `costflow/services/project_export.py` | 0 | 2 | 0 | #15 导出项目层级表(owner 2026-06-19): 每个选中项目 → 一个多-sheet Excel。 |
| `costflow/services/project_filter_logic.py` | 0 | 1 | 0 | 项目筛选（按「识别项目名称」叶子级）纯逻辑助手。 |
| `costflow/services/project_restore.py` | 2 | 12 | 0 | 按项目数据恢复(救命功能·owner 第1问·计划 §5/§5.5)—— **只读预览**引擎。 |
| `costflow/services/project_restore_apply.py` | 2 | 14 | 0 | 按项目数据恢复(救命功能·owner 第1问·计划 §5/§5.5)—— **写回**引擎(末步前向写)。 |
| `costflow/services/project_views.py` | 12 | 39 | 38 | Project-level presenters and edit services for the UI redesign. |
| `costflow/services/raw_file_import_client.py` | 7 | 9 | 20 | Streaming raw-body client for the authorization-first import endpoint. |
| `costflow/services/reconcile.py` | 2 | 9 | 4 | 同步对账 (硬化 C) —— 比对本机与云端每张镜像表的行数, 让「悄悄对不上」看得见。 |
| `costflow/services/reimport_conflicts.py` | 1 | 6 | 0 | R2 重导取数正确性·缺口B —— 源改 vs 用户手改 冲突分诊(owner D6)。 |
| `costflow/services/report_export.py` | 0 | 4 | 0 | Cost report export helpers for preview/PDF/Word parity. |
| `costflow/services/repository_adapters.py` | 9 | 5 | 29 | SQLite-backed adapters for architecture ports. |
| `costflow/services/request_deadline.py` | 1 | 2 | 0 | Hard wall-clock deadlines for synchronous network operations. |
| `costflow/services/right_click_actions.py` | 12 | 15 | 15 | Unified right-click selection and action services for the UI redesign. |
| `costflow/services/scoped_views.py` | 3 | 3 | 13 | Scope filtering services for independent CostFlow windows. |
| `costflow/services/session.py` | 1 | 0 | 4 | Session identity — the single source of truth for "who is acting" (Phase 1 登录). |
| `costflow/services/single_instance.py` | 1 | 13 | 7 | Single-instance guard — at most one CostFlow process per machine + user. |
| `costflow/services/source_data_read.py` | 1 | 0 | 4 | Desktop client facade for cloud-authoritative source-data inspection. |
| `costflow/services/source_versioning.py` | 0 | 4 | 0 |  |
| `costflow/services/split_cache.py` | 2 | 24 | 18 | Persistent split-row cache (Phase 1.5). |
| `costflow/services/sync_contracts.py` | 2 | 0 | 1 | Shared sync mutation contracts. |
| `costflow/services/sync_driver.py` | 1 | 0 | 9 | Phase 4 M4.4 同步驱动 —— 定时 + 开/关软件 触发 ``SyncEngine.sync()``, 全程在工作线程(不卡 UI)。 |
| `costflow/services/sync_engine.py` | 2 | 1 | 30 | 统一同步引擎 (Phase 4 核心) —— 把本地「待同步队列」抽干、推到云端镜像表。 |
| `costflow/services/time_format.py` | 0 | 2 | 0 | 全软件统一时间口径(owner 2026-06-23, bug D3)。 |
| `costflow/services/translate.py` | 3 | 4 | 2 | 单元格本地翻译 —— Hy-MT2(Ollama) + 造价术语词表 + SQLite 缓存。 |
| `costflow/services/ui_responsiveness.py` | 2 | 0 | 4 | Bounded event-loop responsiveness measurements for the cloud desktop runtime. |
| `costflow/services/uitext.py` | 0 | 8 | 0 | 全局界面英译挂钩(UI 重构 Part1 收尾 · 全量 app i18n)。 |
| `costflow/services/update_apply.py` | 0 | 11 | 0 | Phase 6 自动增量更新 —— 下载 / 解压 / 换码 / 重启(副作用层, 架在纯逻辑 ``updater.py`` 之上)。 |
| `costflow/services/update_checker.py` | 2 | 3 | 8 | 硬化 A4 自动更新检查 —— 启动后台问一下服务器「有没有新版 / 本机还受不受支持」, 全程工作线程。 |
| `costflow/services/updater.py` | 1 | 7 | 0 | Phase 6 自动更新 —— 比对版本 / 解析清单 / 校验下载(纯逻辑, 不碰 UI、不发网络, 可离线单测)。 |
| `costflow/services/use_cases/__init__.py` | 0 | 0 | 0 | First-batch use cases for pre-cloud architecture refactor. |
| `costflow/services/use_cases/base.py` | 1 | 0 | 0 | Shared use-case result types. |
| `costflow/services/use_cases/conflict_resolution.py` | 1 | 1 | 3 | Conflict resolution use case. |
| `costflow/services/use_cases/project_master_edit.py` | 2 | 1 | 5 | Project master edit use case. |
| `costflow/services/use_cases/sync_status.py` | 1 | 1 | 2 | Sync status summary use case. |
| `costflow/services/use_cases/vendor_master_edit.py` | 2 | 1 | 7 | Vendor master edit use case. |
| `costflow/services/velopack_bridge.py` | 8 | 21 | 2 | Velopack 桥接层 — 把 vpk CLI + Update.exe 包装成 CostFlow 用得舒服的 Python API. |
| `costflow/services/vendor_scope_import.py` | 2 | 1 | 3 | 供应商「承包范围」导入的名称匹配规划(修复批 条4) —— 纯函数, 无 Qt / 无 openpyxl。 |
| `costflow/services/worker_attribution.py` | 0 | 1 | 0 | 工人 Cost Code 归位规则（动态成本大改造 II, R2 + R4 共用）— 纯函数, 无 Qt / 无 DB。 |
| `costflow/services/worker_roster_import.py` | 1 | 7 | 0 | 工人名单 Excel 导入解析(大改造III req#7) —— 纯函数, 无 Qt / 无 openpyxl。 |
| `costflow/services/worker_trade_codes.py` | 0 | 3 | 0 | 中文工种 → Cost Code 识别（修复批2·条11-2）。 |

### Cluster: `costflow/views`

_Reusable PyQt widgets, dialogs and the data grid._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/views/__init__.py` | 0 | 0 | 0 | Shared view helpers. |
| `costflow/views/account_dialogs.py` | 2 | 1 | 9 | Account self-service dialogs (Phase 2 用户管理). |
| `costflow/views/ai_cost_analysis_dialog.py` | 1 | 2 | 21 | 「AI 分析此流程造价」确认窗(owner 大改造III, P4·2026-06-25)。 |
| `costflow/views/ai_cost_batch_dialog.py` | 2 | 2 | 15 | 批量「AI 分析流程造价」选流程窗 + 可重开的汇总窗(owner 大改造III, P4.2·2026-06-25)。 |
| `costflow/views/ai_gateway_admin_dialog.py` | 1 | 0 | 8 | 超级管理员「AI 设置」面板 (AI额度批 M3c) —— 换供应商/模型 + 输入各家 API key(打码) + 看默认额度。 |
| `costflow/views/ai_quota_dialog.py` | 1 | 0 | 7 | 每用户「AI 额度」对话框 (AI额度批 M3b) —— 超管给某人设 云端 AI 的 日/月 调用上限 + 看用量。 |
| `costflow/views/app_widgets.py` | 8 | 1 | 59 | Widget, dialog and table-model classes used by the CostFlow app shell. |
| `costflow/views/budget_detail_dialog.py` | 1 | 3 | 5 | 科目视角重做 Step 3(owner 2026-06-13): 右键「查看该码预算明细」只读弹窗。 |
| `costflow/views/budget_sheet.py` | 3 | 3 | 63 | Per-project budget sheet widget for the 项目预算 工作簿 (Feature 2). |
| `costflow/views/budget_workbook.py` | 7 | 3 | 51 | 项目预算 工作簿视角 (Feature 2). |
| `costflow/views/cell_history_dialog.py` | 1 | 1 | 2 | 单元格历史查看对话框 (右键 →「查看单元格历史」)。 |
| `costflow/views/change_log_dialog.py` | 1 | 2 | 7 | 条23 修改记录与恢复对话框 (主数据工具条「查看修改记录…」)。 |
| `costflow/views/close_confirmation.py` | 0 | 1 | 0 | Language-complete application close confirmation dialog. |
| `costflow/views/cloud_jobs_dialog.py` | 1 | 0 | 10 | Admin dialog for staged business-api compute job inventory. |
| `costflow/views/cloud_login_dialog.py` | 3 | 7 | 34 | Online cloud login gates that publish only active server sessions. |
| `costflow/views/cloud_revision_conflict_dialog.py` | 2 | 2 | 4 | Explicit user resolution for authoritative cloud revision conflicts. |
| `costflow/views/column_dialog.py` | 1 | 0 | 5 | Column show/hide dialog (Batch B4). |
| `costflow/views/column_mapping_dialog.py` | 2 | 0 | 4 | Generic column-mapping dialog for ad-hoc Excel imports (Phase 6.2). |
| `costflow/views/combo_filter.py` | 4 | 0 | 21 | Combo filter widget — fixes item 21 bugs. |
| `costflow/views/conflict_inbox_dialog.py` | 1 | 14 | 20 | 同步冲突收件箱 (硬化 B4 ·「提醒被覆盖者」). |
| `costflow/views/contract_view_dialog.py` | 1 | 2 | 4 | 第二验收批·本批5: 科目视角右键「查看该笔合同」只读弹窗。 |
| `costflow/views/cost_code_column_level_dialog.py` | 1 | 1 | 2 | 横向 outline「列集配置」弹窗 (大改造III Step5 + owner 2026-06-13 推广多视图)。 |
| `costflow/views/cost_report_widget.py` | 1 | 2 | 15 | 成本报告复合控件 —— 大改造III D-M1b。 |
| `costflow/views/dead_queue_dialog.py` | 1 | 3 | 6 | 同步失败(死队列)面板 —— S4(owner 2026-06-26 审计 H1)。 |
| `costflow/views/excel_header_menu.py` | 2 | 3 | 11 | Excel-like header menu (Phase 8.2). |
| `costflow/views/grid.py` | 11 | 6 | 177 | Excel-like grid for the dynamic-cost workbench (item 8). |
| `costflow/views/grid_columns.py` | 3 | 10 | 2 | Column definitions for the dynamic-cost grid (item 8 + 项目 6 + 项目 8). |
| `costflow/views/grid_context_menu.py` | 2 | 3 | 0 | Unified standard grid right-click menu (UI redesign §11.1 / §23). |
| `costflow/views/grid_delegates.py` | 0 | 4 | 0 | 数据表 premium 绘制：状态徽章 + 进度条（大改造 Part1 Phase6）。 |
| `costflow/views/local_rescue_dialog.py` | 1 | 0 | 13 | Local data rescue dialog. |
| `costflow/views/metrics_header.py` | 1 | 0 | 11 | 指标分析 建面/基准单方 的 Excel 式合并多级表头(大改造III owner 验收④ M2)。 |
| `costflow/views/metrics_view.py` | 1 | 12 | 0 | 指标分析(需求3)三视角的列/行构建 —— 大改造III C2e。 |
| `costflow/views/metrics_widget.py` | 2 | 0 | 35 | 指标分析复合控件 —— 大改造III C2f。 |
| `costflow/views/off_process_payment_dialog.py` | 1 | 0 | 6 | Editable cloud-authoritative payment details for one off-process expense. |
| `costflow/views/online_sessions_dialog.py` | 1 | 1 | 5 | Admin 在线用户 / 设备 window (Phase 3 在线用户). |
| `costflow/views/outline_corner.py` | 2 | 0 | 21 | Excel 式左上角「行列 outline 格子」控件 + 可复用挂载器 (大改造III Step4/5 + 多视图推广)。 |
| `costflow/views/outline_header.py` | 1 | 0 | 4 | Excel/WPS 式 +/- 纵向大纲表头 (大改造III B1, 从 budget_sheet 抽出复用)。 |
| `costflow/views/payment_chart.py` | 0 | 4 | 0 | 付款视角柱状+折线图 —— 大改造III C1c。 |
| `costflow/views/payment_view.py` | 0 | 5 | 0 | 付款视角(需求1)的列/行构建 —— 大改造III C1b。 |
| `costflow/views/payment_widget.py` | 1 | 1 | 16 | 付款视角复合控件 —— 大改造III C1d。 |
| `costflow/views/presenter.py` | 0 | 78 | 0 | Build ``GridRow`` payloads for the grid (item 8). |
| `costflow/views/project_filter.py` | 3 | 2 | 46 | Project filter widget (重构版). |
| `costflow/views/project_picker_dialog.py` | 1 | 0 | 8 | 项目选择浮层对话框 —— 大改造III 反馈5。 |
| `costflow/views/reconcile_dialog.py` | 2 | 1 | 8 |  |
| `costflow/views/report_version_dialog.py` | 1 | 0 | 2 | 报告版本选择弹窗 —— 大改造III 第二验收批 item1 + 全量上云批(2026-06-17)。 |
| `costflow/views/restore_dialog.py` | 1 | 2 | 11 |  |
| `costflow/views/ribbon.py` | 1 | 0 | 11 | Excel 365 style ribbon container used by the main workbench. |
| `costflow/views/scoped_workbench_dialog.py` | 1 | 6 | 32 | Non-modal scoped workbench for cost-owner, project-type and project windows. |
| `costflow/views/shell/__init__.py` | 0 | 0 | 0 | CostFlow 外壳（shell）组件包 —— 大改造 Part 1（外壳 + 导航 + 数据表视觉）。 |
| `costflow/views/shell/canvas_area.py` | 1 | 0 | 3 | 数据区画布（大改造 Part1 Phase3c premium）。 |
| `costflow/views/shell/frameless.py` | 3 | 6 | 10 | 无边框窗口(owner 2026-06-20, **默认关**): 去掉 OS 标题栏, 用既有深色顶栏(ShellTopBar)当标题栏。 |
| `costflow/views/shell/login_window.py` | 1 | 1 | 6 | 整屏左右分栏登录窗（大改造 Part1 Phase2）。 |
| `costflow/views/shell/metric_cards.py` | 2 | 0 | 3 | 成本汇总 顶部「指标卡条」（大改造 Part1 Phase6，参考 owner 给的 FreshCart 顶部卡片）。 |
| `costflow/views/shell/narrow_view_menu.py` | 1 | 1 | 6 | 视角窄菜单（大改造 Part1 Phase4）——动态成本级联的最后一级。 |
| `costflow/views/shell/primary_sidebar.py` | 2 | 1 | 26 | 左侧主导航侧边栏（大改造 Part1 Phase3 / Phase3c 高级感重做 + 项目信息可展开）。 |
| `costflow/views/shell/secondary_sidebar.py` | 1 | 1 | 10 | 第二侧边栏（大改造 Part1 Phase4）——动态成本级联的中间一级。 |
| `costflow/views/shell/sidebar_icons.py` | 0 | 26 | 0 | 侧边栏线性图标（大改造 Part1 Phase3）。 |
| `costflow/views/shell/sim_dashboard_panel.py` | 1 | 1 | 14 | 登录窗右侧「仿真数据看板 + 轻动效」装饰面板（大改造 Part1 Phase2 / Phase6 提速+轮播）。 |
| `costflow/views/shell/theme.py` | 0 | 5 | 0 | CostFlow 外壳主题 —— 绿 + 黑 + 白 设计令牌 + QSS（大改造 Part 1）。 |
| `costflow/views/shell/top_bar.py` | 1 | 4 | 12 | 自定义深色「磨玻璃」顶栏（大改造 Part1 Phase6 视觉统一）。 |
| `costflow/views/shell/top_menu_bar.py` | 0 | 4 | 0 | Top menu bar for global CostFlow actions. |
| `costflow/views/shell/view_zoom.py` | 2 | 3 | 6 | 视角内缩放(owner 2026-06-20, B-3): 给**独立 widget 视图**加 Ctrl+滚轮 Excel 式缩放。 |
| `costflow/views/source_data_dialog.py` | 2 | 0 | 11 | Read-only row and project source-data dialogs. |
| `costflow/views/startup_dialog.py` | 1 | 0 | 4 | Startup data-refresh dialog (item 7). |
| `costflow/views/table_column_filter.py` | 3 | 5 | 19 | QTableView 通用「每列筛选」—— 大改造III 反馈3 / 第二验收批 item5。 |
| `costflow/views/toolbar.py` | 1 | 0 | 8 | Top toolbar for the CostFlow desktop shell. |
| `costflow/views/undo_history_menu.py` | 2 | 0 | 8 | WPS 式撤销/重做历史下拉 (owner 2026-06-26)。 |
| `costflow/views/user_management_dialog.py` | 7 | 1 | 34 | Admin user-management dialogs and windows. |

### Cluster: `costflow/recovery`

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/recovery/__init__.py` | 0 | 0 | 0 | Explicit local recovery lanes excluded from normal cloud runtime. |
| `costflow/recovery/legacy_flow_runtime.py` | 0 | 6 | 0 | Legacy local flow helpers for explicitly disabled Business API sessions. |
| `costflow/recovery/legacy_master_flow_runtime.py` | 0 | 3 | 0 | Legacy local master-to-flow recognition for explicit recovery sessions. |
| `costflow/recovery/legacy_master_recognition.py` | 0 | 1 | 0 | Legacy master-data recognition for explicitly disabled cloud read models. |
| `costflow/recovery/legacy_split_flow_runtime.py` | 0 | 6 | 0 | Legacy local flow-source mapping for the persistent split cache. |
| `costflow/recovery/runtime_mode.py` | 0 | 1 | 0 | Fail-closed detection for explicitly requested legacy local recovery. |

<!-- END AUTOGEN: structure -->
<!-- END AUTOGEN: structure -->
## 8.5 Symbol index (auto-generated)
Every class, module-level function and method in `costflow/` is listed in
[`docs/SYMBOLS.md`](SYMBOLS.md), regenerated by `scripts/gen_docs.py` alongside
§8 above. Use it for symbol lookup; use §8 for module-level summaries and counts.
Do not edit the autogen block in `SYMBOLS.md` by hand.
## 8.6 Curated public entry points
Intentional APIs and orchestration hooks (not every private `_v2_*` helper).
Full signatures: see [`SYMBOLS.md`](SYMBOLS.md).
### Domain (Qt-free)
| Symbol | Module | Purpose |
| --- | --- | --- |
| `load_flow_transactions` | `loader.py` | SQLite `flow_transactions` → `Record[]` with overrides |
| `SplitEngine.auto_split` | `split_engine.py` | Build L1/L2/L3 split tree for one record |
| `ProjectResolver.resolve` | `project_map.py` | Match project token/address to master row |
| `VendorResolver.resolve_payee` | `project_map.py` | Match payee to vendor master |
| `FEATURE_ROUTES` / `feature_route_by_id` | `feature_map.py` | Canonical feature-to-entrypoint registry for refactor handoffs |
| `compute_cache_fingerprint` | `services/split_cache.py` | Shared invalidation key for L1/L2 caches |
| `build_rows` | `views/presenter.py` | Flat/grid row payloads for analysis view modes |
| `build_cost_summary_rows` | `views/presenter.py` | Adapt `CostSummaryPresenter` to `GridRow` |
### Services (redesign)
| Symbol | Module | Purpose |
| --- | --- | --- |
| `CostSummaryPresenter.build_view` | `project_views.py` | Project cost summary rows + formulas |
| `ProjectInfoPresenter.build_view` | `project_views.py` | Project info grid rows |
| `ProjectProfileService.save_profile` | `project_views.py` | Profile/pending-cost writes + audit/sync |
| `ProjectMappingService.commit` | `project_views.py` | Token mapping + recognition cache updates |
| `UnifiedAnalysisPresenter.build_view` | `analysis_views.py` | Phase 8 unified analysis views |
| `read_analysis_projection` | `business_api/analysis_projections.py` | Read one authorized, revisioned analysis projection page |
| `load_analysis_projection_for_desktop` | `business_api_read_models.py` | Load and validate paged analysis projections for desktop UI/cache consumption |
| `rebuild_vendor_resolution` / `recalculate_supplier_rollups` | `business_api/vendor_supplier_jobs.py` | Materialize server-authoritative vendor resolution and supplier rollups |
| `ReportService.generate_report` | `reports.py` | Weekly/monthly snapshot + revision |
| `PermissionService.check_action` | `permissions.py` | Allow/deny with reason |
| `FlowRecognitionService.recognize_record` | `master_data_sync.py` | Project/vendor recognition cache writes |
| `RightClickActionService.run_action` | `right_click_actions.py` | Translate/download/AI/modify-details |
| `SourceVersionService.classify_import` | `source_versioning.py` | Incremental import row classification |
| `SplitCacheService.try_hydrate` | `split_cache.py` | Load split rows from SQLite before UI paint |
| `CacheCoordinator.get_or_build` | `cache_coordinator.py` | L2 presenter cache with revision key |
### Integrations (I/O)
| Symbol | Module | Purpose |
| --- | --- | --- |
| `transform_artifact_to_flow_rows` | `integrations/source_ingestion.py` | Server-side helper used by `business_api /imports/files` to parse Speed/Payment/Ramp artifacts; it does not write local SQLite. |
| `analyze_workbook` | `integrations/legacy_lark_ramp_transformer.py` | **Frozen** — legacy transform only |
### Controller mixins (orchestration)
| Symbol | Mixin | Purpose |
| --- | --- | --- |
| `_v2_load_workbook` | `WorkbookMixin` | Start load worker / init pipeline |
| `_on_v2_loaded` | `WorkbookMixin` | Post-load sync, filters, precompute |
| `_v2_refresh_grid` | `GridMixin` | Presenter → grid apply_state |
| `_v2_apply_filters_impl` | `FilteringMixin` | Filter chain → filtered record set |
| `CellEditCommand` | `EditingMixin` | Undoable cell edit |
| `_v2_ensure_splits_for_records` | `EditingMixin` | Lazy split tiering |
| `_start_lark_refresh` / `_start_ramp_refresh` | `RefreshMixin` | Online export orchestration |
| `_v2_on_cloud_session_lost` | `CloudAuthorityMixin` | Cancel cloud workers/generations and clear every business publication fail-closed |
### Workers
| Symbol | Module | Purpose |
| --- | --- | --- |
| `SplitPrecomputeWorker` | `split_worker.py` | Background incremental split persist |
| `TranslationWorker` / `AIWorker` | `translate_worker.py`, `ai_worker.py` | Network calls off UI thread |
## 9. Testing logic
Headless (offscreen) Qt suite under `tests/`, run with `pytest` + `pytest-qt`.
### Environment and fixtures
- **`tests/conftest.py`:** sets `QT_QPA_PLATFORM=offscreen`; autouse dialog
  neutralization (`QMessageBox`, `QFileDialog`, etc.).
- **`sample_workbook`:** session-scoped synthetic `Lark&Ramp.xlsm`.
- **`main_window`:** real `MainWindow` on isolated `tmp_path`.
- **`loaded_window`:** synchronous load via the workbook controller load path plus `_on_v2_loaded`.
- **Cloud authority SQLite guard:** `tests/test_cloud_authority_sqlite_guard.py`
  proves shared, future-table, raw-transaction, sync/outbox and schema writes
  fail closed while the narrow device-only allowlist remains writable.
- **Cloud startup/lifecycle composition:** `tests/test_login_gate.py` proves the
  DB-only → active login/runtime → write guard → first authoritative read → show
  order, pre-show guard failure, and close/session-loss cancellation plus UI
  clearing. `tests/test_cloud_view_authority.py` retains the no-legacy-cache and
  stale-SSE cancellation coverage.
- **Authority cutover target:** `tests/test_full_cloud_cutover_apply.py`,
  `tests/test_postgres_cutover_target.py`, and the two apply/rollback CLI tests
  cover target schema binding, typed parity normalization, journal ordering,
  post-commit mutation refusal and explicit production confirmations; the real
  PostgreSQL staging gate separately proves the SQL transaction and rollback.
**Policy:** never touch Playwright, xlwings, network or keyring in tests; mock
or inject fakes per `conftest.py` patterns.
### V1 layered test lanes
CostFlow V1 test infrastructure keeps `powershell -File scripts/check.ps1` as
the only full-repo gate, but adds narrower lanes for faster local feedback.
- Registered pytest markers: `unit`, `db`, `ui`, `sync`, `io`, `slow`,
  `timeout`.
- `scripts/check-fast.ps1` is the fast lane. It runs `compileall`, then
  `pytest -m "unit and not slow"` against an explicit whitelist of
  high-confidence unit files, then `ruff` on that same whitelist. It is
  intentionally narrower than the full gate and must not replace `check.ps1`.
- `scripts/check-layer.ps1 -Layer <db|ui|sync|io>` provides starter layered
  lanes for daily development. Each lane combines a marker expression with a
  curated file list so the command scope is explicit and does not depend on
  whole-repo marker completeness yet.
- `scripts/test-inventory.ps1` outputs file counts, markers and heuristic risk
  flags for audit work; `scripts/profile-tests.ps1` profiles selected slow test
  files with per-file wall time and per-case duration output.
### Bug-fix acceptance discipline
`AGENTS.md` §6.1 is binding for every bug fix. In short:
1. Always turn the bug into exact user-path acceptance criteria before coding.
2. When a bug is reached through a button, right-click menu, dropdown, dialog,
   table edit, import/export, download or sync entry point, tests or validation
   must cover that entry path; lower-layer service tests alone mean partial
   verification, not done.
3. Click/save/delete/sync/download/import/export actions must not fail silently:
   stale rows, row-count misses and rejected operations need a user-visible
   message, status/audit/perf log, or a test assertion that proves the branch.
4. Every completion report must name verified layers: data/service, UI entry,
   repaint/live refresh, sync/import and diagnostics/logging, with missing
   layers called out as residual risk.
5. If authority, overwrite, permission, sync/import precedence or visible UI
   behavior has more than one plausible reading, ask before coding.
### Feature ↔ test coverage matrix
| Feature (§2) | Test file(s) | Coverage |
| --- | --- | --- |
| Data load | `test_cloud_view_authority.py`, `test_business_api_read_path.py`, `test_cloud_runtime.py`, `test_login_gate.py` | **Strong for the 2.2.2 desktop boundary** - parameterizes all 14 views, complete cursor aggregation, manifest/revision/hash rejection, no-local-DAO startup and fail-closed UI clearing. Live network timing remains a staging gate. |
| Project/vendor resolution | `test_project_map.py`, `test_master_data_sync.py`, `test_vendor_fuzzy_recognition.py`, smoke | **Strong** — includes guards that Project Number and Vendor Number do not auto-resolve as business identity |
| Split & classification | `test_split_engine.py`, `test_amount_classifier.py`, `test_split_cache.py`, `test_workers.py`, `test_split_persist.py`, `test_batch_edit_dialog_pause.py`, `test_recognition_edit.py` | **Strong** — includes split dialog refresh deferral, blank inserted split rows and no leaf grandchild Cost Code split |
| Cost rollups & summaries | `test_presenter.py`, `test_project_views.py`, `test_three_cols_unified_rule.py`, `test_cost_code_tree.py`, `test_subject_view_contract_columns.py`, `test_indicator_views.py`, phase 7-9, smoke | **Moderate** - includes direct subject hierarchy three-column rules, L1/L2 no-budget overrun display, L1 budget surplus/overrun computed from L1 budget versus dynamic cost rather than summed child surplus/overrun, subject-view unclassified outline subtotal visibility, parent subject contract display with multi-code ledger split-amount rollups instead of whole-contract totals, cost-summary `是否展示` filtering and metrics budget hierarchy rollups |
| Interactive grid | smoke, `test_grid_context_menu.py`, `test_grid_clipboard.py`, `test_nav_scope.py`, `test_ledger_async_build.py`, `test_selection_stats.py`, `test_grid_rows_cache.py`, `test_summary_bar_cost.py`, `test_unincurred_cache_scope.py` | **Strong for clipboard serialization and right-click wiring** — covers standard and extra right-click action triggering, span-aware HTML/plain-text copy across one or multiple partial merge groups, scoped contract-ledger same-view refresh, stale async result discard, visible-only selection totals for hidden/merged grid cells, live footer rebuilds from cached rows, subject-view summary-bar footer alignment, and project-scoped pending-cost override cache invalidation. |
| Cell editing + undo | `test_cloud_view_authority.py`, `test_cloud_revision_conflict_dialog.py`, smoke, legacy undo tests | **Strong for cloud edits** - covers serial exactly-once mutation dispatch, pending/failure visibility, authoritative reload and explicit OCC conflict choices; legacy undo tests are not production cloud-authority evidence. |
| Filtering & search | `test_filter_terms.py`, `test_grid_context_menu.py`, smoke | **Strong** |
| Lark/Ramp refresh | `test_source_ingestion.py`, `test_business_api_contracts.py`, `test_source_import_buttons.py`, `test_workers.py` | **Partial** - offline tests cover source-artifact parsing and the desktop-to-`/imports/files` upload boundary; no live Playwright controller tests run in CI. |
| Attachment download | 	est_text_utils.py, 	est_download_index_record.py, 	est_download_records_dict_eq.py, 	est_refresh_download_surface.py, 	est_source_ingestion.py | **Partial** - offline tests cover text helpers, download-index recording, grid-record extraction, surfaced failure cause, and batch task construction that lazily resolves missing Speed/Payment links before skipping rows; source attachment-count caps still need a focused regression test and no Playwright controller tests run in CI |
| Authoritative links and Dynamic Cost export | `test_authoritative_link_opening.py`, `test_contract_link_opening.py`, `test_grid_export_snapshot.py`, `test_i18n_surface_scan.py` | **Strong at the desktop entry boundary** — covers sub-100 ms application dispatch for Speed Lark, Payment Lark and Ramp without workbook lookup, immediate missing-link diagnostics, exact contract selection/deduplication, Chinese/English row-level Excel hyperlink output, and registered bilingual surface terminology. |
| Application close confirmation | `test_display_interaction.py` | **Strong at the real Qt entry boundary** — invokes `MainWindow.closeEvent`, captures the actual `QMessageBox` title, body and button labels in Chinese and English, rejects replacement/mojibake text, and proves No keeps the window while Yes accepts shutdown. Final signed host/Sandbox acceptance remains the frozen-package boundary. |
| AI / translation | `test_ai_cost_cloud_authority.py`, `test_ai_cost_single_flow.py`, `test_ai_cost_analysis_batch.py`, `test_ai_cost_analysis.py`, `test_ai_cost_analysis_dialog.py`, `test_ai_cost_analysis_dao.py`, `test_ai_cost_match.py`, `test_workers.py` | **Strong for the 2.2.2 AI boundary** - cloud entry tests poison local result DAO, record reload, SQLite Cost Code, SplitEngine and local split replacement; they verify typed pending/discard, server apply-job polling, batch cloud persistence and verified summary refresh. Translation remains covered by injected fakes. |
| File imports | `test_business_api_contracts.py`, `test_business_api_client.py`, `test_source_import_buttons.py`, `test_workers.py` | **Moderate** - covers `/imports/files` upload/write contracts for source and business import types; parser fidelity remains type-specific and should be expanded per workbook family. |
| Local data foundation | `test_cloud_authority_sqlite_guard.py`, `test_cloud_runtime.py`, cutover tests, legacy `test_db.py` | **Strong for production fail-closed behavior** - the connection-level guard rejects existing/future shared tables, raw-connection and sync/outbox/schema writes while allowing only explicit device state; encrypted snapshots require online revision/hash validation. |
| Feature-map registry | 	est_feature_map.py | **Strong** - feature ids, primary entries and symbol paths stay unique and resolvable, so multi-window refactors have one canonical navigation spine |
| Field catalog / cost-code dictionary | 	est_field_catalog.py, 	est_cost_code_dict.py | **Strong** - includes normalized Cost Code ordering for manually added standard subjects in the subject view |
| Master data sync | 	est_master_data_sync.py, 	est_master_data_db_load.py, 	est_row_hash_guard.py | **Strong** - includes master project_number / endor_number mirror columns, null backfill with explicit-blank preservation and sync business-column snapshots |
| Project views (4-6) | 	est_project_views.py, 	est_master_editing_in_views.py, 	est_grid_export_snapshot.py, smoke | **Strong** - includes direct project-info draft rows, display-only Project Number edits that do not re-identify/recalculate/soft-delete/migrate ownership, ADU exterior/roof area formulas, Project Info area-sum column labels/order/grouping and cost-summary display gating |
| Unified analysis (8) | `test_redesign_phase_7_8_9.py`, `test_indicator_views.py`, `test_metrics_widget.py` | **Strong** — includes contract-unit aggregation/splitting, standard project-name alias resolution, duplicate canonical contract suppression, metrics current-tab export and contract filter button behavior |
| Reports (9) | `test_redesign_phase_7_8_9.py`, smoke | **Partial** — no Word/PDF export or scheduler tests |
| Permissions / scoped (10–13) | `test_redesign_phase_10_13.py`, `test_recognition_edit.py`, `test_user_management.py`, `test_user_management_i18n.py`, `test_account_dialogs_i18n.py`, smoke | **Partial** — covers permission services plus user-management/account-request/online-session dialog rendering and English chrome/prompts; no live cloud admin UI clicks |
| Source versioning | `test_redesign_phase_10_13.py` | **Partial** — service/mock only; no rollback UI tests |
| Special modules | `test_redesign_phase_10_13.py`, `test_contract_ledger.py`, `test_contract_ledger_split.py`, `test_contract_matching.py`, `test_gated_upsert_guard.py`, smoke | **Strong** - includes contract ledger add/delete, repeated manual detail adds without overwriting edited rows, stale add/delete miss visibility, tombstones, import preservation, incomplete-source auto-split suppression and vendor+Cost Code attribution |
| Right-click actions | `test_redesign_phase_14_15.py`, `test_grid_context_menu.py`, smoke | **Strong** - includes extra action signal triggering with Qt's `checked` argument |
| Plan acceptance | `test_plan_acceptance.py`, smoke | **Strong** |
| Presenter cache L2 | `test_cache_coordinator.py` | **Thin** |
| gen_docs autogen | `test_gen_docs.py` | **Strong** (`--check` stale detection) |
| View session cache L3 | — | **None** (stub not wired) |
| Auto-cache & recovery | — | **None** |
| Auto update / Velopack | `test_updater.py`, `test_velopack_bridge.py`, `test_update_apply.py`, `test_update_package_version.py`, `test_launcher_velopack_hook.py`, `test_single_instance.py` | **Strong** - version comparison, manifest cache, Velopack `sq.version` fallback, full/delta package download guard, apply argument construction, protected-install UAC elevation path, release package version checks, early no-op launcher handling for Velopack lifecycle hooks, explicit `velopack.CostFlow` taskbar identity, lightweight pre-import single-instance acquisition/verified activation with visible fallback, portable-vs-installed lock isolation, and update-apply background shutdown coverage; live `Update.exe apply` is not run in CI |
| Cloud sync | `test_sync_engine.py`, `test_sync_entity_flow.py`, `test_sync_driver.py`, `test_audit_sync.py`, `test_invariants.py` | **Moderate** - offline fakes cover mirror/audit lanes and cloud-authoritative conflict handling; legacy source-sync tests are retired because source data is no longer a sync lane. |
| Desktop cloud authority runtime | `test_cloud_runtime.py`, `test_cloud_login_session_ready.py`, `test_cloud_revision_conflict_dialog.py`, `test_login_gate.py`, `test_login_role_propagation.py`, `test_business_api_client.py`, `test_cloud_ai.py`, `test_raw_file_import_client.py` | **Strong at the client boundary** - covers off-thread login/MFA, active-heartbeat identity publication, exact one-time `session_unknown` recovery, other-401 fail-closed behavior, version headers, strict jobs, unknown-view rejection, public CA hostname checks, DPAPI manifest cache, SSE gap/hash recovery and explicit revision conflicts. |
| 2.2.2 cloud UI authority and responsiveness | `test_cloud_view_authority.py`, `test_business_api_read_path.py`, `test_cloud_ui_gap_measurement.py`, `test_phase9_staging_client_performance.py`, `test_phase9_staging_client_transport_timeout.py` | **Strong for publication and scheduling** - proves composite clearing, serial mutation and one-job-per-scope behavior, generation-bound SSE reload/cancellation, real Paint delivery and 501-row cursor completion. The local gap runner checks P95 50 ms/max 150 ms and truthfully records `network_profile=not_measured`. The live staging sampler is separately bound to the exact commit/tree/source archive, two environment-only staging identities and hash-identified TLS-preserving normal/3 Mbps CONNECT proxies. It exercises real authentication plus active heartbeat, real `MainWindow` cloud publication and controller sort/filter/repaint, exact mutation-correlated SSE, incremental jobs, task cancellation and gzip transfer budgets; startup, login, navigation, hot-view publication, sort, filter and unrelated edits fail if they create a forbidden full job or advance an already queued/running full job. Ordinary relevant edits additionally require a permitted incremental job with the expected project scope, a 50 ms pending transition, bounded authoritative confirmation/repaint and the configured output revision. Project-mapping and project-master mutations persist their exact affected `(source_key, record_key)` set and both old/new project IDs in the durable job, so the flow detail/leaf worker replaces only those records and recomputes only affected source rollups; an explicitly empty record scope is a no-op rather than an empty-source full rebuild. Its fsynced secret-free phase trace remains available when the run fails. Harness-owned offscreen teardown confirms only its own close operation and records the desktop/Qt/executor/client boundaries without bypassing the product's user close prompt; runtime references are released with the window, while cache-directory cleanup is a final explicit stage after Qt, executor and shared HTTP clients stop, so a live `cache.sqlite` handle cannot turn a completed sample RED. The transport regression traverses an actual CONNECT tunnel and hostname-verified TLS origin to prove HTTPX jobs, authentication, SSE cancellation and cleanup obey one total wall-clock timeout even while response bytes keep arriving, and cleanup never joins a blocked executor task. Absent shaping/endpoints or any hard-budget failure produces no ready evidence. |
| Cloud business API | `test_business_api_contracts.py`, `test_business_api_read_models.py`, `test_business_api_runtime_events.py`, `test_business_api_revision_contract.py`, `test_business_api_widget_projections.py`, `test_business_api_cloud_authority_targets.py`, `test_business_api_cloud_authority_real_postgres.py`, `test_financial_view_consistency.py`, `test_ai_analysis_jobs.py`, `test_postgres_mutation_gap_closure.py`, `test_diagnostics_retention_scheduler.py`, `test_business_api_client.py`, `test_business_api_read_path.py`, `test_business_api_reports.py`, `test_project_budget_workbook.py`, `test_summary_bar_cost.py`, `test_cache_coordinator.py`, `test_cost_report_view_switch.py`, `test_report_version_dao.py`, `test_cost_report_html.py`, `test_cost_report_widget.py`, `test_master_editing_in_views.py`, `test_project_vendor_use_cases.py`, `test_project_views.py`, `test_cloud_jobs_dialog.py`, `test_mainwindow_smoke.py`, `test_source_import_buttons.py`, `test_source_ingestion.py`, `test_workers.py` | **Strong for the 2.2.2 cloud-authority contract** - covers all 14 complete revision-bound runtime views, exact project identity, one shared financial definition/revision/hash, structured cross-view difference evidence, granular OCC/conflict metadata, project-authorized organization SSE, cancellation-safe bounded native PostgreSQL notification waits, same-snapshot source manifests, one shared bounded async PostgreSQL pool, seven-day server session age, cloud-only retained widget edits, every persisted job handler, `apply_ai_cost_analysis` lease/idempotency/revision/per-project-event behavior, keyset reads, the 180-day retention worker and operator rollback-hash schema. The real-PostgreSQL financial fixture proves the contract reads the persisted project-rollup projection and rolls its isolated transaction back. Conditional tests restore the exact production dump into disposable PostgreSQL, account for all 43 `TABLE DATA public` entries, apply the candidate migrations, and exercise runtime-role authority mutations, AI split replacement, source tombstones/history, report capture and cutover schema; live production is intentionally never hit. |
| Read-only source inspection | `test_source_data_read.py`, `test_source_data_viewer.py` | **Strong focused contract coverage** - verifies PostgreSQL-only app routing, raw/canonical/provenance rendering, row content hashes, exact-project permission isolation, revision-bound project cursors, three-source filtering, no-project row access, disabled project entry, cancellable off-UI-thread reads, immediate dialog feedback and authoritative repaint without a local fallback. Live two-client permission parity remains a staging check. |
| Cloud migration readiness/export | `test_cloud_migration_readiness.py`, `test_cloud_migration_export.py`, `test_cloud_migration_compare.py`, `test_cloud_migration_bundle_verify.py`, `test_cloud_migration_cutover_evidence.py`, `test_cloud_migration_cutover_packet.py`, `test_phase9_final_data_invariants.py`, `test_phase9_repair_split_rows_from_local_authority.py` | **Strong for read-only cutover tooling** - covers readiness report generation, blocker/orphan/pending/conflict summaries, JSON/Markdown report writing, export manifest/JSONL output including `inventory` vs `comparison` bundle metadata plus machine labels/readiness summary, exclusion of do-not-migrate tables, bundle-kind validation, manifest-level bundle comparison reports, manifest-to-file integrity verification, cutover-evidence verdict generation from readiness+bundle artifacts, final cutover-packet generation with operator-supplied backup/release refs, Phase 9A business-view invariant comparison, and dry-run production split-row authority repair planning before any explicit production write |
| 2.2.2 authority cutover and promotion | `test_full_cloud_cutover_plan.py`, `test_full_cloud_cutover_apply.py`, `test_release_222_contract.py`, `test_phase9_prepare_env.py`, `test_phase9_remote_preflight.py`, `test_phase9_windows_sandbox_config.py`, `test_phase9_capture_business_restore_expected.py`, `test_phase9_restore_business_verify.py`, `test_phase9_migration_rollback_reapply.py`, `test_phase9_application_restore_gate.py`, `test_phase9_production_rollback_binding.py`, `test_phase9_acceptance_evidence.py`, `test_phase9_projection_performance_collect.py`, `test_phase9_local_dump_restore.py`, `test_phase9_public_ingress_cutover.py` | **Strong for fail-closed planning and release ordering** - covers source hash/WAL binding, complete table and source-column inventory, manual-row selection, unresolved control rows, protected platform relations, unambiguous target mapping, explicit organization remapping, target primary-key/required-column/tombstone capabilities, pre-I/O bundle revalidation, transactional rollback on round-trip parity failure, 30-day no-runtime-read quarantine, one no-maxfail eight-worker full-gate command, immutable committed version handling, signed-asset manifest hashing and feed-last promotion. Exactly one automated pre-freeze plan check binds the completion matrix and application-restore/focused-static evidence before final-H freeze; the immutable terminal manifest later binds feed-last verification, post-promote smoke, `main` and the annotated tag without rerunning plan compliance. The terminal staging evidence validator binds commit/tree/source archive and every section artifact by SHA-256, then requires 43-table restore/parity with ledger rollback-reapply, exact 14-view and 11-import matrices, complete typed-mutation/job matrices, host + Windows Sandbox revision/hash/SSE evidence, normal/3Mbps performance thresholds, public TLS and zero local shared-business authority before reporting ready. The FULL-CLOUD terminal reuses the fixture-prepared 63-mutation collector and preserves every mutation RED in the same batch while still running the independent job, view and authority sections. The full-cloud UI import driver additionally parses each SHA-bound fixture through its registered production parser and verifies the parsed source/entity identity before opening the real Qt entry, then requires a distinct second account to read the same collection revision through the shipping Business API client. Direct PostgreSQL import evidence compares source imports to the authoritative `source_rows:<source_key>` collection revision rather than the batch row's own audit revision. Its Project Info path selects the real combined-dialog action, and the driver releases Qt/Python cycles before deleting the disposable profile so a successful cloud receipt cannot be misreported as a hang or cleanup failure. Its `staging-performance` path validates the exact 30,141-row three-source authority, the separately reported 43,315 existing-split inventory, four isolated Golden-fixture identities, source-key/content hashes, rebuilt-projection oracle parity, 14-view/mutation/SSE/job query plans, set-based writes, no-recompute event proofs, strict UI/propagation limits and one-warmup/three-run production-versus-distribution-preserving-2x measurements on the same 4-core/8-GiB binding. The projection collector pins the real rebuild to the exact image/source/config, uses exact nanosecond medians for the 2.2/2.5 ratio bands, records per-run process CPU plus existing projection-checkpoint offsets for variance attribution, and proves every generated field against the same-H unoptimized recognition oracle. The companion `staging-query-plans` collector takes the staging DSN only by environment-variable name, rejects every database except `costflow_staging`, samples the actual provider paths with `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`, records SHA-bound statement/parameter/predicate/index evidence, and rolls the non-DML sampling transaction back. The exact median ratio is GREEN at no more than 2.2, AMBER with an explicit terminal warning above 2.2 through 2.5, and RED above 2.5; ratio status is reported separately from the overall performance result. Missing either 15s/30s median target makes the overall result AMBER/PASS WITH WARNING even when the ratio is GREEN. Every one of the three production measurements must remain within 30s and every 2x measurement within 60s; any single-run breach or result/hash/parity failure is RED. Terminal evidence carries all three actual measurements, both medians, the unrounded fraction and a machine-readable `release_allowed` flag. The application restore chain independently captures the expected production authority in a read-only repeatable-read transaction, binds the exact 43-table/role/RLS/permission/account hashes, validates migration ledger 013-041 plus rollback/reapply state equality in the same disposable database, and requires an immutable production rollback binding. Migration 041 treats project-name-to-stable-ID normalization as adapter-only: it transactionally suspends only the OCC stale-write guards around its two migration-owned updates, preserves existing business revisions, and restores the guards before commit. The local dump restore runner independently proves hash and immutable-image provenance, loopback-only dynamic-port creation, preserve-owner/ACL defaults, environment-only verifier DSN delivery, exact persisted-verifier bytes, and verified-container-only cleanup with mocked Docker subprocesses. Full Supabase platform bare-metal reconstruction remains a separate post-release DR exercise. The public-ingress cutover validator binds the passed production smoke by SHA-256, exact public TCP/8443 rule identities and unchanged internal network; a hash-bound public-Internet runner with globally routable egress must prove old-port failure and new-domain health, while the reopen plan must bind real Tencent Lighthouse tool/version, secret-free auth fingerprint, provider readback, elapsed time and original-rule hash. A failed closed-port cutover additionally requires actual reopen/readback evidence. There is no 24-hour audit or 2.2.1 transition gate. Tombstone-set upserts explicitly reactivate authoritative source rows that came from legacy tables without delete metadata and advance the server revision on conflict instead of leaving a matching cloud tombstone hidden. Phase 9 environment discovery, remote probes and Windows Sandbox acceptance are pinned to the filed public HTTPS domain and require system-CA hostname validation; they never reconstruct a desktop endpoint from the SSH host or bypass certificate validation. Actual staging and production cutover remain separate operator gates. |
| 2.2.2 business semantic parity | `test_semantic_parity.py`, `test_semantic_parity_actual_producers.py`, `test_semantic_parity_evidence.py`, `scripts/phase9_semantic_parity.py`, `scripts/phase9_semantic_parity_evidence.py`, `scripts/phase9_semantic_parity_legacy_adapter.py`, `scripts/phase9_semantic_parity_cloud_adapter.py`, `business_api/semantic_parity_producers.py` | **Fail-closed executable shared-semantics coverage** - binds one exact candidate commit/tree/source archive, classifies every rule as shared canonical logic, adapter-only, independently reimplemented or explicitly approved, and rejects uncovered or unauthorized behavior. The legacy adapter verifies the exact read-only 2.1.27 source identity, binds and copies the SQLite DB/WAL/SHM triplet without admitting concurrent drift, then invokes the mature correctness oracle in an isolated subprocess. It recomputes automatic records through that exact oracle while preserving complete durable manual trees, rather than accepting stale automatic split-cache rows as reference output. The cloud adapter accepts only a disposable loopback API and PostgreSQL target, executes the fixed operation/job/view contract, and reads persisted source, leaf, attribution, revision and hash evidence; callers cannot supply execution targets, selectors or expected outputs. Before PostgreSQL readback it waits within a fixed bound only for jobs whose operation ID belongs to the current semantic run: active and retryable-failed receipts continue waiting on the same job identity, while exhausted/dead/cancelled jobs, duplicate logical jobs, timeout, or a successful job without a positive output revision fail closed. It then rebuilds every baseline projection in dependency order and normalizes exact PostgreSQL readback rows through the isolated 2.1.27 view oracle while retaining the original API responses as raw receipts; the adapter never imports the current resolver to manufacture legacy expectations. Run-created contract evidence also selects a revision-clean target and removes its exact fixture revisions with the fixture rows so a standalone retry cannot inherit stale authority state. Its complex financial fixture writes run-scoped source facts, commits contract/budget/off-process mutations through the real API, waits for the real project-rollup job, reads the persisted PostgreSQL result against the independent fixed oracle, and removes the run-scoped facts before other terminals continue. Leaf rounding and parent amount evidence are bound to the canonical source-row amount for each exact `source_key:record_key`, while legacy rows with no currency field use the shared authoritative USD base-currency constant. PostgreSQL datetime values are normalized at the adapter readback boundary to fixed-microsecond ISO-8601 strings, with timezone-aware values represented in UTC, so mutation, AI-writeback and whole-readback evidence remain deterministically canonicalizable without stringifying unrelated values. Project-budget parity reads the same code-owned, non-empty real project through the 2.1.27 version/tab DAO and the PostgreSQL project-budget endpoint, then compares normalized version identity, snapshot, recognition, amount, tab and revision evidence; it never substitutes generic source rows or the older `cloud_budget_rows` domain. Real PostgreSQL shadow evidence compares record identities and every material business field, while split verification compares leaf-row multisets rather than totals or a single hash. The server rebuild reads the complete canonical source-row business payload, and leaf-only manual overrides replace only their matching automatic leaves; custom manual trees remain authoritative as a whole. Missing/extra leaves, field drift, amount non-conservation, duplicate persistence and recognition-state changes all remain release RED. The producer code is not itself a PASS: the final exact-H run must supply the canonical raw artifact and live isolated API/database evidence. |
| 2.2.2 product behavior and performance parity | `test_product_behavior_parity.py`, `test_product_behavior_runner.py`, `test_product_behavior_real_ui.py`, `scripts/product_behavior_runtime_required.py`, `scripts/phase9_product_behavior_parity.py`, `scripts/phase9_product_behavior_runner.py`, `scripts/phase9_product_behavior_real_ui.py` | **One inventory-derived real-UI matrix, with strict oracle separation** - 2.1.27 commit `08a6e0c...` is read-only feature/semantic reference only; its unbound nupkg is auxiliary isolated UI evidence and no old-version performance is collected. A commit/tree- and SHA-bound runtime-required manifest may omit only exact static identity plus fingerprint matches or file-backed terminal test nodes bound to both versions; the evaluator regenerates that manifest and rejects shortened IDs, forged evidence hashes, unknown entries and unexecuted gaps. The real Qt harness therefore executes only unresolved operations/scenarios but merges static, cited and runtime evidence back into the complete `UNCHANGED` / `APPROVED_CHANGE` / `KNOWN_BUG_FIXED` / `OBSOLETE_LOCAL_ARCHITECTURE` / `MISSING_OR_DRIFTED` / `UNRESOLVED` matrix. Retired SQLite DAO, SyncEngine, sync queue, fallback or other local shared-business authority may use `OBSOLETE_LOCAL_ARCHITECTURE` only with an explicit user-decision pattern; missing runtime evidence is always `UNRESOLVED`, and both final error classes must be zero. Existing focused 14-view routing is never promoted to old-versus-current product PASS. Focused real-UI adapter regressions bind the actual translated split-row QAction in both languages, use view-owner ancestry plus stable action IDs to disambiguate repeated labels, preserve the same-level Project Info choice between cloud project and area import lifecycles, and fail closed while summing visible amount columns including accounting-format negatives. Only the confirmed generic create/delete/restore operations of the eight listed read-only or derived views are recorded as `NOT_APPLICABLE`; their edit, import, version, filter, search, sort, refresh, export, link and typed-mutation entries remain required. Performance targets only the current 2.2.2 exact H and records the Qt-to-cloud path for every required entry across production/2x and normal/3Mbps dimensions. Measurements fail closed on feedback, explicit P95 and maximum stable/server/projection/propagation latency, Qt event-loop gaps, local business writes, full-table/full-rebuild/sync-loop regressions, incomplete cloud paths and mixed/stale snapshot publication. Evidence reports every operation plus slowest Top N and explicitly records `performance_target=2.2.2_exact_h` and `oracle_performance_usage=REFERENCE_ONLY_NOT_MEASURED`. |
| 2.2.2 deterministic business golden scenario | `test_phase9_golden_business_scenario.py`, `scripts/phase9_golden_business_scenario.py` | **Strong offline contract coverage plus an explicit staging runner** - creates one deterministic project/vendor/contract/budget/off-process-cost plus Ramp and Payment rows only through accepted Business API mutations/imports. Ramp and Payment use dedicated `phase9.fixture.golden.*` source keys, so source-replacement semantics cannot tombstone the real `ramp`, `payment_lark`, or `speed_lark` authority sets. Their fixed import types are exposed only when the API process starts with the exact staging flag `COSTFLOW_PHASE9_FIXTURE_IMPORTS=1`; the normal production import surface cannot select those fixture namespaces. The evidence publishes the exact fixture keys, excludes them from production parity, and requires operator cleanup after acceptance. The scenario scopes the split rebuild to its fixture Ramp source, waits for persisted split/contract/project jobs, verifies same-row representative facts and project-bound financial identities, then requires all 14 normalized snapshots to converge by revision and content hash across two authenticated contexts. The Payment import is confirmed by its durable import result, while the Payment view is checked against its real project/cost-code/payment aggregate rather than raw import-only request metadata. Job waiting preserves its bounded timeout and performs one final authoritative observation at the exact deadline so a terminal lease completion cannot be rejected from the immediately preceding stale status. The emitted `costflow.phase9.golden_business_scenario.v1` artifact fails closed on incomplete views, failed jobs, calculation drift or any local shared-business event in the scenario adapter's authority trace; its verified-snapshot cache is process-only. Real host/Sandbox execution remains a staging gate. |
| Phase 9 terminal credential boundary | `test_phase9_terminal_credentials.py`, `scripts/phase9_terminal_credentials.py` | Requires ACL-protected DPAPI or controlled-environment delivery, rejects secrets in subprocess arguments, and proves decode, DSN and connection failures emit only stable codes across stdout, stderr, traceback, JUnit and JSON evidence. |
| Local data rescue | `test_local_rescue_service.py`, `test_local_rescue_dialog_i18n.py` | **Moderate** - covers rescue table creation, project scan summaries, request submission, admin approval and conversion into normal sync queue entries, plus local-rescue dialog English chrome/prompts; live cloud/UI clicks are not hit in tests |
| Local save | — | **None** |
| Crash guard | — | **None** |
Every code change ships matching tests: new pure logic → unit test under
`tests/`; new/changed window behavior → extend `test_mainwindow_smoke.py`.
### Reality Rebaseline 3 projection and authority coverage

- Cloud analysis projection coverage is provided by
  `test_analysis_projection_read_model.py`,
  `test_analysis_projection_desktop_authority.py`,
  `test_analysis_projection_ui_entry.py`,
  `test_vendor_supplier_projection_jobs.py` and
  `test_additional_compute_jobs.py`. Together they cover scoped server
  projections, vendor/supplier materialization, API pagination/revision/hash
  validation, encrypted cache revalidation, local-compute prohibition and UI
  entry/repaint behavior.
- Cloud runtime recovery retirement is covered by
  `test_cloud_recovery_retirement.py` and
  `test_phase9_runtime_authority_audit.py`, including explicit separation of
  normal authority findings from allowed recovery/diagnostic findings.
- The Phase 9 shadow gate uses distinct PostgreSQL bindings: the restricted
  `costflow_business` runtime binding executes business contracts, while the
  migration/admin binding is limited to isolated-fixture setup, migration
  metadata inspection and cleanup. Missing or identical bindings fail closed.
  Its ordered 013–037 catalog writes canonical LF-normalized SQL hashes while
  accepting an unchanged historical LF/CRLF ledger hash without rewriting that
  ledger, so Windows checkouts share one migration identity without reinterpreting
  already-applied migrations, including the 2.2.2 cloud
  runtime authority schema, and its real-PostgreSQL
  contract tests select the Windows-compatible asyncio loop before opening
  psycopg asynchronous runtime connections.
- Off-process financial authority is covered by
  `test_financial_authority.py`, `test_financial_authority_postgres.py` and
  `test_off_process_payment_ui.py`: pure simple/complex Golden formulas, a real
  PostgreSQL parent/child mutation and RLS round-trip, and the paid-cell dialog
  entry/repaint path all share the same stable identities and revisions.

Additional cloud-ready sync coverage added in this cycle:
- `tests/test_cloud_diagnostics.py`, `tests/test_business_api_client.py` and
  `tests/test_business_api_contracts.py` verify Phase 9A structured cloud
  diagnostics: server-side login diagnostics, admin-only diagnostics listing,
  API request metadata upload, redaction and failed-upload queueing.
- `tests/test_project_views.py` verifies `ChangeEnvelope` payload metadata for
  project profile, pending-cost, project mapping, column preference and
  custom-column writes through `BusinessEditService`.
  queue-level `_change_envelope` fallback for remaining legacy `sync_queue`
- `tests/test_source_ingestion.py`, `tests/test_sync_entity_flow.py` and
- `tests/test_local_rescue_service.py` covers the old-local-data rescue path:
  submit project package, approve as admin and enqueue accepted rows through the
  standard mirror sync lane.
- Phase 9A security coverage adds `tests/test_admin_service_security.py` plus
  business API contract assertions for production-closed docs/OpenAPI, body-size
  rejection, generic login errors, temporary username/IP login lockout, disabled
  public account requests and strong admin-created/reset passwords.
- Desktop login hardening adds `tests/test_login_gate.py` and
  `tests/test_account_dialogs_i18n.py` coverage for remembered-user forced
  password change, blocked offline entry before initial password rotation,
  forced-password-change startup gating, and strong self-service password rules.
- Phase 9S also records the last successful online login timestamp and downgrades
  remembered offline sessions to read-only after 7 days without an online
  re-login; the same gate also hides admin affordances for that expired offline
  session until the user signs in online again.
- CostFlow 2.2.2 desktop and release-acceptance TLS use the filed public
  `api.costflowx.com` domain with the operating-system CA store and hostname
  verification. Phase 9 environment discovery no longer derives a desktop URL
  from the SSH host/Kong port, remote HTTP probes use a verified default SSL
  context, and the Windows Sandbox probe has no certificate-validation bypass.
  The old IP/self-signed public `8443` endpoint is not a desktop fallback and
  has no 2.2.1 transition period. The user confirmed no actual users since
  2.2.0, no legacy compatibility need and no known external dependency, so the
  release contract has no 24-hour access-log audit gate. Before closure, the
  machine gate links a passed full-entry production smoke and verifies the exact
  close/reopen/readback operations with a real Tencent Lighthouse tool/version,
  secret-free identity context, provider readback, elapsed time and original-rule
  hash. It then changes only the identified public TCP/8443 rules, proves
  container networking unchanged, and requires a hash-bound public-Internet
  runner with globally routable egress to show the old endpoint unreachable and
  every public-domain entry healthy. Any failure after closure requires actual
  provider reopen/readback evidence. Container-internal communication remains
  untouched.
- The single final 2.2.2 `Build` phase emits an immutable
  `costflow.signed_build.v1` manifest inside `release_out`. It binds the exact
  commit/tree/source archive, signer, Setup, Portable ZIP and inner executable,
  full package and feed hashes; Windows Sandbox revalidates this manifest before
  launching the independently accepted signed bytes.
- Phase 9S now also forces `admin` / `super_admin` desktop sessions to finish a
  verified TOTP enrollment before the main window opens when no verified factor
  exists yet; the client clears any stale unverified TOTP factor, renders the
  returned QR/secret locally, and only proceeds after `challenge_and_verify`
  succeeds.
## 10. Build, run & quality gate
```bash
# install
pip install -r requirements.txt -r requirements-dev.txt
# one-time: git hooks (catch stale SYMBOLS.md / §8 before commit)
pre-commit install
# run the app
python CostFlow.py          # or: python -m costflow
# regenerate auto-managed docs after changing costflow/ code
python scripts/gen_docs.py
# verify docs match code (no writes; used by check.ps1 / pre-commit / CI)
python scripts/gen_docs.py --check
# fast local feedback lane (explicit unit-file whitelist)
powershell -ExecutionPolicy Bypass -File scripts/check-fast.ps1
# layered starter lanes for focused local development
powershell -ExecutionPolicy Bypass -File scripts/check-layer.ps1 -Layer db
powershell -ExecutionPolicy Bypass -File scripts/check-layer.ps1 -Layer ui
powershell -ExecutionPolicy Bypass -File scripts/check-layer.ps1 -Layer sync
powershell -ExecutionPolicy Bypass -File scripts/check-layer.ps1 -Layer io
# test audit helpers
powershell -ExecutionPolicy Bypass -File scripts/test-inventory.ps1
powershell -ExecutionPolicy Bypass -File scripts/profile-tests.ps1
# faster sync-focused loop while developing sync fixes
python -m pytest tests/test_sync_engine.py tests/test_sync_entity_flow.py tests/test_occ_multimachine_drill.py tests/test_multimachine_sync_drill.py tests/test_cell_state_mirror_drill.py tests/test_conflict_inbox.py
# focused cloud startup/lifecycle gate
python -m pytest tests/test_login_gate.py tests/test_cloud_authority_sqlite_guard.py -q
# one-button quality gate (compile + tests + lint + gen_docs --check)
powershell -File scripts/check.ps1
```

On frozen Windows launches, `CostFlow.py` acquires the single-instance guard
before importing the heavyweight desktop window module. A second portable or
installed launch therefore closes its splash and restores the matching existing
window without waiting for the full UI import path. Plain `import CostFlow`,
`--self-test`, and non-Windows development runs keep their existing behavior.
The same launcher assigns the declared `velopack.CostFlow` AppUserModelID before
the login or main window is created, while the mutex keeps its separate portable
and installed identities.

### Automated doc enforcement
| Layer | When | What it runs |
| --- | --- | --- |
| **gen_docs write** | You, after code changes | `python scripts/gen_docs.py` → updates §8 + `SYMBOLS.md` |
| **gen_docs --check** | Quality gate / hook / CI | Fails if autogen blocks are stale (does not write) |
| **pre-commit** | Every `git commit` (after `pre-commit install`) | `python scripts/gen_docs.py --check` via [`.pre-commit-config.yaml`](../.pre-commit-config.yaml) |
| **CI** | Every push/PR to GitHub | [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) — pytest, ruff, `gen_docs --check` |
Narrative sections of this file (§0–§7, §9–§11 except §8) are **not** auto-verified;
update them manually when behavior changes.
`scripts/check.ps1` uses pytest's `--junit-xml=report.xml` plus
`scripts/ci_check_pytest.py`, matching CI. Real test failures still fail the
gate; a Python/Qt teardown exit-code glitch after all tests passed does not
override the structured test report.
The 2.2.2 full gate contains one pytest execution only:
`python -m pytest -n 8 --dist loadfile` with no `maxfail`; compile, JUnit
interpretation, ruff and generated-doc verification remain separate gate steps.
The release script accepts only an already committed version in a tracked-clean
worktree, records commit/tree/source-archive identity, builds an explicit true
Portable `.portable` + `current/` layout, requires matching valid Authenticode
signers for the main executable and Setup, hashes every promotion asset and
uploads `releases.win.json` last after each versioned object is read back and
verified. It no longer edits version source files during a release.
`scripts/check-fast.ps1` and `scripts/check-layer.ps1` follow the same JUnit
verification pattern, but they write reports to the temp directory and clean
them up before exit so the worktree stays clean after local runs.
Linting: `ruff` enforces `E/W/F/I/B/UP` strictly on `tests/`; the monolith-era
modules carry advisory debt that is paid down as code is touched. Do not
mass-reformat; keep newly written/edited code clean.
### Encoding safety
Do not rewrite source or docs through PowerShell default text pipelines such as
`Get-Content | Set-Content`, `Out-File`, or ad hoc `-replace` commands. Use
`apply_patch` for manual edits. For bulk mechanical rewrites, use Python with
explicit `encoding="utf-8"` on both read and write, and write LF newlines.

After any mechanical rewrite or any repair involving Chinese text, run:
```bash
python scripts/phase9_encoding_guard.py --all
```
The guard checks UTF-8 readability, UTF-16/NUL-byte damage, common mojibake
markers, and Python compilation. Phase 9 release sanity runs the same guard
across the default source/docs roots before release.
## 10.5 Glossary
Bilingual anchors for fields and UI labels. Canonical keys live in
[`DATA_DICTIONARY.md`](ui_redesign/DATA_DICTIONARY.md).
| English key / term | Chinese UI (where shown) | Meaning |
| --- | --- | --- |
| `cost_owner` | 成本经办人 | Person responsible for project cost on the owner side |
| `project_type` | 项目类型 | Project category for filtering and reports |
| `scope_cost_code` | Cost Code (scope) | Canonical Explanation-of-Scope / category code |
| `flow_cost_code` | (source flow code) | Code traced from source flow or split row, not the scope canonical |
| `record_key` | — | Stable row identity for source versioning and split cache |
| `source_key` | — | Which source feed (Speed Lark, Payment Lark, Ramp) |
| `recognized_*` | — | Automatic project/vendor recognition cache on `flow_transactions` |
| `cloud_*` | — | Local SQLite mirror of Supabase business tables |
| `leaf split amount` | — | `split_rows.split_amount` on rows with no child pointing to them as parent |
| `pending cost` | 待发生成本 | Override or formula-derived remaining expected cost |
| `unconfirmed row` | 未确认 | Cost-summary row for unmatched/ambiguous source project token |
| `scoped workbench` | 独立窗口 | Non-modal window filtered by cost owner, project type or project |
| `plan acceptance` | 计划验收 | Runtime checklist against redesign plan UI requirements |
## 11. Maintenance contract (read this first)
This project is maintained by changing code through AI assistants. To keep the
codebase and this document from drifting, every change — by any AI or human —
MUST follow [`AGENTS.md`](../AGENTS.md). Start with [§0.5 AI onboarding](#05-ai-and-contributor-onboarding)
for navigation. In short:
1. Put new code in the right place (see the decision tree in `AGENTS.md`); never
   add feature logic to the `CostFlow.py` launcher.
2. Add/update tests for the change (see [§9 coverage matrix](#9-testing-logic)).
3. Run `python scripts/gen_docs.py` (updates §8 and [`SYMBOLS.md`](SYMBOLS.md))
   and update narrative sections when [`AGENTS.md` §3.1](../AGENTS.md#31-narrative-docs-trigger-based)
   triggers apply (not every refactor needs a narrative edit).
4. Run `powershell -File scripts/check.ps1`; if it fails, fix and re-run until
   green.
5. Report what changed, the test result, and include the **Documentation** block
   from [`AGENTS.md` §5](../AGENTS.md#5-report-back) (autogen status + narrative
   updates or N/A with reason).
Also follow [`AGENTS.md`](../AGENTS.md) §6 (coding behavior) and §7
(CodeGraph/MCP, optional).

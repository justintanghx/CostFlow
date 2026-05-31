# CostFlow — Development Document

> The single source of truth for how CostFlow is built. Any AI or developer that
> changes the code MUST keep this document in sync (see
> [Maintenance contract](#11-maintenance-contract-read-this-first) and
> [`AGENTS.md`](../AGENTS.md)).

Table of contents

1. [What CostFlow is](#1-what-costflow-is)
2. [Feature catalogue and feature logic](#2-feature-catalogue-and-feature-logic)
3. [High-level architecture](#3-high-level-architecture)
4. [Data analysis logic](#4-data-analysis-logic)
5. [User-interface display logic](#5-user-interface-display-logic)
6. [Folder & file layout](#6-folder--file-layout)
7. [Path resolution rules](#7-path-resolution-rules)
8. [Project structure (auto-generated)](#8-project-structure-auto-generated)
9. [Testing logic](#9-testing-logic)
10. [Build, run & quality gate](#10-build-run--quality-gate)
11. [Maintenance contract (read this first)](#11-maintenance-contract-read-this-first)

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

## 2. Feature catalogue and feature logic

| Feature | Where it lives | Logic summary |
| --- | --- | --- |
| Data load | `costflow/workers/load_worker.py`, `costflow/loader.py`, `costflow/app/controllers/workbook.py` | Load SQLite `flow_transactions`, build `Record`s and attach cost-code/project/vendor indices. |
| Project / vendor resolution | `costflow/project_map.py`, `costflow/app/controllers/project_resolution.py` | Match each record's address/name to a known project/vendor with alias and fuzzy rules; expose a project filter. |
| Amount split & classification | `costflow/split_engine.py`, `costflow/amount_classifier.py`, `costflow/workers/split_worker.py` | Decompose each amount into typed components (hard/soft cost, fees) and precompute split rows in the background. |
| Cost rollups & summaries | `costflow/cost_rollup.py`, `costflow/cost_logic.py`, `costflow/views/presenter.py`, `costflow/app/controllers/analysis.py` | Aggregate records into cost-summary, supplier, cost-code, contract, fee-category and metrics views (table + matrix variants). |
| Interactive grid | `costflow/views/grid.py`, `costflow/views/grid_columns.py`, `costflow/app/controllers/grid_controller.py` | Render rows/matrices, grouped headers, column visibility, copy/paste, sorting. |
| Cell editing + undo | `costflow/app/controllers/editing.py` | `CellEditCommand` undo stack; edits persist to SQLite (`cell_state`) for local display and future cloud sync. |
| Filtering & search | `costflow/app/controllers/filtering.py`, `costflow/filter_terms.py`, `costflow/views/combo_filter.py` | Multi-term project/source/header filters persisted per OS user in `user_prefs`. |
| Lark / Ramp data refresh | `costflow/app/controllers/refresh.py`, `costflow/integrations/lark_refresh.py`, `costflow/integrations/ramp_refresh.py`, `costflow/integrations/source_ingestion.py`, `costflow/integrations/legacy_lark_ramp_transformer.py` | Drive Playwright to export Speed Lark, Payment Lark and Ramp, run the unchanged legacy transformer, and replace that source in SQLite `flow_transactions`. |
| Attachment download | `costflow/app/controllers/download_controller.py`, `costflow/integrations/download.py` | Batch-download attachments/documents per record, track progress, dedupe via `downloads_index`. |
| AI analysis | `costflow/services/ai.py`, `costflow/workers/ai_worker.py` | Send selected rows to a configured LLM provider; results rendered in the grid. |
| Translation | `costflow/services/translate.py`, `costflow/workers/translate_worker.py` | Translate text fields via a provider; key stored in keyring. |
| Data-source import | `costflow/services/data_sources.py`, `costflow/services/budget_import.py` | Import budgets / external snapshots into the DB. |
| Auto-cache & recovery | `costflow/services/cache.py` | Snapshot DB+state to `data/state/auto_cache` every 10 min; offer recovery after an unclean exit. |
| Cloud sync | `costflow/services/cloud.py` | Optional pull/push of state via `CloudClient`. |
| Local save | `costflow/services/local_save.py` | Legacy helper for workbook save-back; new online source flow stores edits in SQLite. |
| Crash guard | `costflow/services/error_guard.py` | Global excepthook + per-thread guard logging to `data/logs`. |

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

## 4. Data analysis logic

```mermaid
flowchart LR
  online["Speed Lark / Payment Lark / Ramp"] --> exports["downloaded source files"]
  exports --> transformer["legacy_lark_ramp_transformer"]
  transformer --> transactions[("SQLite flow_transactions")]
  transactions --> loader["loader.load_flow_transactions"]
  loader --> records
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
   `source_ingestion` maps those rows into `flow_transactions`; there is no
   `legacy_output.xlsx`/`Lark&Ramp_total` staging file in the normal Excel path.
3. **Load**: `loader.load_flow_transactions` reads `flow_transactions` and maps
   columns via `schema.COLUMN_KEYS`.
4. **Reference data**: cost codes (`cost_code.load_cost_codes`), projects and
   vendors (`project_map.load_projects`/`load_vendors`) are loaded from
   `inputs/` and indexed for O(1) lookups.
5. **Resolve**: each record is matched to a project (address/door-number/token
   matching with aliases) and a vendor.
6. **Split & classify**: `split_engine.SplitEngine` + `amount_classifier`
   decompose amounts into typed components; results are cached in SQLite so
   re-renders are instant.
7. **Roll up**: `cost_rollup`/`cost_logic` aggregate by cost code, supplier,
   contract, fee category and metrics.
8. **Present**: `views.presenter.build_*` turns aggregates into row/matrix
   structures for the grid.

Manual source import accepts Speed/Payment `.xlsx/.xlsm/.csv` exports and Ramp
`.xlsx/.xlsm/.csv/.zip` exports. Excel workbooks with expected source sheets are
passed directly to the analyzer. Speed Lark Excel workbooks are rejected unless
they contain `Construction Cost Request`, `Construction Cost Request（1）` and
`Construction Cost Request（1）（2）`, preventing a single-table export from being
silently analyzed as complete data. Ramp ZIP files are unpacked safely, and CSV
or renamed single-sheet inputs use a small temporary workbook only when the raw
artifact is not already a readable source workbook.

`flow_transactions` columns are split into business fields and sync/audit
fields. Business fields mirror `schema.COLUMN_KEYS`: `flow_type`, `request_no`,
`status`, `desc_project`, `has_attachment`, `url`, `attachment_count`,
`desc_reason`, `desc_details`, `desc_cost_code`, `sw_cost_code`, `payer`,
`payee`, `amount`, `flow_split_amount`, `sw_split_amount`, `d_door_numbers`,
`fg_door_numbers`, `desc_project_addr`, `sw_project_addr`, `split_row_type`,
`split_basis`, and `remark`. Sync/audit fields are `record_key`, `source_key`,
`source_artifact_path`, `source_sheet`, `source_row`, `source_record_id`,
`imported_at`, `updated_at`, and `raw_json`.

## 5. User-interface display logic

- **Shell**: `costflow/app/main_window.py` builds the toolbar/ribbon, the
  project filter, the data grid and status widgets, then mixes in the
  controllers so each concern stays isolated.
- **View modes**: the toolbar switches between the raw record table and the
  analytical views (cost summary, supplier, cost code, contract, fee category,
  metrics), each available as a flat table or a matrix.
- **Grid**: `views/grid.py` provides grouped headers, column visibility,
  copy/paste, sorting and inline editing; `views/grid_columns.py` defines the
  column groups/spans.
- **Dialogs/widgets**: search, column filter/mapping, AI settings, cloud login,
  startup prompt, import help and the embedded table viewer live under
  `costflow/views` and `costflow/views/app_widgets.py`.
- **Branding**: the window icon comes from the bundled asset
  `costflow/assets/logo.png` via `paths.asset_path`.

## 6. Folder & file layout

The repository follows a clean, code/inputs/runtime/docs separation:

```
CostFlow/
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

## 8. Project structure (auto-generated)

The block below is produced by `scripts/gen_docs.py` (run it after any code
change). It lists every cluster, module, and the class/function/method counts.

<!-- BEGIN AUTOGEN: structure -->

_Auto-generated by `scripts/gen_docs.py`. Do not edit this block by hand; re-run the script after code changes._

### Totals

| Metric | Count |
| --- | --- |
| Clusters (top-level areas) | 7 |
| Packages (dirs with `__init__.py`) | 7 |
| Modules (`.py` files) | 75 |
| Classes | 121 |
| Module-level functions | 252 |
| Methods (functions inside classes) | 937 |

### Cluster: `costflow (root)`

_Foundation / domain modules (package root)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/__init__.py` | 0 | 0 | 0 | Lark Downloader Pro v2 package. |
| `costflow/__main__.py` | 0 | 0 | 0 | Enable ``python -m costflow`` as an alternative to ``python CostFlow.py``. |
| `costflow/amount_classifier.py` | 1 | 9 | 1 | Classify a payment row's amount split (item 1.⑭). |
| `costflow/constants.py` | 0 | 0 | 0 | Pure-data constants shared across the app. |
| `costflow/contract_engine.py` | 3 | 0 | 15 | Contract bookkeeping for the 合约视角 grid (Phase 5). |
| `costflow/cost_code.py` | 2 | 3 | 8 | Loader and resolver for ``Explanation of Scope 中英文.xlsx``. |
| `costflow/cost_logic.py` | 1 | 8 | 0 | Shared cost-calculation rules for analysis views. |
| `costflow/cost_rollup.py` | 1 | 7 | 0 | Shared cost rollup helpers for all v2 grid views. |
| `costflow/db.py` | 12 | 2 | 61 | Local SQLite store for all user-writable state. |
| `costflow/filter_terms.py` | 0 | 4 | 0 | Shared parsing for user-entered filter terms. |
| `costflow/loader.py` | 1 | 6 | 0 | Load ``Lark&Ramp_total`` into in-memory ``Record`` objects. |
| `costflow/locks.py` | 0 | 0 | 0 | Process-wide locks shared by the browser-automation / Excel-write workers. |
| `costflow/paths.py` | 0 | 17 | 0 | Application-root path resolution and the standard project folders. |
| `costflow/project_map.py` | 9 | 15 | 25 | Project sheet loader + fuzzy address-to-Name resolver. |
| `costflow/schema.py` | 1 | 4 | 7 | Canonical physical schema for ``Lark&Ramp_total``. |
| `costflow/split_engine.py` | 4 | 0 | 22 | Hierarchical 一级 / 二级 / 三级 row engine (item 1, bullets ①–⑭). |
| `costflow/text_utils.py` | 0 | 15 | 0 | Pure text / record parsing helpers. |
| `costflow/unit_loader.py` | 0 | 1 | 0 | Unit dropdown loader (Phase 6.4). |

### Cluster: `costflow/app`

_Application shell: window wiring, bootstrap, legacy adapter._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/app/__init__.py` | 0 | 0 | 0 | Application-layer helpers used while ``CostFlow.py`` remains the entry point. |
| `costflow/app/bootstrap.py` | 0 | 1 | 0 | Dependency bootstrap for the CostFlow desktop app. |
| `costflow/app/legacy_adapter.py` | 0 | 6 | 0 | Compatibility bridge from v2 ``Record`` objects to legacy dict rows. |
| `costflow/app/main_window.py` | 1 | 1 | 88 | CostFlow desktop application window and entry point. |

### Cluster: `costflow/app/controllers`

_MainWindow controller mixins (one responsibility each)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/app/controllers/__init__.py` | 0 | 0 | 0 | Application controllers extracted from the CostFlow main window. |
| `costflow/app/controllers/analysis.py` | 1 | 0 | 43 | Summary views, data imports, AI analysis and translation for the main window. |
| `costflow/app/controllers/download_controller.py` | 1 | 0 | 32 | Download workflow + legacy-table bridge for the main window. |
| `costflow/app/controllers/editing.py` | 2 | 0 | 23 | Cell-editing, split-row, contract and undo behavior for the main window. |
| `costflow/app/controllers/filtering.py` | 1 | 0 | 31 | Filtering, header-state and search behavior for the CostFlow main window. |
| `costflow/app/controllers/grid_controller.py` | 1 | 0 | 43 | Grid rendering, matrix mode and column-state behavior for the main window. |
| `costflow/app/controllers/persistence.py` | 1 | 0 | 15 | Persistence, cache and local-save behavior for the CostFlow main window. |
| `costflow/app/controllers/project_resolution.py` | 1 | 0 | 12 | Project- and vendor-resolution behavior for the CostFlow main window. |
| `costflow/app/controllers/refresh.py` | 1 | 0 | 22 | Lark / Ramp data-refresh orchestration for the main window. |
| `costflow/app/controllers/workbook.py` | 1 | 0 | 14 | Workbook loading and v2-state initialization for the main window. |

### Cluster: `costflow/integrations`

_Browser-automation workers (Lark / Ramp / downloads)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/integrations/__init__.py` | 0 | 0 | 0 | Browser-automation / external-service integration workers. |
| `costflow/integrations/download.py` | 1 | 0 | 28 | Attachment/document download worker (Playwright). |
| `costflow/integrations/lark_refresh.py` | 5 | 0 | 45 | Lark bitable export workers (Speed Lark / Payment Lark). |
| `costflow/integrations/legacy_lark_ramp_transformer.py` | 0 | 9 | 0 |  |
| `costflow/integrations/ramp_refresh.py` | 1 | 0 | 72 | Ramp transactions export worker. |
| `costflow/integrations/source_ingestion.py` | 1 | 20 | 1 | Persist online or manually imported source artifacts into SQLite. |

### Cluster: `costflow/workers`

_Background QThread workers (load / split / AI / translate / recalc)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/workers/__init__.py` | 0 | 0 | 0 | Thin Qt worker wrappers used by the CostFlow application shell. |
| `costflow/workers/ai_worker.py` | 1 | 0 | 3 | AI row-analysis worker. |
| `costflow/workers/excel_load_worker.py` | 1 | 0 | 2 | Legacy single-sheet Excel loader thread. |
| `costflow/workers/import_worker.py` | 1 | 0 | 2 | External data-source import worker. |
| `costflow/workers/load_worker.py` | 2 | 1 | 2 | Workbook loading worker for the v2 ``costflow`` pipeline. |
| `costflow/workers/recalc_worker.py` | 1 | 0 | 2 | Workbook recalculation worker. |
| `costflow/workers/split_worker.py` | 1 | 0 | 3 | Bulk auto-split + cache-persist worker for the v2 pipeline. |
| `costflow/workers/translate_worker.py` | 1 | 0 | 4 | Cell translation worker (runs the network call with a hard timeout). |

### Cluster: `costflow/services`

_Service layer (DB cache, AI, translation, cloud, local save, ...)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/services/__init__.py` | 0 | 0 | 0 |  |
| `costflow/services/ai.py` | 8 | 11 | 13 | Pluggable AI provider façade (item 12). |
| `costflow/services/budget_import.py` | 1 | 11 | 0 | Strict Budget CSV/Excel import. |
| `costflow/services/cache.py` | 2 | 0 | 21 | Auto-cache service (item 14). |
| `costflow/services/cloud.py` | 2 | 0 | 13 | Supabase cloud sync + auth (item 13). |
| `costflow/services/cost_code_utils.py` | 0 | 2 | 0 | Shared helpers for importing and validating cost-code shaped values. |
| `costflow/services/data_sources.py` | 3 | 15 | 7 | External cost data source ingestion. |
| `costflow/services/embed_browser.py` | 0 | 2 | 0 | Embedded online tables (item 24). |
| `costflow/services/error_guard.py` | 1 | 6 | 1 | Global exception guard for the PyQt application. |
| `costflow/services/formula_engine.py` | 2 | 8 | 0 | Lightweight Excel-style formula evaluator for the 预算栏 (Phase 6.3). |
| `costflow/services/local_save.py` | 1 | 2 | 2 | Persist user edits back to the source ``Lark&Ramp.xlsm`` (Phase 14.1). |
| `costflow/services/split_cache.py` | 2 | 1 | 8 | Persistent split-row cache (Phase 1.5). |
| `costflow/services/translate.py` | 3 | 7 | 2 | DeepSeek-backed translation service with SQLite cache. |

### Cluster: `costflow/views`

_Reusable PyQt widgets, dialogs and the data grid._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/views/__init__.py` | 0 | 0 | 0 | Shared view helpers. |
| `costflow/views/ai_settings_dialog.py` | 1 | 0 | 15 | AI provider configuration dialog (Phase 18). |
| `costflow/views/app_widgets.py` | 7 | 0 | 53 | Widget, dialog and table-model classes used by the CostFlow app shell. |
| `costflow/views/cloud_login_dialog.py` | 1 | 0 | 5 | Cloud sync login dialog (Phase 19 — stub). |
| `costflow/views/column_dialog.py` | 1 | 0 | 5 | Column show/hide dialog (Batch B4). |
| `costflow/views/column_mapping_dialog.py` | 2 | 0 | 4 | Generic column-mapping dialog for ad-hoc Excel imports (Phase 6.2). |
| `costflow/views/combo_filter.py` | 4 | 0 | 21 | Combo filter widget — fixes item 21 bugs. |
| `costflow/views/excel_header_menu.py` | 2 | 0 | 10 | Excel-like header menu (Phase 8.2). |
| `costflow/views/grid.py` | 6 | 2 | 73 | Excel-like grid for the dynamic-cost workbench (item 8). |
| `costflow/views/grid_columns.py` | 3 | 10 | 1 | Column definitions for the dynamic-cost grid (item 8 + 项目 6 + 项目 8). |
| `costflow/views/import_help_dialog.py` | 1 | 0 | 3 | Per-file-type import format documentation (Phase 16). |
| `costflow/views/presenter.py` | 0 | 44 | 0 | Build ``GridRow`` payloads for the grid (item 8). |
| `costflow/views/project_filter.py` | 3 | 2 | 36 | Project filter widget (重构版). |
| `costflow/views/ribbon.py` | 1 | 0 | 9 | Excel 365 style ribbon container used by the main workbench. |
| `costflow/views/startup_dialog.py` | 1 | 0 | 3 | Startup data-refresh dialog (item 7). |
| `costflow/views/toolbar.py` | 1 | 0 | 6 | Top toolbar with the 4 dropdown buttons + UX shortcuts (item 6). |

<!-- END AUTOGEN: structure -->

## 9. Testing logic

The automated safety net is a headless (offscreen) Qt test suite under
`tests/`, run with `pytest` + `pytest-qt`.

- **Headless Qt**: `tests/conftest.py` forces `QT_QPA_PLATFORM=offscreen` before
  any `QApplication` is created and neutralizes every blocking dialog so tests
  never hang.
- **Fixtures**: `sample_workbook` writes a tiny synthetic `Lark&Ramp_total`
  workbook (loads in ms); `main_window` builds a real `MainWindow` bound to an
  isolated `tmp_path` (so the SQLite cache lands in `tmp_path/data`);
  `loaded_window` loads the synthetic bundle synchronously.
- **Test kinds**:
  - smoke/integration: `tests/test_mainwindow_smoke.py` constructs the window,
    loads data, filters, switches views, edits + undoes.
  - unit: `tests/test_text_utils.py`, `tests/test_workers.py`,
    `tests/test_load_worker.py`, `tests/test_paths.py` cover pure helpers,
    worker payloads, the loader bundle, and the path helpers.
- **Mocking**: external systems (Playwright, xlwings, network, keyring) are
  never touched in tests; the workbook loader runs against the synthetic file.

Test policy: every code change ships with matching tests; new pure logic gets a
unit test, new window behavior extends the smoke tests. Tests must be green
before the change is considered done.

## 10. Build, run & quality gate

```bash
# install
pip install -r requirements.txt -r requirements-dev.txt

# run the app
python CostFlow.py          # or: python -m costflow

# one-button quality gate (compile + tests + lint on tests/)
powershell -File scripts/check.ps1

# regenerate this doc's structure section
python scripts/gen_docs.py
```

Linting: `ruff` enforces `E/W/F/I/B/UP` strictly on `tests/`; the monolith-era
modules carry advisory debt that is paid down as code is touched. Do not
mass-reformat; keep newly written/edited code clean.

## 11. Maintenance contract (read this first)

This project is maintained by changing code through AI assistants. To keep the
codebase and this document from drifting, every change — by any AI or human —
MUST follow [`AGENTS.md`](../AGENTS.md). In short:

1. Put new code in the right place (see the decision tree in `AGENTS.md`); never
   add feature logic to the `CostFlow.py` launcher.
2. Add/update tests for the change.
3. Run `python scripts/gen_docs.py` and update the affected narrative sections of
   this document.
4. Run `powershell -File scripts/check.ps1`; if it fails, fix and re-run until
   green.
5. Report what changed, the test result, and confirm the doc was updated.

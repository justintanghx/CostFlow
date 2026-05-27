# Target Architecture And Migration Boundaries

This document defines the intended package boundaries for the CostFlow refactor. It is not a file-move checklist by itself; it is the rulebook that future extractions should satisfy.

## Current Constraint

The live entry point is still `CostFlow.py`. The v2 code already lives under `lark_pro`, but `CostFlow.py::MainWindow` remains the orchestration hub. During migration, preserve this import direction:

```text
CostFlow.py -> lark_pro
```

Do not introduce imports from `lark_pro` back into `CostFlow.py`.

## Target Package Shape

Use `lark_pro` as the compatibility package during the first refactor waves. A later rename to `costflow` can happen after tests and shims are stable.

```text
lark_pro/
  app/
    main_window.py
    legacy_adapter.py
    controllers/
      workbook_controller.py
      refresh_controller.py
      filter_controller.py
      grid_controller.py
      edit_controller.py
      persistence_controller.py
      download_controller.py
      import_controller.py
      analysis_controller.py
  config/
    constants.py
    feature_flags.py
  domain/
    schema.py
    filter_terms.py
    amount_classifier.py
    cost_code.py
    cost_logic.py
    cost_rollup.py
    project_map.py
    split_engine.py
    contract_engine.py
    text_utils.py
  persistence/
    db.py
  io/
    loader.py
    local_save.py
    workbook_merge.py
    xlwings_helpers.py
  integrations/
    lark_export/
    ramp_export/
    download/
    feishu/
    ai/
    cloud/
    translate/
  views/
  workers/
tests/
```

## Layer Rules

### `domain`

Allowed:

- Standard library
- `pandas` only in loader-adjacent parsing if unavoidable
- Other domain modules

Forbidden:

- `PyQt6`
- `playwright`
- `xlwings`
- `keyring`
- Browser/network side effects
- UI widgets

Current candidates:

- `lark_pro/schema.py`
- `lark_pro/filter_terms.py`
- `lark_pro/amount_classifier.py`
- `lark_pro/cost_code.py`
- `lark_pro/cost_logic.py`
- `lark_pro/cost_rollup.py`
- `lark_pro/project_map.py`
- `lark_pro/split_engine.py`
- `lark_pro/contract_engine.py`

### `persistence`

Allowed:

- SQLite
- Domain data types

Forbidden:

- Qt widgets
- Browser automation
- Workbook UI state

Current candidates:

- `lark_pro/db.py`

### `io`

Allowed:

- Excel/CSV reading and writing
- `openpyxl`
- `xlwings` in isolated workbook helpers
- Domain and persistence modules

Forbidden:

- UI widgets
- `MainWindow` state

Current candidates:

- `lark_pro/loader.py`
- `lark_pro/services/local_save.py`
- `lark_pro/workers/xlwings_helpers.py`
- workbook merge helpers currently embedded in `CostFlow.py`

### `integrations`

Allowed:

- Network/browser/cloud dependencies
- Playwright
- Feishu/Lark API calls
- Ramp export/download automation
- AI/cloud/translation providers

Forbidden:

- Direct PyQt widget manipulation
- Direct `MainWindow` access

Current candidates:

- Lark refresh workers in `CostFlow.py`
- Ramp refresh worker in `CostFlow.py`
- `DownloadWorker` in `CostFlow.py`
- `lark_pro/services/ai.py`
- `lark_pro/services/cloud.py`
- `lark_pro/services/data_sources.py`
- `lark_pro/services/translate.py`

### `workers`

Allowed:

- Thin `QThread` shells
- Signal definitions
- Calls into `domain`, `io`, `integrations`, or `services`

Forbidden:

- Business logic that can be tested without Qt
- Direct widget mutation

Current candidates:

- `LarkProLoadWorker`
- `WorkbookRecalculateWorker`
- `SplitPrecomputeWorker`
- `AIAnalyzeWorker`
- `DataSourceImportWorker`
- `TranslationWorker`

### `views`

Allowed:

- PyQt widgets
- Display-only logic
- Presenter output types

Forbidden:

- Browser automation
- Workbook merge side effects
- SQLite writes except through controller callbacks

Current candidates:

- Existing `lark_pro/views/*`

### `app/controllers`

Allowed:

- Orchestration
- Wiring UI events to services
- Owning mutable app state during transition

Forbidden:

- Low-level business algorithms
- Raw browser/xlwings logic

Current candidates:

- `MainWindow` method clusters listed in `mainwindow_method_map.md`

## Compatibility Strategy

### Imports

When moving a module, keep a re-export shim at the old path for at least one refactor wave:

```python
from lark_pro.domain.amount_classifier import *
```

Only remove shims after:

- Static search shows no old imports.
- CodeGraph callers/callees show no old path dependency.
- Tests pass.

### Feature Flags

Keep `USE_NEW_PIPELINE` and `USE_NEW_GRID` until the dead-code decision gate is explicitly closed. Any migration must preserve current behavior for the default values:

```python
USE_NEW_PIPELINE = True
USE_NEW_GRID = True
```

### Legacy Adapter

Do not remove `_record_to_legacy_dict` until `DownloadWorker` and all export/download paths can consume `lark_pro.schema.Record` directly.

Target adapter module:

```text
lark_pro/app/legacy_adapter.py
```

### Tests

Before moving a module, add or update tests at the current path. Then move code and keep the tests unchanged unless import compatibility is intentionally changed.

## Migration Order

1. Test pure domain behavior.
2. Move no-side-effect domain modules behind shims.
3. Move persistence and IO modules.
4. Move thin worker wrappers.
5. Move controllers out of `MainWindow`.
6. Move browser/download integrations.
7. Remove legacy fallback only after product confirmation.

## Done Criteria For A Moved Module

- Tests cover the moved behavior.
- Old import path either still works through a shim or has no callers.
- `python -m unittest discover -s . -p "test_*.py"` passes.
- `python -m compileall -q .` passes.
- `codegraph sync` completes and callers/callees do not show unexpected cycles.

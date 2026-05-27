# Dead-Code Decision Gate

This gate records what can and cannot be removed after the audit-first work. It intentionally separates static evidence from product/runtime confirmation.

## Current Decision

No legacy code is deleted in this batch.

Reason: `USE_NEW_PIPELINE` and `USE_NEW_GRID` are still present as explicit rollback flags, and some legacy structures still support active workflows such as downloads and hidden-table compatibility. Removing them requires a product/runtime decision, not only static evidence.

## Feature Flag Confirmation

Current defaults in `CostFlow.py`:

```python
USE_NEW_PIPELINE = True
USE_NEW_GRID = True
```

Observed behavior:

- `USE_NEW_PIPELINE=False` still routes through `ExcelLoadWorker`.
- `USE_NEW_GRID=False` still exposes legacy table/ribbon fallback code.
- Even with `USE_NEW_GRID=True`, the hidden legacy `RecordTableModel` and `all_records`/`filtered_records` are still maintained for compatibility.

Decision before deletion:

- If rollback support is still required, keep fallback classes and no-op shims.
- If rollback support is no longer required, remove in a separate PR with tests and smoke checks.

## External Script Confirmation

Repository-local static search found no active imports for these candidates:

- `LegacyMainWindow`
- `DoorFilterWidget`
- `ClickLineEdit`
- `lark_pro.workers.xlwings_helpers`
- `lark_pro.workers.project_refresh`
- `has_legacy_comma_separator`

Limit:

- This does not prove that no external script imports them.
- Before deleting, search user scripts, scheduled tasks, shortcuts, packaging specs, and any deployment copy outside this repository.

## High-Confidence Static Candidates

### `LegacyMainWindow`

Evidence:

- Defined in `CostFlow.py`.
- `__main__` instantiates `MainWindow()`.
- Repository search finds no constructor call or import.

Deletion gate:

- Confirm no external script imports `LegacyMainWindow`.
- Confirm `USE_NEW_GRID=False` fallback is not needed.

### `DoorFilterWidget` and `ClickLineEdit`

Evidence:

- `ClickLineEdit` is only used by `DoorFilterWidget`.
- Repository search finds no `DoorFilterWidget(` constructor call.
- Current comments indicate door-number filtering was removed from active flow.

Deletion gate:

- Confirm no plan to restore the old door-filter UI.
- Remove any dead `door_tokens` preparation only after confirming no downstream download/export dependency.

### Empty Combo Shim Methods

Candidates:

- `add_combo_condition_row`
- `remove_combo_condition_row`
- `combo_conditions`
- `selected_combo_fields`

Evidence:

- Current comments say the old combo UI was removed.
- Static search finds no callers for the first three.

Deletion gate:

- Confirm no Qt signal or external plugin calls these methods dynamically.

### `lark_pro/workers/project_refresh.py`

Evidence:

- Static search finds no app import.
- It imports `Lark_Downloader_Pro`, but the current entry file is `CostFlow.py`.
- Startup exposes project refresh language, but worker creation currently does not wire this module.

Decision:

- Do not delete without product confirmation. This may be an unfinished feature rather than abandoned code.
- If the feature is wanted, fix and test it instead of deleting it.

### `lark_pro/workers/xlwings_helpers.py`

Evidence:

- Static search finds no repository import.
- Similar `unhide_all` / `full_rebuild` behavior exists inline in `CostFlow.py`.

Deletion gate:

- Confirm no external script imports this helper.
- Prefer moving inline workbook helpers into `io/workbook_merge.py` first, then delete the orphan.

### `has_legacy_comma_separator`

Evidence:

- Defined in `lark_pro/filter_terms.py`.
- Repository search finds no callers.

Deletion gate:

- Safe after confirming no migration/import script uses it.

## Required Checks Before Any Deletion PR

1. Run `python audit_code.py` and inspect `code_audit_report.txt`.
2. Run repository search for the exact symbol and constructor form.
3. Run CodeGraph callers/callees for the symbol.
4. Confirm feature-flag policy with the product owner.
5. Confirm no external scripts import the candidate.
6. Add or update tests covering the active replacement path.
7. Run:

```powershell
python -m unittest discover -s . -p "test_*.py"
python -m compileall -q .
& "C:\CodeGraphTool\node_modules\.bin\codegraph.cmd" sync
& "C:\CodeGraphTool\node_modules\.bin\codegraph.cmd" status
```

## Current Outcome

This batch completes the dead-code gate by documenting static evidence and blocking conditions. Actual deletion is intentionally deferred until the rollback and external-script questions are answered.

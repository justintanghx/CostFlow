# Sync investigation — 2026-07-02

## Runtime context checked

- Installed app: `C:\Users\thuai\AppData\Local\CostFlow\current\CostFlow.exe`
- Installed version observed: `2.1.19`
- Live DB: `C:\Users\thuai\AppData\Roaming\CostFlow\costflow.db`
- DB schema observed: `schema_meta.version = 31`
- Perf log: `C:\Users\thuai\AppData\Roaming\CostFlow\logs\perf.log`
- Source baseline for this fix: `origin/main` commit `521f96e`, branch `codex/sync-idle-precheck-cell-state`

## Root cause

`SyncEngine.pull()` returned immediately when `SYNC_IDLE_PRECHECK` and the server
RPC `cf_any_changes` said no mirror-table changes existed.

That RPC only covers `MIRROR_ENTITIES`. In the default V31 setup,
ordinary grid cell edits still use Lane A `cell_state`
(`CloudClient.pull_remote_changes`) unless `COSTFLOW_CELL_STATE_MIRROR=1`.
So a remote user editing only cells could leave mirror tables idle; the client
would set `idle_skipped=True` and skip the whole pull before `cell_state`,
source-batch, and audit lanes ran.

This matched the observed perf log pattern:

```text
sync.tick.end ... idle_skipped=True applied=0 source_applied=0 split_applied=0
```

## Fix

`idle_skipped=True` now means only the `MIRROR_ENTITIES` pull loop is skipped.
The same online pull still continues through:

- `SourceSyncService.pull()`
- `AuditSyncService.pull()`
- Lane A `CloudClient.pull_remote_changes()` for `cell_state`

`sync_driver` perf logs now include `cell_state=<n>` so remote cell-only edits
are visible in logs even when `applied=0`.

Additional Lane A hardening:

- `.gte(last_pull)` is still used so boundary rows are not missed.
- If that boundary row is already present locally with the same value and
  timestamp, the pull treats it as an idempotent replay and does not rewrite or
  count it. This prevents repeated visible "download" ticks and unnecessary WAL
  churn.
- If a non-user local value has a newer timestamp than the remote row, the
  remote row is treated as stale and cannot roll the local value back.

## Verification

- Targeted sync suite: `83 passed`
  - `tests/test_sync_engine.py`
  - `tests/test_sync_driver.py`
  - `tests/test_source_sync.py`
  - `tests/test_audit_sync.py`
  - `tests/test_audit_fixes.py`
  - `tests/test_cell_state_clock.py`
  - `tests/test_sync_entity_flow.py`
- `python scripts/gen_docs.py --check`: passed
- `python -m ruff check tests\test_sync_engine.py tests\test_sync_driver.py`: passed
- `python -m compileall -q costflow\services\sync_engine.py costflow\services\sync_driver.py`: passed
- `git diff --check`: passed
- Full `powershell -ExecutionPolicy Bypass -File scripts\check.ps1`: passed
  - pytest: `2485 passed, 35 warnings, 15 subtests passed`
  - structured pytest report: `tests=2500 failures=0 errors=0`
  - tests ruff + format: passed
  - `gen_docs --check`: passed
  - final line: `All gating checks passed.`

Entity-style offline drills added in `tests/test_sync_entity_flow.py`:

- two SQLite "machines" syncing a cell-only edit through `SyncEngine` while
  `idle_skipped=True`
- a second pull of the same `.gte` boundary row is a no-op (`cell_state=0`)
- 1,205 remote `cell_state` rows page through without omission while mirror
  tables stay skipped
- imported source batches still pull and replace `flow_transactions` while
  mirror tables stay skipped
- audit rows still pull into `audit_log` while mirror tables stay skipped
- a stale remote row cannot overwrite a newer local cloud value
- a conflicting remote user edit is logged to `conflict_log` without
  overwriting the local edit

The earlier full `scripts/check.ps1` run exposed three unrelated gate blockers;
they were resolved in the same branch so the sync fix can go through the normal
quality gate:

- added English i18n labels for `下载链接` and `预览链接`
- isolated Ollama "no bundle" tests from this machine's real
  `%APPDATA%\CostFlow\bundles`
- aligned the summary-bar pending-cost test with the current 2026-06-26
  `summary_pending_cost` summation contract instead of changing business logic
- aligned local `scripts/check.ps1` with GitHub CI by validating pytest through
  `report.xml` + `scripts/ci_check_pytest.py`, so a Windows/Py3.14 Qt teardown
  exit-code glitch after all tests passed no longer makes the local gate
  falsely red

## Local cleanup performed

- Moved old root DB backup files from
  `C:\Users\thuai\AppData\Roaming\CostFlow\` to
  `C:\Users\thuai\AppData\Roaming\CostFlow\backups\manual_archive_20260702_syncfix\`
- Renamed old D-drive Inno residue from
  `D:\Program Files (x86)\CostFlow` to
  `D:\Program Files (x86)\CostFlow.old-inno-20260702`

No live DB/WAL/SHM files, logs, current Velopack package, or installed app files
were deleted or moved.

## Live cloud validation status

No production Supabase write was performed in this investigation. The offline
entity drills use two real SQLite `Database` instances and the real sync engine
with an in-memory PostgREST fake, which verifies ordering, paging, stale-row
protection, conflict logging, source-batch pull and audit pull without touching
company cloud data.

A safe live smoke test should be run only with owner approval and should use a
throwaway cell key/project key or a dedicated test organization so it can verify:

- client A writes one cell edit and pushes it
- client B pulls while `cf_any_changes` reports no mirror-table work
- B shows the new value and logs `cell_state=1` even if `idle_skipped=True`
- a second B pull logs `cell_state=0` for the same boundary row
- an older remote timestamp cannot overwrite a newer local cloud value

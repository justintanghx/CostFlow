# Quality Gate Review - 2026-07-02

## Current result

The full local gate now passes through `scripts/check.ps1`.

- Latest wall-clock pytest time observed: `0:43:58`
- Pytest text summary: `2485 passed, 35 warnings, 15 subtests passed`
- Structured junit report: `tests=2500 failures=0 errors=0`
- Follow-up gates: `ruff check tests`, `ruff format --check tests`, and
  `python scripts/gen_docs.py --check` passed.

The PowerShell gate now matches GitHub CI: pytest writes `report.xml`, then
`scripts/ci_check_pytest.py` decides pass/fail from failures/errors. This keeps
real failures red while tolerating the known Windows/Py3.14 Qt teardown exit-code
glitch after all tests passed.

## Why it is slow

The suite is not dominated by sync tests. It is dominated by integration-style
Qt/MainWindow coverage and tests that repeatedly build windows, load synthetic
data, warm caches, route edits, and exercise undo/redo or version-recompute
flows.

Top file-level time from `report.xml`:

| Test file | Cases | Time |
| --- | ---: | ---: |
| `tests.test_mainwindow_smoke` | 25 | 229.88s |
| `tests.test_version_recompute` | 10 | 156.02s |
| `tests.test_undo_redo_history` | 10 | 152.87s |
| `tests.test_recognition_edit` | 10 | 106.95s |
| `tests.test_reload_fingerprint` | 8 | 96.82s |
| `tests.test_stage_b_scoped_resplit` | 9 | 94.93s |
| `tests.test_master_propagation` | 7 | 73.55s |
| `tests.test_master_editing_in_views` | 7 | 70.76s |
| `tests.test_login_gate` | 20 | 59.05s |
| `tests.test_sync_enqueue_log` | 4 | 56.29s |
| `tests.test_sync_replay_oracle` | 4 | 54.14s |

Slowest individual case observed:

- `tests.test_sync_replay_oracle::test_real_db_sync_replay` - 54.12s
- two update-helper sandbox tests - 20-23s each
- many Qt window tests - roughly 14-17s each

## Is this reasonable?

For a release gate, 40-45 minutes is defensible for this codebase because the
app is a PyQt desktop product with a large local SQLite domain model and many
cross-view contracts. The gate caught real issues in this investigation:

- a sync regression where idle precheck skipped `cell_state`
- missing English i18n labels for visible grid columns
- tests that were not isolated from the real local Ollama bundle
- a mismatch between an old pending-cost assertion and the current documented
  2026-06-26 contract
- a local check script that disagreed with CI on pytest teardown behavior

It is not reasonable as the only feedback loop for ordinary development. The
suite is too slow for every small edit, and slow Qt integration tests make it
hard to isolate failures quickly.

## Recommended improvements

1. Split the gate into tiers:
   - `quick`: pure unit tests, sync fakes, no real `MainWindow`; target under
     5 minutes.
   - `desktop`: Qt/MainWindow smoke and interaction tests; target under
     20 minutes.
   - `release`: current full gate, used before merge/release.

2. Mark slow tests explicitly with `@pytest.mark.slow` or a file-level marker,
   then add `pytest.ini` marker registration so timeout-marker warnings disappear.

3. Rework repeated `MainWindow` tests to share cheaper fixtures where safe, or
   move pure routing/formula assertions into service-level tests.

4. Keep the new entity-style sync tests: they are high value because they use
   real SQLite and the real sync engine while avoiding production cloud writes.

5. Keep junit-based pytest adjudication in both CI and local `check.ps1`; it is
   the correct signal for this PyQt/Py3.14 environment.

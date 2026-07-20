# Release Gate Waiver - 2026-07-03

> **SUPERSEDED — NO COSTFLOW 2.2.2 WAIVER**
>
> This waiver applied only to the historical recovery handoff below. It cannot
> waive, satisfy or replace any 2.2.2 gate. Do not execute its local-authority,
> production-repair or release instructions. CostFlow 2.2.2 follows
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md):
> focused checks during Phase 2, then one real full quality gate on the
> release-final H in Phase 8. A RED or missing gate cannot be converted to
> GREEN by waiver.

## Decision

Full local quality gate is **waived** for this CostFlow cloud-ready sync recovery
handoff.

This means the following command was intentionally not run for this handoff:

```powershell
powershell -File scripts/check.ps1
```

## Reason

The current full gate routinely takes close to one hour or longer on this
machine. For this production recovery cycle, the owner explicitly approved
skipping the full gate and replacing it with targeted sync validation plus
real-machine acceptance testing.

This waiver does not mean the release is fully validated. It means the release
must be treated as a candidate/internal rollout until the listed acceptance tests
are completed on real machines.

## Targeted Validation Completed

The following focused checks were completed after the production recovery and
local-rescue implementation:

```powershell
python -m py_compile costflow\db.py costflow\services\sync_engine.py costflow\services\business_edit_service.py costflow\services\local_rescue_service.py costflow\views\local_rescue_dialog.py costflow\app\main_window.py

python -m pytest tests\test_local_rescue_service.py tests\test_db.py::DatabaseLightTest::test_sync_queue_writes_pending_items_and_tracks_status -q

python scripts\gen_docs.py --check
```

Observed result:

- Python compile check passed.
- Targeted rescue/sync queue tests passed: `3 passed`.
- Generated documentation check passed.
- CodeGraph sync completed and reported already up to date.

Focused lint result:

```powershell
python -m ruff check costflow\services\local_rescue_service.py costflow\views\local_rescue_dialog.py costflow\services\business_edit_service.py tests\test_local_rescue_service.py
```

Observed result:

- Focused lint passed.

Known limitation:

- Broader `ruff --select F` over large legacy files still reports pre-existing
  unused imports/variables in `costflow/app/main_window.py` and `costflow/db.py`.
  These were not mass-fixed in this recovery change to avoid mixing unrelated
  cleanup into a production data/sync recovery.

## Production Recovery Scope Completed

Production PostgreSQL was backed up before changes.

The local machine was treated as authoritative only for the approved recovery
scope:

- Project information views:
  - `cloud_project_master`
  - `cloud_project_profile`
- Project `S0042` / 560 Madrone:
  - `split_rows`
  - `cloud_cost_code_overrides`
  - `cloud_project_cost_overrides`
- Project `S0054` / 61 Irving:
  - `split_rows`
  - `cloud_cost_code_overrides`
  - `cloud_project_cost_overrides`

Explicitly excluded from whole-table overwrite:

- contract ledger
- source cache
- `flow_transactions`
- `cloud_source_batches`

Read-only production verification after recovery matched the expected local row
counts and project totals for the approved scope.

## Required Real-Machine Acceptance Tests

Before treating the package as the official team release, complete these tests
on at least two real machines and two different accounts.

1. Admin/current owner machine
   - Open the new build.
   - Confirm project 560 shows the restored latest data.
   - Confirm project 61 shows the restored latest data.
   - Confirm project information view contains the owner's latest additions and
     edits.

2. Another normal editor account
   - Open the new build.
   - Sync/pull.
   - Confirm project 560 and 61 match the owner machine for the approved scope.
   - Edit a project that this user is responsible for.
   - Confirm only that real edit is queued/synced, not old local cache rows.

3. Read-only/test account
   - Open the new build with the read-only/test account.
   - Pull/switch projects/refresh views.
   - Confirm no source push or business write is generated.

4. Local rescue workflow
   - On a non-admin machine with old local edits, open `本地数据救援...`.
   - Scan and submit one project rescue request.
   - Sync the request.
   - On the admin machine, pull the request.
   - Approve or reject it.
   - After approval, sync accepted rows and confirm other machines converge after
     pull.

5. Conflict/stale-write behavior
   - Two editor accounts edit the same project-scoped item.
   - First synced edit reaches cloud.
   - Later stale edit must not silently overwrite cloud data.
   - The losing local value must be visible as a conflict/rescue draft path.

## Release Instruction

The packaging window may proceed without running the full gate only if this file
is included in the handoff and the release is labeled internally as:

```text
Full quality gate waived; targeted sync validation + real-machine acceptance required.
```

If real-machine acceptance fails, do not promote the package to official team
release. Fix the failure, rerun the targeted sync checks, and repeat acceptance.

## Follow-Up Quality Gate Work

The full gate should be split after this release cycle. Recommended tiers:

- `check-fast.ps1`: pure unit tests, docs check, focused lint; target under 8 minutes.
- `check-sync.ps1`: sync engine, source row delta, outbox, conflict, rescue; target under 15 minutes.
- `check-ui-smoke.ps1`: PyQt startup and key UI entry smoke tests.
- `check-full.ps1`: current full release gate.
- `check-release.ps1`: full gate plus package/version checks.


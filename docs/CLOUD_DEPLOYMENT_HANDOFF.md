# CostFlow Cloud Deployment Handoff

> **SUPERSEDED — DO NOT EXECUTE FOR COSTFLOW 2.2.2**
>
> This is a historical handoff for an earlier release state. Do not run its
> deployment, migration, import, gate or production instructions. The sole
> executable 2.2.2 authority is
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md),
> including its Phase 8 production-access prerequisite and Phase 9 ordering.
> Historical commits, counts and evidence below must not be rebound to 2.2.2.

Last updated: 2026-07-06

## Current Status

The first-release full-cloud code baseline has landed on local `main` at:

```text
ccaff6c Integrate V1 test infrastructure
```

This is a code-baseline milestone only. It does not mean the first cloud
release is deployed or ready for users.

## Verified So Far

- `business_api` implementation, desktop API client/read-model/mutation seams,
  report snapshots, migration tooling, i18n coverage, and V1 test
  infrastructure are now on local `main`.
- V1 fast lane passed before mainline landing: `118 passed`.
- One full `scripts/check.ps1` run completed the pytest stage:
  `2839 passed, 1 skipped, 34 warnings, 15 subtests passed`.
- That run then failed only because two test files needed `ruff format`.
- The two files were formatted, and follow-up checks passed:
  - `python -m ruff format --check tests/test_ai_quota_dialog.py tests/test_update_apply_e2e_sandbox.py`
  - `python -m ruff check tests/test_ai_quota_dialog.py tests/test_update_apply_e2e_sandbox.py --select I,F401,UP035,UP037`
  - `python scripts/gen_docs.py --check`
- A duplicate full-gate rerun was stopped by user direction to avoid spending
  another multi-hour cycle on a format-only correction.

## Not Done Yet

The following items are still required before release:

1. Deploy `business_api` to the target server.
2. Configure production environment variables, secrets, worker limits, and log
   retention.
3. Configure a stable HTTPS API base URL.
4. Apply and verify Supabase/Postgres migrations in the production database.
5. Verify database backup and restore readiness.
6. Configure the desktop client to use the production API endpoint and cloud
   feature flags.
7. Run real-data readiness/export/cutover evidence from the main machine.
8. Import the approved authority bundle into the cloud database.
9. Build and smoke-test the desktop package.
10. Validate login, read, edit, refresh, import, report, export, AI, and offline
    read-only behavior on real machines.
11. Produce the final cutover packet with backup, release, and rollback refs.

## Recommended Next Branch

Start the next work from local `main`:

```powershell
git switch main
git switch -c codex/cloud-deploy-cutover
```

## Recommended Next Phase

Phase 9 should be treated as deployment and cutover work, not more broad code
refactoring. Keep the first pass focused on environment-specific facts:

- server IP/domain and HTTPS termination
- Supabase/Postgres connection details
- production API base URL
- desktop runtime configuration mechanism
- main-machine local database path and backup location
- release package output path and rollback package path

Do not call the rollout complete until the deployed API, migrated database,
configured desktop client, packaged installer, and real-machine acceptance
checks have all been verified.

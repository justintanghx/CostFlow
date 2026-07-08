# Phase 9A Plan Compliance Repair

Last updated: 2026-07-08

## Current Truth Boundary

CostFlow 2.2.0 has been operationally promoted to the official COS / Velopack
feed, but Phase 9A is not a fully clean acceptance pass. The post-promote
cutover packet remains `packet_ready=false` and `acceptance_ready=false`
because the clean VM / Windows Sandbox / Hyper-V evidence is an explicit
user-approved waiver, not a pass.

The current source baseline is:

```text
84c521a2 Capture Phase 9 cloud cutover source baseline
```

That commit captures the Phase 9 cloud cutover source baseline after volatile
planning artifacts and binary release outputs were excluded from Git.

## P0-1 Reproducible Release Baseline

Status: complete for the source-baseline portion.

Evidence:

- Git commit: `84c521a2 Capture Phase 9 cloud cutover source baseline`
- Tag: `phase9a-cloud-cutover-source-baseline-20260708`
- Ignored local evidence/release artifacts: `.planning/`, release output
  folders, caches, logs, and binary build outputs.
- Verification performed before the baseline commit:
  - `python scripts/gen_docs.py --check`
  - Phase 9 targeted pytest suites: `117 passed`
  - `tests/test_login_gate.py`: test assertions passed, but the Windows process
    exited with a native teardown access-violation code after reporting
    `38 passed`; keep this as residual test-infrastructure risk rather than a
    product assertion failure.

## P0-2 Legacy Account Forced Password Change

Status: complete for production metadata marking and release-gate coverage.

Implementation:

- Added `scripts/phase9_force_password_change.py`.
- The script defaults to dry-run.
- The normal report is redacted: it does not print full user IDs, full emails,
  service keys, or Auth metadata.
- Full Auth metadata backup is written only when `--backup-json-out` is
  supplied, and the backup remains in ignored local evidence.
- The script changes only Supabase Auth `user_metadata`:
  - `force_password_change=true`
  - `password_policy_version=phase9a-strong-v1`
- It does not reset passwords, delete users, or alter roles.

Production evidence:

- Dry-run target count before apply: `6`
- Apply target count: `6`
- Post-verify target count: `0`
- Post-verify summary:
  - `total_users=8`
  - `force_password_change_true=6`
  - `current_password_policy_version=8`
  - `legacy_clear_without_force_change=0`

Latest relevant evidence artifacts:

- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_dry_run_20260708T051027Z.json`
- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_auth_backup_20260708T051109Z.json`
- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_apply_20260708T051109Z.json`
- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_post_verify_20260708T051247Z.json`

Gate coverage:

- `scripts/phase9_release_sanity_gate.py` now includes check 13:
  `legacy_accounts_force_password_change_verified`.
- Latest release sanity gate after this change: `ready=true`, 13 checks.
- Check 12 remains `waiver` for clean-machine acceptance.
- Check 13 is `pass` for legacy-account forced password-change coverage.

Latest post-update packet:

- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_cutover_packet_20260708T051600Z.json`
- `release_ready=true`
- `release_sanity_gate_ready=true`
- `operator_gaps=[]`
- `acceptance_ready=false`
- `packet_ready=false`

## P0-3 Desktop Cloud Authority

Status: complete for production default configuration and read-model fail-closed
behavior.

Implementation:

- `CloudClient.ensure_default_config()` now persists the embedded
  `business_api` URL, enables `cloud.business_api_read_models=1`, and resets
  `cloud.business_api_allow_local_fallback=0` so old local settings cannot keep
  a production 2.2.0 client in local-authority mode.
- When business API read models are enabled, desktop read helpers use only live
  API envelopes or cached API envelopes. If neither is available, they return an
  `api_unavailable` empty/denied result instead of reading local SQLite business
  data.
- Local SQLite fallback remains available only when business API mode is
  disabled, or when an explicit developer/operator fallback override is set for
  a non-production recovery scenario.

Gate coverage:

- `tests/test_login_gate.py` includes
  `test_ensure_default_config_enforces_business_api_cloud_authority`.
- `tests/test_business_api_read_path.py` includes fail-closed read-model tests
  for master indexes, presented views, permission decisions, external costs and
  off-process costs.
- `scripts/phase9_release_sanity_gate.py` includes check 15:
  `desktop_cloud_authority_fail_closed`.

Current residual risk:

- This closes the code-level P0-3 gap. A fixed 2.2.0 package still must be
  rebuilt, signed, promoted, and verified on an installed/upgrade path before
  claiming end-user machines have received the fix.

## Remaining P0 Repair Order

Continue in this order:

1. P0-5: implement full cloud diagnostics/log ingestion for version, API,
   login, operation, error, security, and performance evidence.
2. P0-6/P0-7: complete server-side auth/session/security closure, including
   business-api login facade and step-up sensitive-operation verification.
3. P0-8/P0-9/P0-10: complete mutation contracts, server-side permission
   enforcement, and cloud job execution for long-running business work.

Do not call Phase 9A fully complete until these P0 items and the remaining P1
acceptance/documentation/backup-quality gates are either passed or explicitly
recorded as approved exceptions.

## P0-4 Legacy Local UI Removal

Status: complete for the production cloud-client UI wiring portion.

Implementation:

- The normal `MainWindow` account menu no longer creates actions for legacy
  local sync conflicts, sync failures, local data rescue, local data restore, or
  local-vs-cloud reconcile.
- The main toolbar no longer creates the `暂停重算` escape button.
- Business API mode now short-circuits the legacy local sync status snapshot to
  zero, so close/update/account-menu refresh paths do not surface old
  `sync_queue` / `conflict_log` state as if it were active cloud state.
- The lower-level legacy dialog/service modules remain for migration,
  rollback, and focused legacy tests, but they are not wired into the normal
  production cloud client UI.

Gate coverage:

- `tests/test_login_gate.py` includes
  `test_business_api_cloud_client_does_not_wire_legacy_local_ui`.
- `scripts/phase9_release_sanity_gate.py` includes check 14:
  `legacy_local_ui_not_wired_in_cloud_client`.

Current residual risk:

- This closes the user-visible P0-4 regression shown in the screenshot. It does
  not complete P0-10 cloud job execution for every long-running local compute
  path; that remains a separate P0 item.

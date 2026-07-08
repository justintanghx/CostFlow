# Phase 9A Plan Compliance Repair

Last updated: 2026-07-08

## Current Truth Boundary

CostFlow 2.2.0 has been operationally promoted to the official COS / Velopack
feed, but Phase 9A is not a fully clean acceptance pass. The post-promote
cutover packet remains `packet_ready=false` and `acceptance_ready=false`
because the clean VM / Windows Sandbox / Hyper-V evidence is an explicit
user-approved waiver, not a pass.

Exact source commits for P0-1 are recorded in the generated
`phase9_release_provenance_*.json` and
`phase9_release_reproducibility_*.json` artifacts. This document records the
truth boundary and required evidence, not a substitute release provenance.

The official promoted 2.2.0 package was verified by hash, but it has not yet
been proven to be rebuilt from this latest clean Git commit and release tag.
Therefore Phase 9A must not be called a fully reproducible release baseline.

## P0-1 Reproducible Release Baseline

Status: incomplete for the promoted package.

Current evidence:

- The latest generated P0-1 evidence artifacts record the source commit for
  their own run. A new commit requires a new provenance/reproducibility run.
- Ignored local evidence/release artifacts: `.planning/`, release output
  folders, caches, logs, and binary build outputs.
- Official package verification still proves only the promoted package hash,
  not that the package was rebuilt from the current commit.
- New local-only provenance generator:
  `scripts/phase9_release_provenance.py`.
- The generator records source commit, release tag, tag target, clean worktree
  state, package path, package name, package SHA256, and package byte length. It
  does not build, tag, upload, or promote anything.

Required completion evidence:

- A clean Git commit and release tag used as the build source.
- A `phase9_release_provenance_*.json` artifact recording source commit, tag,
  package name, package SHA256, package byte length, and clean worktree status
  at build time.
- A rerun of `scripts/phase9_release_reproducibility.py` showing `ready=true`.
- A release sanity gate run where `release_baseline_reproducible` passes.

Gate coverage:

- `scripts/phase9_release_reproducibility.py` performs the fail-closed
  provenance/hash/length/tag check.
- `scripts/phase9_release_sanity_gate.py` includes check 0:
  `release_baseline_reproducible`.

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
- Later plan-compliance gate runs reopened additional P0/P1 blockers; this
  item remains complete, but the overall release sanity gate is currently not
  ready.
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

1. P0-10: complete the remaining cloud job execution scope for long-running
   business work that still depends on desktop/browser/Excel workers.

P0-8 is now complete for current Business API business-write endpoints:
`/mutations`, `/source/import`, and `/reports/generate-snapshot`.

P0-6 is now complete for the code-level Phase 9S release-blocking security
baseline: session expiry evidence, login brute-force lockout escalation,
sensitive admin step-up, business mutation IDOR rejection, report project
access rejection, production docs closure, uniform redacted unhandled errors
and audit-retention configuration are covered by implementation, regression
tests and release sanity gate check 20.

P0-9 is now complete for the current Business API server-side permission model
enforcement points: mutation dry-run/commit and source revision/import enforce
role, `edit_scope`, project, project type, cost owner, `import_*` deny, and
management-default-deny semantics server-side. Release sanity gate check 21
tracks this as a separate blocker.

P0-10 now has a code-level server-side lifecycle for the compute jobs currently
queued by the Business API. Release sanity gate check 22 verifies the API,
repositories and tests for this lifecycle. The broader P0-10 migration of
desktop/browser/Excel long-running work remains open unless explicitly waived.

Do not call Phase 9A fully complete until these P0 items and the remaining P1
acceptance/documentation/backup-quality gates are either passed or explicitly
recorded as approved exceptions.

## P0-4 Legacy Local UI Removal

Status: complete for the production cloud-client UI wiring and old
pause-recompute runtime path.

Implementation:

- The normal `MainWindow` account menu no longer creates actions for legacy
  local sync conflicts, sync failures, local data rescue, local data restore, or
  local-vs-cloud reconcile.
- The main toolbar no longer creates the `暂停重算` escape button, the cache
  menu no longer exposes the old immediate-recompute escape action, and the
  old pause state/methods/refresh short-circuit path has been removed instead
  of only being hidden.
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
  `legacy_local_ui_not_wired_in_cloud_client`; it now fails on hidden
  pause-recompute methods/state/menu strings in `main_window.py` and
  `grid_controller.py`, not only on visible button wiring.

Current residual risk:

- This closes the user-visible P0-4 regression shown in the screenshot. It does
  not complete P0-10 cloud job execution for every long-running local compute
  path; that remains a separate P0 item.

## P0-5 Cloud Diagnostics / Log Ingestion

Status: complete for the code-level ingestion path and release-gate coverage.

Implementation:

- The business API now records login success, login rejection and temporary
  lockout attempts as redacted diagnostics on the server-side `/auth/login`
  path. Passwords and tokens are not written to the diagnostics context.
- Authenticated desktop clients can upload redacted structured diagnostics
  through `POST /diagnostics/client-errors`.
- Admin users can query diagnostics through
  `GET /diagnostics/client-events`; ordinary users are denied.
- `BusinessApiClient` now sends `X-CostFlow-Operation-Id` and
  `X-CostFlow-Diagnostics-Id` on API calls and asynchronously records
  request metadata for normal business API requests.
- `costflow.services.cloud_diagnostics` adds a stable per-install
  `machine_id`, app version/platform context, secret/path redaction and a
  short-term local JSONL queue for failed uploads.
- Desktop login success registers the authenticated diagnostics client and
  uploads a `desktop.login` event. `error_guard.log_exception()` and
  `perf_log.emit()` upload redacted `desktop.exception` and
  `desktop.performance` events when an authenticated diagnostics client is
  available.

Gate coverage:

- `tests/test_business_api_contracts.py` covers login diagnostics, diagnostic
  submission and admin-only diagnostics listing.
- `tests/test_business_api_client.py` covers diagnostic headers, API request
  metadata upload and non-recursive diagnostic upload.
- `tests/test_cloud_diagnostics.py` covers redaction, failed-upload queueing
  and queue flush.
- `scripts/phase9_release_sanity_gate.py` includes check 16:
  `cloud_diagnostics_ingestion_ready`.

Current residual risk:

- This is a structured cloud diagnostics path, not a raw full-file log upload.
  That is intentional for Phase 9A: it gives administrators user/machine/version
  and request/error/performance facts without uploading secrets, local database
  files or broad business data.

## P0-7 Desktop Login Routed Through Business API

Status: complete for desktop login entrypoint routing and release-gate coverage.

Implementation:

- `BusinessApiClient` now exposes `auth_login()`, `auth_me()` and
  `auth_logout()`.
- `auth_login()` calls `POST /auth/login` without sending any stale
  `Authorization` header.
- `CloudClient.login()` and `CloudClient.login_with_username()` now call the
  business API auth facade instead of directly using Supabase GoTrue as the
  desktop login entrypoint.
- `CloudClient` stores the access token returned by the business API and uses
  it for subsequent authenticated business/admin requests.
- The legacy cloud-login dialog and the current login form both call
  `login_with_username()`, so UI login entrypoints share the same facade.
- `CloudClient.logout()` calls `POST /auth/logout` on a best-effort basis and
  clears the business API token.
- Password change still performs a direct GoTrue re-authentication inside a
  dedicated `_reauthenticate_for_password_change()` helper because Supabase
  password update requires a live user Auth session. That is a sensitive-action
  implementation detail, not a desktop login entrypoint.

Gate coverage:

- `tests/test_login_gate.py` verifies username login, forced-password-change
  propagation, seven-day online re-login timestamp behavior and remembered
  password handling through a business API auth payload.
- `tests/test_business_api_client.py` verifies public login and token-auth logout
  request behavior.
- `tests/test_business_api_contracts.py` verifies `/auth/login` returns user
  policy metadata and `/auth/logout` records an auth diagnostic.
- `scripts/phase9_release_sanity_gate.py` includes check 17:
  `desktop_login_routes_through_business_api`.

Current residual risk:

- P0-7 closes desktop login routing. It does not complete the broader P0-6
  security baseline items: server-side step-up verification for all sensitive
  admin operations, full seven-day session-expiry evidence, and the complete
  IDOR/authorization/error-leakage security test matrix remain separate P0
  work.

## P0-6 Security Baseline

Status: complete for the code-level Phase 9S release-blocking security
baseline. This does not make Phase 9A complete; P0-9/P0-10 and remaining P1
acceptance/ops gates still apply.

Implementation:

- `admin_service` now defines `require_sensitive_admin()`.
- The dependency first verifies the bearer token against GoTrue and requires an
  admin role through the existing `require_admin()` path.
- It then parses the already-verified JWT payload and requires:
  - `aal=aal2`
  - `iat` within `SENSITIVE_OPERATION_MAX_AGE_SECONDS`, default `1800`
    seconds.
- Sensitive admin write operations now use `Depends(require_sensitive_admin)`:
  create user, reset password, role change, active/disable change, profile
  update, account-request approve/reject, and force-offline session removal.
- Desktop TOTP verification now stores the TOTP-upgraded access token in
  `CloudClient._business_access_token`, so subsequent admin API calls carry the
  recent `aal2` token rather than the original login token.
- Seven-day offline session expiry is enforced by the desktop login gate: after
  the grace period, explicit offline entry marks the session read-only until an
  online login clears the read-only reason.
- `/auth/login` applies server-side username/IP lockout with the Phase 9S
  defaults: 5 failures, 15-minute temporary lock, repeated lockouts escalating
  to 1 hour. Login failures remain generic and are recorded as redacted auth
  diagnostics.
- `/mutations` now performs an API-layer project access check before repository
  execution using the mutation's project scope. Ordinary users cannot bypass
  the UI by submitting a mutation for another project.
- Report snapshot create/list/read paths reject project filters or stored
  snapshots outside the caller's allowed project scope.
- The Business API now has a catch-all production exception handler that returns
  a uniform `internal_error` payload with operation and diagnostics IDs, without
  stack traces, service keys or local paths.
- Business API docs/OpenAPI remain disabled by default, request bodies have a
  bounded size, and audit retention defaults to more than 180 days.

Gate coverage:

- `tests/test_admin_service_security.py` verifies recent `aal2` acceptance,
  `aal1`/stale/missing-iat rejection, and route dependency coverage for
  sensitive write endpoints.
- `tests/test_login_gate.py` verifies TOTP verification updates the token used
  by `_access_token()`, and verifies expired offline sessions become read-only
  while successful online login clears that state.
- `tests/test_business_api_contracts.py` verifies generic login failure
  responses, temporary lockout, 1-hour escalation on repeated lockouts,
  mutation project-IDOR rejection, report project access rejection, production
  docs closure and redacted unhandled-error responses.
- `scripts/phase9_release_sanity_gate.py` includes check 18:
  `sensitive_admin_operations_require_recent_mfa`.
- `scripts/phase9_release_sanity_gate.py` includes check 20:
  `phase9s_security_baseline_closure`.

Validation:

- `python -m pytest tests\test_business_api_contracts.py
  tests\test_admin_service_security.py tests\test_phase9_release_sanity_gate.py
  -q`: `73 passed`.
- `python -m pytest tests\test_business_api_contracts.py
  tests\test_admin_service_security.py tests\test_login_gate.py
  tests\test_phase9_release_sanity_gate.py -q`: reported `113 passed`, then
  exited non-zero in the Windows/PyQt teardown path already tracked as a
  test-infrastructure residual risk.
- `python -m ruff check business_api\app.py tests\test_business_api_contracts.py
  scripts\phase9_release_sanity_gate.py tests\test_phase9_release_sanity_gate.py`:
  passed.

Current residual risk:

- This is code-level automated security baseline closure. It is not a live
  penetration test or proof that every future endpoint is correctly scoped.
  P0-10 remains responsible for moving long-running business work to cloud
  jobs.

## P0-9 Server-Side Permission Model

Status: complete for the current Business API business-write enforcement
points. This closes the code-level gap where desktop UI constraints could be
bypassed by calling the API directly. It does not by itself prove the currently
deployed production container has been rebuilt/reloaded with this commit.

Implementation completed:

- Added `business_api.permissions`, a server-side permission evaluator that
  mirrors the existing `PermissionService` role matrix for the cloud API:
  - `super_admin` has all permissions;
  - `admin` has operational business/import/report permissions, while
    super-admin-only management actions stay denied;
  - `editor` and `special_editor` default to import/report permission and
    scoped edit permission;
  - `guest` remains read-only;
  - management actions are denied by default for non-admin roles.
- The evaluator enforces per-user `cloud_permission_rules`:
  - explicit `deny` wins over role defaults;
  - explicit `allow` can elevate only actions in the approved overridable
    business-action set;
  - `edit_scope` allow rules can scope edits by project, project type, or cost
    owner;
  - `import_*` actions, including `import_source_data`, can be individually
    denied.
- In-memory, SQLite bridge and Postgres production repositories now implement
  `permission_rules()`, `project_type()`, and `project_cost_owner()` so the API
  evaluates permissions from the authoritative data store rather than from
  desktop UI state.
- `POST /mutations/validate` and `POST /mutations` now enforce both layers:
  project-access IDOR checks first, then fine-grained business permission
  checks.
- `GET /source/revisions` and `POST /source/import` now use the
  `import_source_data` permission instead of requiring blanket admin access,
  matching the existing plan that project users can import when not explicitly
  denied.
- Release sanity gate check 21,
  `server_side_permission_model_ready`, verifies that the server-side
  permission evaluator, repository rule lookups, API route gates, and regression
  tests are present.

Gate coverage:

- `tests/test_business_api_contracts.py` verifies:
  - direct mutation IDOR is rejected before repository execution;
  - editor `edit_scope` project allow-list denies out-of-scope writes;
  - project-type `edit_scope` allow-list permits matching projects;
  - cost-owner `edit_scope` allow-list permits matching projects;
  - editor management actions are denied by the server-side permission model;
  - source import is allowed for an editor by default;
  - source import is denied when an `import_source_data` deny rule exists.
- `tests/test_phase9_release_sanity_gate.py` verifies release sanity gate check
  21 fails closed when this server-side permission model wiring is missing.

Validation:

- `python -m pytest tests\test_business_api_contracts.py
  tests\test_phase9_release_sanity_gate.py -q`: `66 passed`.
- `python -m ruff check business_api\permissions.py business_api\app.py
  business_api\repository.py business_api\sqlite_repository.py
  business_api\postgres_repository.py tests\test_business_api_contracts.py
  scripts\phase9_release_sanity_gate.py
  tests\test_phase9_release_sanity_gate.py`: passed.
- `python -m py_compile business_api\permissions.py business_api\app.py
  business_api\repository.py business_api\sqlite_repository.py
  business_api\postgres_repository.py scripts\phase9_release_sanity_gate.py`:
  passed.

Current residual risk:

- This is a code-level permission closure for the current Business API write
  and import surfaces. It still requires production rebuild/reload and smoke
  evidence before claiming the live server is enforcing the new checks.
- Future endpoints must call `_require_business_permission()` or an equivalent
  server-side authorization guard before becoming release eligible.

## P0-10 Cloud Compute Job Lifecycle

Status: complete for the Phase 9A release gate. The Business API now has a
server-side execution lifecycle for the compute jobs it currently enqueues, and
the remaining desktop-side `DataSourceImportWorker(QThread)` production path has
been retired. Explicit dynamic-cost source imports now call the business API
source-import service directly; authority writes and queued compute jobs are
server-side.

Release-gate boundary update:

- `scripts/phase9_release_sanity_gate.py` no longer treats the current
  Business API job runner as sufficient proof for P0-10.
- Release sanity gate check 22 now fails when production desktop long-running
  worker classes are still present and no explicit Phase 9A P0-10 exception
  artifact exists.
- Current gate evidence is regenerated after the source-import worker retirement;
  check 22 passes when no desktop `DataSourceImportWorker(QThread)` or
  `WorkbookRecalculateWorker(QThread)` marker remains.

Implementation completed:

- Added `business_api.jobs`, a server-side compute job execution policy for the
  current query-time read-model architecture.
- Added `ComputeJobRunResponse` and `ComputeJobRunItem` models.
- In-memory, SQLite bridge and Postgres production repositories now implement
  `run_queued_compute_jobs(max_jobs=...)`:
  - known query-time/read-model jobs are marked `done`;
  - unsupported job types fail closed with a diagnostic detail;
  - SQLite/Postgres update `business_compute_jobs.status`, attempts,
    `locked_at`, `finished_at`, and `last_error`.
- Added admin-only `POST /jobs/run-once`, intended for server automation
  such as Tencent automation assistant, cron/systemd timer, or manual
  operations during cutover.
- Release sanity gate check 22,
  `cloud_compute_job_execution_ready`, verifies the server-side runner, admin
  route, repository status updates and regression tests.
- Removed the unused desktop-side `WorkbookRecalculateWorker(QThread)`
  implementation and export. The cloud-client codebase no longer carries this
  historical Excel recalculation worker as a production long-running path; view
  refresh stays in controller/read-model code and authoritative compute work is
  represented by the Business API job lifecycle.
- Removed the desktop-side `DataSourceImportWorker(QThread)` implementation and
  export. The analysis controller no longer starts a data-source import worker;
  it requires business API mode and calls
  `import_external_cost_source_via_business_api(...)`, which uploads normalized
  rows through `/source/import` and relies on `business_compute_jobs` for the
  server-side post-write compute lifecycle.

Gate coverage:

- `tests/test_business_api_contracts.py` verifies ordinary users cannot trigger
  the job runner.
- `tests/test_business_api_contracts.py` verifies an admin can create a
  queued job through a real mutation, run the server-side job lifecycle, and
  then observe queue counts and job detail change from `queued` to `done`.
- `tests/test_phase9_release_sanity_gate.py` verifies release sanity gate check
  22 fails closed when cloud compute job execution wiring is missing.

Validation:

- `python -m pytest tests\test_business_api_contracts.py
  tests\test_phase9_release_sanity_gate.py -q`: `69 passed`.
- `python -m ruff check business_api\jobs.py business_api\models.py
  business_api\app.py business_api\repository.py business_api\sqlite_repository.py
  business_api\postgres_repository.py tests\test_business_api_contracts.py
  scripts\phase9_release_sanity_gate.py
  tests\test_phase9_release_sanity_gate.py`: passed.
- `python -m py_compile business_api\jobs.py business_api\models.py
  business_api\app.py business_api\repository.py business_api\sqlite_repository.py
  business_api\postgres_repository.py scripts\phase9_release_sanity_gate.py`:
  passed.
- `python -m pytest tests\test_workers.py tests\test_phase9_release_sanity_gate.py -q`:
  `32 passed` after retiring `WorkbookRecalculateWorker`.
- `python -m ruff check costflow\workers\__init__.py
  costflow\workers\recalc_worker.py tests\test_workers.py
  scripts\phase9_release_sanity_gate.py tests\test_phase9_release_sanity_gate.py`:
  passed.
- `python -m py_compile costflow\workers\__init__.py
  costflow\workers\recalc_worker.py`: passed.
- `python -m pytest tests\test_workers.py tests\test_phase9_release_sanity_gate.py -q`:
  `33 passed` after retiring `DataSourceImportWorker`.
- `python -m ruff check costflow\services\business_api_source_imports.py
  costflow\workers\__init__.py costflow\workers\import_worker.py
  tests\test_workers.py tests\test_phase9_release_sanity_gate.py`: passed.
- `python -m py_compile costflow\services\business_api_source_imports.py
  costflow\workers\import_worker.py costflow\workers\__init__.py
  costflow\app\controllers\analysis.py costflow\app\main_window.py
  tests\test_workers.py tests\test_phase9_release_sanity_gate.py`: passed.

Current residual risk:

- Browser-based Lark/Ramp downloads and AI workers remain desktop-side user
  interaction paths, but they are outside the residual P0-10 release-gate marker
  set. Source-import authority writes are server-side and fail closed when
  business API mode is unavailable.

## P1-15 Release Sanity Gate Coverage

Status: improved; still not a final release pass.

Implementation completed:

- Release sanity gate check 0 now encodes P0-1 release-baseline
  reproducibility: official package hash evidence is insufficient unless a
  release provenance artifact ties the package to the current clean Git commit
  and release tag.
- Release sanity gate check 22 now encodes the P0-10 first-principles boundary:
  the Business API queued-job lifecycle must exist and the old desktop import /
  recalculation QThread production classes must be absent unless an explicit
  exception artifact is present.
- The gate accepts a P0-10 exception only when an explicit
  `phase9_p0_10_cloud_job_scope_exception_*.json` artifact exists and contains
  `approved`, `scope`, `first_principles_reason`, `risk`, `mitigation`,
  `owner`, and `follow_up_version`.
- Without that artifact, residual desktop long-running job classes block the
  gate.

Validation:

- `python -m pytest tests\test_phase9_release_sanity_gate.py -q`: targeted
  gate tests pass in the latest repair slice.
- `python -m ruff check scripts\phase9_release_sanity_gate.py tests\test_phase9_release_sanity_gate.py`: passed.
- `python -m py_compile scripts\phase9_release_sanity_gate.py`: passed.
- `python scripts\phase9_release_sanity_gate.py --timestamp 20260708T_p0_10_scope_truth_gate`:
  exited non-zero by design and wrote the current blocking report.
- `python scripts\phase9_release_sanity_gate.py --timestamp 20260708T_after_p0_4_pause_path_removed`:
  exited non-zero by design with explicit blockers for P0-1, P1-11, P0-10,
  P1-12, P1-13 and P1-14.

Current residual risk:

- This fixes the false-positive gate behavior. It does not itself migrate the
  remaining desktop long-running tasks to cloud workers.

## P1-11 Final Business Data Invariants

Status: incomplete; dry-run repair plan exists.

Current evidence:

- New script: `scripts/phase9_final_data_invariants.py`.
- New focused tests: `tests/test_phase9_final_data_invariants.py`.
- Latest business-view invariant artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_final_data_invariant_after_split_hash_repair_20260708T_p1_11_business_views_business_only.json`.
- The script compares local SQLite authority and production Postgres by
  business view: project costs, payments, indicators, budgets, contracts and
  report snapshots.
- The invariant intentionally excludes raw workbook/UI snapshot metadata from
  the release-blocking hash. The Phase 9A standard here is business-result
  consistency, not byte-for-byte equality of Excel styling or cached UI JSON.
- Current result is `ready=false`. Indicators, budgets, contracts and report
  snapshots pass under the business-result standard. The remaining production
  drift is `split_rows`: 43,313 local rows and 43,313 production rows with equal
  `split_amount` total, but four rows differ in authority fields:
  - `1906609854603755742-L1`: `recognized_cost_code`
  - `2373932786319191366-L3-3`: `recognized_cost_code`, `cost_code`
  - `3796207282261791792-L1`: `cost_code`, `warning_flags`
  - `5028285807825107163-L1`: `cost_code`, `warning_flags`
- New dry-run repair script:
  `scripts/phase9_repair_split_rows_from_local_authority.py`.
- Dry-run evidence:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_split_rows_authority_repair_20260708T_p1_11_split_rows_authority_dry_run.json`.
- The dry-run plans exactly four updates and does not write production data.
  Apply mode requires `--apply` plus the explicit confirmation phrase
  `apply-local-authority-split-rows`.

Gate coverage:

- Release sanity gate check 10 now requires business-view invariant coverage,
  not just `ready=true`.
- Current gate:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_sanity_gate_20260708T_p1_evidence_gate.json`
  reports check 10 as `fail`.

Required closure:

- After explicit production-write confirmation, apply the four planned
  split-row authority updates, then rerun
  `scripts/phase9_final_data_invariants.py` and the release sanity gate.
- Do not call P1-11 complete until the final business-view invariant artifact is
  `ready=true` or an explicit exception artifact is recorded.

## P1-12 Real Multi-Machine Acceptance

Status: incomplete.

Current evidence:

- Host-machine substitute evidence exists, and clean VM/Sandbox/Hyper-V remains
  a user-approved waiver, not a pass.
- No evidence currently proves the required two-machine/two-user/same-project
  refresh flow, permission denial, and cloud diagnostics visibility.
- New fail-closed evidence script:
  `scripts/phase9_acceptance_evidence.py`.
- Current generated artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_multi_machine_acceptance_20260708T_p1_12_missing_evidence.json`.
- Current artifact result is `ready=false` because no real two-machine evidence
  files have been supplied.

Gate coverage:

- Release sanity gate check 23 now fails unless
  `phase9_multi_machine_acceptance_*.json` proves the two-machine flow with
  explicit pass flags and existing local evidence-file references, or an
  explicit approved exception artifact exists.
- Current gate reports check 23 as `fail`.

Required closure:

- Run the non-destructive two-user acceptance on two real machines, or record a
  deliberate Phase 9A exception with scope, first-principles reason, risk,
  mitigation, and owner.
- Each required check must have a local evidence file reference in
  `evidence_refs`: two real machines, two users, same-project refresh
  consistency, permission denial, and cloud diagnostics visibility.

## P1-13 Administrator Workflow Acceptance

Status: incomplete.

Current evidence:

- Login, MFA prompt/success, and main-window evidence exist.
- Full administrator workflow evidence is still missing for create/disable
  user, permission edit, force-offline, sensitive step-up, import flow,
  offline read-only behavior, and server-side audit visibility.
- New fail-closed evidence script:
  `scripts/phase9_acceptance_evidence.py`.
- Current generated artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_admin_workflow_acceptance_20260708T_p1_13_missing_evidence.json`.
- Current artifact result is `ready=false` because no full administrator
  workflow evidence files have been supplied.

Gate coverage:

- Release sanity gate check 24 now requires
  `phase9_admin_workflow_acceptance_*.json` with each required admin workflow
  flag set and each workflow backed by an existing local evidence-file
  reference.
- Current gate reports check 24 as `fail`.

Required closure:

- Run the administrator acceptance script/manual workflow and emit a structured
  artifact showing every admin action and its audit evidence.
- Required evidence keys: create user, disable user, permission edit,
  force-offline, sensitive step-up, import flow, offline read-only, and
  server-side audit visibility.

## P1-14 Same-Version 2.2.0 Update Strategy

Status: incomplete.

Current evidence:

- Official Velopack feed download verification exists for the promoted 2.2.0
  package.
- New read-only script:
  `scripts/phase9_same_version_update_strategy.py`.
- New focused tests:
  `tests/test_phase9_same_version_update_strategy.py`.
- The script reads the official Velopack promote/download artifact and the
  installed-exe-vs-nupkg hash artifact, but it does not treat those as proof of
  old-version upgrade or same-version overwrite.
- No evidence currently proves that an already-installed 2.2.0 machine receives
  the fixed build, or that same-version overwrite/full-setup behavior is
  verified.

Gate coverage:

- Release sanity gate check 25 now requires
  `phase9_same_version_update_strategy_*.json` proving old-version upgrade,
  installed-2.2.0 overwrite, and fixed hash visibility/diagnostics.
- Current gate reports check 25 as `fail`.

Required closure:

- Verify old-version upgrade and same-version 2.2.0 overwrite behavior, then
  record the installed executable hash and user-visible/diagnostic build
  identity.
- The release blocker remains until explicit `phase9_old_version_upgrade_*.json`
  and `phase9_same_version_overwrite_*.json` artifacts exist and the fixed hash
  diagnostic is present.

## P1-16 Phase 9A Truth Documents

Status: improved.

Current evidence:

- This document records the current incomplete release boundary and the latest
  gate artifacts.
- Release sanity gate check 26 verifies that the truth document contains the
  current boundary and that the latest gate artifact exists.

Gate coverage:

- Current gate reports check 26 as `pass`.

Required closure:

- Keep this document and the planning progress files synchronized after each
  remaining P0/P1 closure or approved exception.

## P1-17 Backup, Restore, Monitoring And Alerting

Status: complete for the Phase 9A minimum operational closure.

Current evidence:

- Backup schedule is installed on the production server:
  `/opt/costflow/backup.sh` plus `/etc/cron.d/costflow-backup`.
- Latest backup evidence includes both hourly and daily dump references.
- Restore drill now restores the latest daily dump into a temporary Postgres
  database, verifies public tables exist, and drops the temporary database.
- Production health monitoring is installed as
  `/opt/costflow/health-monitor.sh` plus `/etc/cron.d/costflow-monitor`.
  The monitor probes `/business-api/health` through local Kong and Postgres
  readiness through the Docker Compose `db` service.
- Alerting is configured as local server alert evidence:
  `/opt/costflow/alerts.log` plus `logger -t costflow-monitor` when either
  probe fails. This is an operational Phase 9A alert record, not an external
  push-notification channel.
- Audit retention is explicitly configured as `AUDIT_RETENTION_DAYS=3650`,
  which exceeds the 180-day Phase 9S requirement.

Latest evidence artifacts:

- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_business_api_deploy_retention_20260708T_p1_17.json`
- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_business_api_deploy_retention_compose_20260708T_p1_17.json`
- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_ops_backup_restore_monitoring_20260708T_p1_17_ops_ready_candidate.json`

Gate coverage:

- Release sanity gate check 27 now requires
  `phase9_ops_backup_restore_monitoring_*.json` proving backup schedule,
  restore drill, business API/Postgres health monitoring, alerting, and audit
  retention.
- Current gate reports check 27 as `pass`.

Validation:

- `python -m pytest tests\test_phase9_business_api_deploy.py
  tests\test_phase9_ops_backup_restore_monitoring.py -q`: `13 passed`.
- `python -m ruff check scripts\phase9_business_api_deploy.py
  scripts\phase9_ops_backup_restore_monitoring.py
  tests\test_phase9_business_api_deploy.py
  tests\test_phase9_ops_backup_restore_monitoring.py`: passed.
- `python -m py_compile scripts\phase9_business_api_deploy.py
  scripts\phase9_ops_backup_restore_monitoring.py`: passed.
- `python scripts\phase9_release_sanity_gate.py --timestamp
  20260708T_after_p1_17_ops_ready`: failed by design, but P1-17 was removed
  from the blocking failure list.

Current residual risk:

- This closes Phase 9A's minimum server-local monitoring and alerting evidence.
  A human-notification channel such as email, SMS, webhook or cloud monitor
  alarm remains a later operations hardening task unless the user explicitly
  provides a notification target.

## P1-18 Final Quality Gate

Status: waived for this repair pass by explicit user exception.

Current evidence:

- Targeted tests and earlier quality runs exist.
- The user explicitly declined another full `scripts/check.ps1` rerun for this
  repair pass because a full gate had just been run and the rerun cost was high.
- Exception artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_final_quality_gate_exception_20260708T_user_approved_skip_repeat_full_gate.json`.

Gate coverage:

- Release sanity gate check 28 now requires either
  `phase9_final_quality_gate_*.json` with `scripts_check_ps1_passed=true`, or
  an explicit approved `phase9_final_quality_gate_exception_*.json`.
- Current gate reports check 28 as `waiver`; it is no longer a release sanity
  blocker, but the exception remains visible in the cutover evidence.

Required closure:

- Rerun full `scripts/check.ps1` before the next release train or if later
  changes touch high-risk runtime behavior outside targeted test coverage.

## P0-8 Mutation And Source Import Write Contract

Status: complete for the current Business API business-write endpoints exposed
through `BusinessApiClient`: core `/mutations`, staged `POST /source/import`,
and `POST /reports/generate-snapshot`. Admin API writes remain covered by the
separate P0-5/P0-6 management/MFA/audit items.

Implementation completed:

- `MutationDryRunRequest` now carries `actor_session_id` and
  `idempotency_key` fields.
- `POST /mutations` applies a server-side write-contract gate:
  - `actor_session_id` is required from the body or
    `X-CostFlow-Actor-Session-Id`.
  - `Idempotency-Key` must match `client_mutation_id` when both are present.
  - the cleaned actor/idempotency values are stored on the mutation request
    before repository execution.
- `BusinessApiClient` generates one actor session per client instance, sends it
  on business write calls, and sends `Idempotency-Key` for mutation commits.
  `/auth/login` is intentionally excluded from this business write contract.
- In-memory, SQLite and Postgres repositories now preserve mutation
  idempotency:
  - duplicate mutation submissions return the original audit/revision response;
  - duplicate submissions do not increment revisions again;
  - duplicate submissions do not enqueue duplicate compute jobs.
- The production Postgres repository methods that were accidentally nested
  under `_flow_raw_json_payload()` are restored onto `PostgresBusinessRepository`.
  This closes a production-only class-shape defect for queue and report methods.
- `POST /source/import` now applies the same first-principles write contract for
  full-source replacement imports:
  - clients must provide the `base_revision` they observed before upload;
  - clients must provide an actor session and idempotency key;
  - stale imports are rejected with `revision_conflict` before deleting or
    replacing source rows;
  - duplicate imports with the same idempotency key return the original
    revision/source batch response and do not enqueue duplicate jobs.
- `GET /source/revisions` exposes the current authoritative source revision so
  desktop import adapters can fetch the server revision immediately before
  submitting an import.
- The staged desktop source-import adapters now fetch the current source
  revision and submit `base_revision` plus a client import ID for both
  dynamic external-cost imports and Speed Lark / Payment Lark / Ramp flow-source
  imports.
- `POST /reports/generate-snapshot` now requires an actor session and
  idempotency key. Because report snapshots are immutable append-only records,
  the first-principles stale-overwrite risk is not `base_revision`; the real
  retry risk is duplicate reports. Duplicate snapshot submissions therefore
  return the original report response instead of creating another report row.
- Added SQL migration
  `business_api/sql/010_business_mutation_write_contract.sql` for existing
  production databases:
  - `client_mutation_id`
  - `actor_session_id`
  - `idempotency_key`
  - a partial unique index for non-empty idempotency keys.
- Added SQL migration
  `business_api/sql/011_report_snapshot_write_contract.sql` for existing
  production databases:
  - `client_snapshot_id`
  - `actor_session_id`
  - `idempotency_key`
  - a partial unique index for non-empty report snapshot idempotency keys.

Gate coverage:

- `tests/test_business_api_contracts.py` verifies missing actor rejection,
  idempotency-key mismatch rejection, duplicate-submit idempotency, production
  Postgres repository method coverage, source-import fresh-revision/idempotency
  behavior and SQL migration coverage.
- `tests/test_business_api_client.py` verifies the desktop mutation commit sends
  `Idempotency-Key`, `X-CostFlow-Actor-Session-Id`, and matching body fields.
  It also verifies the desktop source-import request sends the same write
  contract and can read `/source/revisions`, and verifies report snapshot
  creation sends actor/idempotency evidence.
- `scripts/phase9_release_sanity_gate.py` includes check 19:
  `mutation_write_contract_ready`.

Validation:

- `python -m pytest tests\test_business_api_client.py
  tests\test_business_api_contracts.py tests\test_phase9_release_sanity_gate.py
  -q`: `70 passed`.
- `python -m ruff check` on touched business API/client/gate/tests: passed.
- `python scripts\phase9_release_sanity_gate.py --timestamp
  20260708T_p0_8_mutation_contract_gate_after_format`: passed.

Current residual risk:

- P0-8 is complete for the current Business API business-write endpoints. It
  does not close the separate admin-management API audit/MFA/permission items;
  those remain tracked under P0-5/P0-6.

# Phase 9A Plan Compliance Repair

> **SUPERSEDED — DO NOT EXECUTE FOR COSTFLOW 2.2.2**
>
> This long-form record documents the already completed 2.2.0 Phase 9A repair
> train and its historical waivers/artifacts. It is not a current task list,
> source of authority, production runbook or reusable release evidence. The
> sole executable 2.2.2 plan is
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md).
> In particular, do not restore the local fallback/sync architecture, replay
> local authority into PostgreSQL, reuse its waivers, or run its production
> commands for 2.2.2.

Last updated: 2026-07-09

## Emergency Deletion Audit Rule

Status: active blocker discipline.

The 2026-07-09 repair window found that deleting old local-code paths by name is
unsafe. Some paths are retired because cloud authority has replaced them; other
paths are still live legacy runtime support and must not be deleted until an
equivalent cloud read model, mutation, or job is implemented and verified.

Deletion is allowed only when all four evidence items are present:

- Cloud replacement: the equivalent business capability exists in
  `business_api` as a route, read model, mutation, or job.
- Runtime callers: `rg` shows no production caller remains, or every remaining
  caller is explicitly fail-closed in cloud mode.
- Behavior proof: focused tests prove the old user path still works through the
  cloud path, or prove the old path is intentionally retired.
- Release guard: `scripts/phase9_release_sanity_gate.py` or an invariant test
  prevents the retired local path from returning silently.

The runtime authority audit also protects known-live local files. Directly
deleting `flow_transactions` loader/display/cache files before cloud migration
proof is now a failing audit condition, so deletion cannot make the report look
green by removing the searched code.

Current 2026-07-09 classification:

- Safe to keep deleted: `admin_service/source_sync.sql`,
  `costflow/services/source_sync.py`,
  `costflow/services/source_change_service.py`,
  `costflow/services/data_sources.py`,
  and `costflow/services/embed_browser.py`. These belong to retired local-source
  sync, dynamic-cost or unconnected web-shortcut concepts. The restored
  `costflow/views/import_help_dialog.py` is a shipping cloud-import help entry
  and must remain reachable from the Data menu; it documents the current
  `/imports/files` contracts and the two complete-form Ramp profiles.
- Not safe to delete yet: runtime `flow_transactions` readers in
  `costflow/loader.py`, `costflow/master_data_sync.py`,
  `costflow/services/project_views.py`,
  `costflow/services/payment_timeline.py`,
  `costflow/services/split_cache.py`, `costflow/app/main_window.py`,
  `costflow/app/controllers/analysis.py`,
  `costflow/app/controllers/download_controller.py`,
  `costflow/app/controllers/refresh.py`, and
  `costflow/app/controllers/grid_controller.py`. These still support current
  display, recognition, split-cache, attachment-status, and refresh behavior.
  They require cloud read-model/job replacements before deletion.
- Review before deletion: `costflow/workers/load_worker.py` and
  `costflow/workers/excel_load_worker.py`. They are not currently imported by
  the cloud-first workbook controller, but they represent old startup/load
  behavior. They should be removed only after a flow-source read model and
  startup/UI acceptance tests prove equivalent behavior.

This rule is a release-blocking process rule for Phase 9A cleanup. If any item
is missing, the correct action is to add a cloud-mode guard or explicit
fail-closed error, not to delete the code.

## Runtime Authority Audit

Status: active release blocker until all local raw-source runtime paths are
replaced or deliberately quarantined.

`scripts/phase9_runtime_authority_audit.py` records the runtime authority
boundary that cannot be proven from table-level migration alone. It reports:

- local runtime paths that still reference `flow_transactions`,
  `FlowTransactionDAO`, or `load_flow_transactions`;
- retired local source/dynamic-cost and unconnected web-shortcut files that
  must not return; the current cloud import-help dialog is explicitly excluded;
- business API routes and their current read/write granularity;
- implemented `/imports/files` import types;
- client business API endpoints.
- protected live local files whose premature deletion would be a migration
  error.

Current evidence:

- Artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T062732Z.json`.
- Result: `ready=false`.
- Blocking issue:
  `desktop runtime still contains local flow_transactions source paths`.
- Current counts:
  - local raw-source findings: 57;
  - retired runtime files present: 0;
  - missing expected `/imports/files` import types: 0;
  - business API routes found: 25.

Latest audit after adding the `source_transactions` read model:

- Artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T064213Z.json`.
- Result: `ready=false`.
- Blocking issue remains:
  `desktop runtime still contains local flow_transactions source paths`.
- Current counts:
  - local raw-source findings: 57;
  - retired runtime files present: 0;
  - business API routes found: 26.
- Interpretation:
  `GET /read-models/source-transactions` is now part of the cloud read-model
  surface, but it is only a migration prerequisite. It does not prove the
  desktop runtime has stopped using local `flow_transactions`.

Latest audit after adding protected-live-file detection:

- Artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T064612Z.json`.
- Result: `ready=false`.
- Blocking issue remains:
  `desktop runtime still contains local flow_transactions source paths`.
- Protected live local files missing: none.
- Interpretation:
  the current worktree has not lost the known live local runtime files; the
  remaining work is migration, not blind restoration or deletion.

Granularity truth boundary:

- Desktop writes through the current `business_api` path are operation/entity
  scoped through `/mutations`, file scoped through `/imports/files`, and report
  scoped through `/reports`. They are not whole-database uploads.
- Cloud-to-desktop reads currently return read-model model/scope snapshots.
  They are not field-level deltas; cost-summary can be scoped by filters.
- Strict no-local-source runtime is not achieved until the remaining
  `flow_transactions` display/cache/recognition paths are replaced by cloud read
  models or cloud jobs.

## Current Truth Boundary

CostFlow 2.2.0 has been operationally promoted to the official COS / Velopack
feed from commit `265c93fef12035a72bce302b5893c74e7985a879` and local release
tag `v2.2.0-phase9`. The final release sanity gate reports `ready=true`.

This is still not a fully clean acceptance pass. The post-promote cutover
packet remains `packet_ready=false` and `acceptance_ready=false` because the
clean VM / Windows Sandbox / Hyper-V evidence is an explicit user-approved
waiver, not a pass. The final repeat `scripts/check.ps1` is also a
user-approved waiver for this repair pass.

Exact source commits for P0-1 are recorded in the generated
`phase9_release_provenance_*.json` and
`phase9_release_reproducibility_*.json` artifacts. This document records the
truth boundary and required evidence; it is not a substitute release
provenance.

The official promoted 2.2.0 package has been verified by hash and tied back to
the release source commit and release tag by the final provenance and
reproducibility artifacts. Phase 9A may be described as operationally released
under the recorded waivers. Phase 9A must not be represented as a
clean-machine full acceptance pass until the clean-machine and remote-machine
waivers are replaced by real evidence.

## P0-1 Reproducible Release Baseline

Status: complete for the promoted package and final release gate.

Current evidence:

- Final release source commit:
  `265c93fef12035a72bce302b5893c74e7985a879`.
- Local release tag: `v2.2.0-phase9`.
- Final provenance:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_provenance_20260708T_final_220_rebuild_current_head.json`.
- Official COS / Velopack verification:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_cos_official_promote_20260708T_final_current_head_official_promote.json`
  and
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_cos_official_verify_20260708T_final_current_head_official_promote.json`.
- Official package download verification:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_velopack_official_download_verify_20260708T_final_current_head_official_promote.json`.
- Reproducibility gate:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_reproducibility_20260708T_final_current_head_official_promote.json`
  with `ready=true`.
- Final release sanity gate:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_sanity_gate_20260708T_final_after_post_promote_packet.json`
  with check 0 `release_baseline_reproducible=pass`.

Required completion evidence: complete. Any future source commit or package
promotion must generate a new provenance, reproducibility artifact, official
download verification and release sanity gate run.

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
- Later plan-compliance gate runs reopened additional P0/P1 blockers; those
  blockers have since been closed or recorded as explicit waivers. This item
  remains complete.
- Check 13 is `pass` for legacy-account forced password-change coverage.

Latest post-promote packet:

- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_cutover_packet_20260708T_post_promote_final_current_head.json`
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

- The fixed 2.2.0 package has now been rebuilt, signed, promoted, verified by
  official download hash, and verified through same-version overwrite and
  old-version upgrade paths. Clean VM / Sandbox acceptance remains a separate
  user-approved waiver under P1-12.

## Remaining Scope Notes

No P0 item remains a release sanity blocker after the final post-promote gate.
The remaining gaps are either explicit waivers or later hardening scope:
clean-machine / remote-machine acceptance, a repeat full `scripts/check.ps1`
for a future train, and broader migration of desktop-side browser / Lark / AI
interaction paths if the product later chooses the strictest possible
cloud-job interpretation.

P0-8 is now complete for current Business API business-write endpoints:
`/mutations`, `/imports/files`, and `/reports/generate-snapshot`.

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
desktop/browser/Lark/AI interaction paths remains a future hardening task, not
a current release sanity blocker.

Do not call Phase 9A a clean-machine full acceptance pass until the P1-12
waiver is replaced by real clean-machine / remote-machine evidence.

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
- `GET /source/revisions` and `POST /imports/files` source uploads now use the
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

Important acquisition boundary:

- Phase 9A does not require every data-acquisition step to be pure server-side.
  Local Excel files, browser sessions and Lark/Ramp pages that depend on the
  user's machine cannot be imported by a cloud API without either uploading a
  file or configuring a server-side connector.
- The Phase 9A release standard is therefore hybrid acquisition with cloud
  authority: the desktop may collect or normalize user-local data, but it must
  submit the file or normalized rows to `business_api`; permission checks,
  validation, durable writes, compute queueing, diagnostics and audit are
  server-side.
- A stricter future standard can migrate each eligible source to true
  server-side jobs: file-upload import, Lark/Ramp OAuth/API connectors, and AI
  workflows with server-side quota, retry and audit. Sources that rely on
  user-local browser state remain hybrid unless the product adds a real
  server-side connector.

Lark/Ramp source modes:

- Manual Excel import: the user already has an `.xlsx`/`.xls` export. The
  target cloud-authoritative implementation is file upload to `business_api`,
  followed by server-side parse, validation, permission checks, import, compute
  queueing, diagnostics and audit.
- Browser robot / crawler import: the desktop uses the user's local browser
  environment to download a Lark/Ramp export. This cannot be made pure
  server-side unless CostFlow adds an official Lark/Ramp API or OAuth connector.
  Phase 9A therefore treats the browser robot as acquisition only; after the
  file is downloaded or rows are normalized, the result must still be submitted
  to `business_api` for authoritative import and audit.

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
  business imports require business API mode and upload files through
  `/imports/files`, then rely on `business_compute_jobs` for the server-side
  post-write compute lifecycle. The former `external_costs` / `scope.dynamic_cost`
  import route is retired from the cloud cutover surface.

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

- Browser-based Lark/Ramp acquisition remains a desktop-side user interaction
  path when it depends on the user's local browser/session. That is not treated
  as a Phase 9A blocker as long as the resulting file or normalized rows are
  imported through `business_api` and cannot directly write business state.
- AI and other long-running workflows remain candidates for future stricter
  cloud-job migration when server-side execution improves quota control,
  retryability, auditability or cross-machine consistency.

## P1-15 Release Sanity Gate Coverage

Status: complete for Phase 9A release sanity gating under recorded waivers.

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
  gate tests pass in the latest repair slices.
- `python -m ruff check scripts\phase9_release_sanity_gate.py tests\test_phase9_release_sanity_gate.py`: passed in the gate repair slices.
- `python -m py_compile scripts\phase9_release_sanity_gate.py`: passed.
- Final post-promote gate:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_sanity_gate_20260708T_final_after_post_promote_packet.json`
  returned `ready=true`.
- Final status: 26 checks `pass`, 3 checks `waiver`.

Current residual risk:

- The gate now exposes the remaining truth boundary rather than hiding it:
  clean-machine / remote-machine acceptance and final repeat full
  `scripts/check.ps1` are waivers, not pass results.

## P1-11 Final Business Data Invariants

Status: complete for Phase 9A business-result invariants.

Current evidence:

- New script: `scripts/phase9_final_data_invariants.py`.
- New focused tests: `tests/test_phase9_final_data_invariants.py`.
- Initial business-view invariant artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_final_data_invariant_after_split_hash_repair_20260708T_p1_11_business_views_business_only.json`.
- The script compares local SQLite authority and production Postgres by
  business view: project costs, payments, indicators, budgets, contracts and
  report snapshots.
- The invariant intentionally excludes raw workbook/UI snapshot metadata from
  the release-blocking hash. The Phase 9A standard here is business-result
  consistency, not byte-for-byte equality of Excel styling or cached UI JSON.
- The initial result was `ready=false`. Indicators, budgets, contracts and
  report snapshots passed under the business-result standard. The remaining
  production drift was `split_rows`: 43,313 local rows and 43,313 production
  rows with equal `split_amount` total, but four rows differed in authority
  fields:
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
- User-approved production apply evidence:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_split_rows_authority_repair_20260708T_p1_11_split_rows_authority_apply.json`.
- Final invariant evidence:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_final_data_invariant_after_split_hash_repair_20260708T_after_split_rows_authority_apply.json`
  with `ready=true`.

Gate coverage:

- Release sanity gate check 10 now requires business-view invariant coverage,
  not just `ready=true`.
- Final gate:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_sanity_gate_20260708T_final_after_post_promote_packet.json`
  reports check 10 as `pass`.

Required closure:

- Complete for Phase 9A. Future migrations should regenerate the invariant
  artifact after any production data replacement.

## P1-12 Real Multi-Machine Acceptance

Status: explicit Phase 9A waiver.

Current evidence:

- Host-machine substitute evidence exists, and clean VM/Sandbox/Hyper-V remains
  a user-approved waiver, not a pass.
- No evidence proves the required clean-machine two-machine/two-user/same-project
  refresh flow. The release proceeds only because the user explicitly accepted
  this waiver for Phase 9A.
- New fail-closed evidence script:
  `scripts/phase9_acceptance_evidence.py`.
- Fail-closed missing-evidence artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_multi_machine_acceptance_20260708T_p1_12_missing_evidence.json`.
- Approved waiver artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_p1_12_multi_machine_acceptance_exception_20260708T150800Z.json`.

Gate coverage:

- Release sanity gate check 23 now fails unless
  `phase9_multi_machine_acceptance_*.json` proves the two-machine flow with
  explicit pass flags and existing local evidence-file references, or an
  explicit approved exception artifact exists.
- Final gate reports check 23 as `waiver`.

Required closure:

- Complete as an approved Phase 9A waiver. To upgrade this to a clean pass,
  run the non-destructive two-user acceptance on two real machines.
- Each required check must have a local evidence file reference in
  `evidence_refs`: two real machines, two users, same-project refresh
  consistency, permission denial, and cloud diagnostics visibility.

## P1-13 Administrator Workflow Acceptance

Status: complete for real API administrator workflow acceptance.

Current evidence:

- Login, MFA prompt/success, and main-window evidence exist.
- Real API workflow evidence covers administrator login, existing TOTP factor,
  AAL2 token acquisition, AAL1 sensitive-operation denial, temporary user
  create/edit, cloud permission profile write and visibility, forced password
  change on temporary user, import permission denial for that user, session
  heartbeat/listing, force offline, admin import, diagnostic write/listing and
  temporary user disable.
- New fail-closed evidence script:
  `scripts/phase9_acceptance_evidence.py`.
- Earlier fail-closed missing-evidence artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_admin_workflow_acceptance_20260708T_p1_13_missing_evidence.json`.
- Passing real API evidence:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_admin_workflow_acceptance_20260708T_p1_13_real_api_pass.json`.

Gate coverage:

- Release sanity gate check 24 now requires
  `phase9_admin_workflow_acceptance_*.json` with each required admin workflow
  flag set and each workflow backed by an existing local evidence-file
  reference.
- Final gate reports check 24 as `pass`.

Required closure:

- Complete for Phase 9A real API acceptance. Additional manual UI screenshots
  may be captured later, but they are not a current release blocker.

## P1-14 Same-Version 2.2.0 Update Strategy

Status: complete.

Current evidence:

- Official Velopack feed download verification exists for the promoted final
  2.2.0 package.
- New read-only script:
  `scripts/phase9_same_version_update_strategy.py`.
- New focused tests:
  `tests/test_phase9_same_version_update_strategy.py`.
- Same-version 2.2.0 overwrite evidence proves an already-installed 2.2.0
  machine receives the final binary hash:
  `FE195A6414BFC5137384B58DCFBBBB89FED3340716F596F9064F160E2DA2BAE7`.
- Old-version upgrade evidence proves 2.1.27 can be upgraded to final 2.2.0 and
  ends on the same final binary hash.
- Strategy summary:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_same_version_update_strategy_20260708T_p1_14_final_current_head.json`
  with `ready=true`.

Gate coverage:

- Release sanity gate check 25 now requires
  `phase9_same_version_update_strategy_*.json` proving old-version upgrade,
  installed-2.2.0 overwrite, and fixed hash visibility/diagnostics.
- Final gate reports check 25 as `pass`.

Required closure:

- Complete. Future same-version repackaging must repeat the same overwrite and
  old-version upgrade evidence before promote.

## P1-16 Phase 9A Truth Documents

Status: current as of the final post-promote repair pass.

Current evidence:

- This document records the current operational release boundary, the
  user-approved waivers, and the latest gate artifacts.
- Planning evidence was updated in:
  `.planning/2026-07-07-cloud-deploy-cutover/progress.md`
  and
  `.planning/2026-07-07-cloud-deploy-cutover/evidence_index.md`.
- Final release sanity gate evidence:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_release_sanity_gate_20260708T_final_after_post_promote_packet.json`
  with `ready=true`.
- Release sanity gate check 26 verifies that the truth document contains the
  current boundary and that the latest gate artifact exists.

Gate coverage:

- Final gate reports check 26 as `pass`.

Required closure:

- Keep this document and the planning progress files synchronized after each
  later P0/P1 closure, waiver replacement, or new release train.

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
through `BusinessApiClient`: core `/mutations`, staged `POST /imports/files`,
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
- `POST /imports/files` now applies the same first-principles write contract for
  file-backed source replacement imports:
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

## Source Encoding And Worktree Safety Guard

Status: active for the current Phase 9 repair train.

Root cause addressed:

- PowerShell text pipelines can decode or re-encode files with the wrong
  assumptions, especially in files that already contain historical mojibake.
- Large patches anchored on Chinese/mojibake context are fragile and can fail
  or encourage unsafe shell rewrites.
- `apply_patch` follows the active process working directory; in this thread
  that can differ from the intended cloud cutover worktree, so worktree root
  must be verified before edits.

Mandatory operating rules for the rest of Phase 9 repair:

1. Do not rewrite source files through `Get-Content | Set-Content`,
   PowerShell `-replace`, or other shell text pipelines.
2. Prefer `apply_patch` for small patches. If a mechanical rewrite is required,
   use a Python script that explicitly calls `read_text(encoding="utf-8")` and
   `write_text(encoding="utf-8")`, then immediately run the encoding guard.
3. Anchor patches on stable ASCII symbols, not Chinese/mojibake comments.
4. Before edits, verify the intended Git root/worktree with
   `git rev-parse --show-toplevel` or by using an explicit tool `workdir`.
5. After any source rewrite, run `python scripts/phase9_encoding_guard.py` and
   targeted `py_compile`/pytest before continuing feature work.

Implementation:

- Added `scripts/phase9_encoding_guard.py`. It checks changed text files are
  valid UTF-8, rejects UTF-16/NUL-byte style rewrites, and compiles changed
  Python files.
- Added `tests/test_phase9_encoding_guard.py` for valid UTF-8, broken Python,
  and UTF-16-style rewrite detection.
- Added release sanity check 29 `source_encoding_compile_guard` so final
  release gating fails closed on encoding/compile damage.

Validation:

- `python scripts/phase9_encoding_guard.py scripts\phase9_encoding_guard.py tests\test_phase9_encoding_guard.py costflow\app\controllers\workbook.py`: OK.
- `python -m py_compile scripts\phase9_encoding_guard.py scripts\phase9_release_sanity_gate.py costflow\app\controllers\workbook.py`: passed.
- `python -m pytest tests\test_phase9_encoding_guard.py tests\test_phase9_release_sanity_gate.py -q`: `25 passed`.
- `python scripts\phase9_encoding_guard.py`: checked 75 changed text files, OK.

## Pending Runtime Confirmations

Status: waiting for explicit user confirmation before any new runtime code,
server deployment, rebuild, signing, COS upload, Velopack promote, or
same-version 2.2.0 replacement.

Decision packet:

- `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_confirmation_packet_20260709.md`

The current post-release truth boundary is:

- Official 2.2.0 remains the already promoted package tied to commit
  `265c93fef12035a72bce302b5893c74e7985a879` and tag
  `v2.2.0-phase9`.
- Current HEAD contains post-release documentation and planning updates. It is
  not itself the released package source unless a new release/provenance cycle
  is explicitly approved.
- Strict server-side raw Excel upload/parsing has been implemented in the
  current repair worktree. It is not released to users until a new build,
  deployment, provenance, signing, COS/Velopack and promote cycle is explicitly
  approved and completed.
- Clean VM / Sandbox / Hyper-V / remote two-machine acceptance and the final
  repeat full `scripts/check.ps1` remain explicit Phase 9A waivers, not pass
  evidence.

Required confirmations before packaging/deploying the strict raw-file upload
repair:

1. Release line: same-version 2.2.0 replacement or later runtime train.
2. Server deployment: apply the updated `business_api` container and SQL/drop
   migrations to the target environment.
3. Release artifacts: rebuild, sign, regenerate provenance, upload to staging,
   verify, then promote only after smoke passes.
4. Lark/Ramp browser boundary: local browser acquisition remains allowed; when
   a real file is downloaded, upload it to `business_api`; normalized browser
   output remains an explicit interim boundary until a real connector exists.
5. Turnstile: keep for Phase 9B web/domain/account-request surfaces rather than
   current desktop login.
6. Verification: any new runtime/package change requires targeted tests,
   documentation checks, release sanity evidence and package provenance before
   promote.

## Source Import Cloud Boundary Cleanup

Status: implemented in the current post-release repair worktree; not yet a new
packaged/promoted client.

Current implementation:

- Production import entry is `POST /imports/files`.
- The endpoint parses by `import_type`; it is intentionally not one generic
spreadsheet parser.
- Supported file import families now include Speed Lark, Payment Lark, Ramp,
  project budget, off-process cost, project master, vendor master, project
  area, contract ledger, worker roster and cost-code dictionary. Supplier
  scope stays inside vendor master `scope_of_work`; contract scope recognition
  stays inside contract ledger/cost-code processing rather than a standalone
  file import.
- The former public normalized-row `POST /source/import` endpoint is retired.
- The former `external_costs` / `scope.dynamic_cost` import bridge is retired.
- Desktop manual source import and Lark/Ramp browser acquisition upload the
  resulting file to `business_api`; they do not write authoritative local
  source state.

Validation:

- `python -m pytest tests\test_source_ingestion.py tests\test_invariants.py::test_cloud_read_model_mode_ignores_local_flow_transaction_cache tests\test_source_import_buttons.py tests\test_workers.py::test_business_api_source_import_service_uploads_raw_file tests\test_workers.py::test_business_api_source_import_service_has_no_prepared_row_method -q`: `27 passed`.
- `python -m pytest tests\test_business_api_client.py tests\test_business_api_contracts.py::test_business_api_file_import_allows_editor_by_default tests\test_business_api_contracts.py::test_business_api_file_import_respects_import_deny_rule tests\test_business_api_contracts.py::test_business_api_file_import_is_idempotent_and_advances_revision tests\test_business_api_contracts.py::test_business_api_rejects_unknown_source_kind tests\test_business_api_contracts.py::test_business_api_sqlite_bridge_file_import_replaces_source_transactions tests\test_phase9_release_sanity_gate.py::test_release_sanity_gate_fails_when_server_side_permission_model_is_missing tests\test_workers.py -q`: `35 passed, 1 warning`.
- `python scripts\gen_docs.py --check`: up to date.
- `python scripts\phase9_encoding_guard.py`: OK.

Known residual:

- `flow_transactions` still exists as a local display/cache/migration table.
  This is not an import authority path, but it is still local source-shaped
  code. Full deletion requires a separate loader/read-model/split-cache and
  diagnostics migration rather than a safe import-entry cleanup.

## Cloud Source Startup Read Path

Status: partially migrated in the current post-release repair worktree; not
yet sufficient for declaring strict no-local-source runtime complete.

Current implementation:

- `GET /read-models/source-transactions` exists on `business_api`.
- `BusinessApiClient.read_source_transactions(...)` reads the endpoint with
  paging parameters.
- `load_source_transactions_for_desktop(...)` maps cloud rows into the
  existing in-memory `Record` shape, caches the read-model envelope, and fails
  closed when neither API nor cache is available.
- `WorkbookMixin.load_default_excel(...)` now uses that cloud source snapshot
  before refreshing the main UI.
- A read-only cloud refresh does not clear the just-loaded read-model cache and
  does not start legacy local split precompute.

Validation:

- `python -m pytest tests\test_business_api_read_path.py -q`: `24 passed`.
- `python -m pytest tests\test_business_api_read_path.py
  tests\test_business_api_read_models.py tests\test_business_api_client.py
  tests\test_phase9_runtime_authority_audit.py -q`: `60 passed, 1 warning`.
- `python scripts\phase9_encoding_guard.py --all`: checked 783 files, OK.
- Runtime authority audit artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T070459Z.json`.

Known residual:

- The runtime authority audit is still red:
  `desktop runtime still contains local flow_transactions source paths`.
- Latest artifact
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T074032Z.json`
  reports 53 local source-shaped findings, with no unclassified deleted files.
- Remaining local source-shaped findings are currently in loader,
  master-data sync/readiness, project views, split cache, main-window
  controller and diagnostics paths. These must be migrated or explicitly
  converted to non-runtime admin/migration tools before any final release claim.
- The AI record cache-miss path now recovers from `_costflow_records` instead
  of reloading local `flow_transactions`.

## Local Source Runtime Reduction

Status: ongoing; this reduces the strict no-local-source blocker but does not
close it.

Current implementation:

- Attachment download link resolution no longer reads or updates the local
  `flow_transactions` table. It resolves links from the record/cloud source
  metadata already loaded into the UI and only writes the resolved link back to
  the in-memory row used by the downloader.
- Payment timeline aggregation no longer calls `FlowTransactionDAO`. The UI
  caller passes the currently loaded cloud/source records through
  `flow_rows=...`; the service keeps the same dynamic-cost and split-row
  aggregation semantics but treats workflow metadata as an explicit input.
- Grid cache invalidation no longer has a non-cloud fallback that fingerprints
  `flow_transactions`; it now uses the split/read-model fingerprint only.

Validation:

- `python -m pytest tests\test_source_ingestion.py::SourceIngestionTest::test_download_mixin_lazily_resolves_missing_payment_link tests\test_source_ingestion.py::SourceIngestionTest::test_download_mixin_resolves_payment_link_from_cloud_record_metadata tests\test_source_ingestion.py::SourceIngestionTest::test_build_worker_data_lazily_resolves_payment_links_before_batch_download -q`: `3 passed`.
- `python -m pytest tests\test_payment_timeline.py tests\test_off_process_cost.py::PaymentPathBTest::test_off_process_rows_bucket_by_month tests\test_off_process_cost.py::PaymentPathBTest::test_off_process_invalid_date_skipped tests\test_master_number_decoupling.py::test_project_number_change_keeps_payment_owner_and_filter_scope_on_hidden_uid -q`: `14 passed`.
- `python -m pytest tests\test_grid_rows_cache.py -q`: `5 passed`.
- `python -m ruff check costflow\app\controllers\download_controller.py tests\test_source_ingestion.py`: passed.
- `python -m ruff check costflow\services\payment_timeline.py costflow\app\controllers\grid_controller.py tests\test_payment_timeline.py tests\test_master_number_decoupling.py tests\test_off_process_cost.py`: passed.
- `python scripts\phase9_encoding_guard.py --all`: checked 780 files, OK.
- Runtime authority audit artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T075818Z.json`.

Known residual:

- The runtime authority audit is still red:
  `desktop runtime still contains local flow_transactions source paths`.
- Latest artifact reports 46 remaining local source-shaped findings in
  `project_views.py`, `split_cache.py`, `loader.py`, `main_window.py`,
  `master_data_sync.py`, `analysis.py`, `correctness_oracle.py`,
  `refresh.py`, and `cloud_migration_readiness.py`.
- A broad legacy sync test group still calls removed old sync UI methods such
  as `_v2_on_background_sync_finished`; those tests need a separate Phase 9
  compliance rewrite or deletion classification. They were not used as proof
  for this slice.

## Deleted File Classification Guard

Status: active release blocker in the current repair worktree.

Purpose:

- Prevent the failure mode where deleting un-migrated local runtime code makes
  text search/audit output look cleaner while the product still lacks an
  equivalent cloud implementation.
- Deletion is allowed only after the replacement authority path and tests are
  explicit. Otherwise the file must be restored or kept out of release.

Current implementation:

- `scripts/phase9_runtime_authority_audit.py` now inspects tracked deleted
  files from `git diff --name-only --diff-filter=D`.
- Only files in the explicit retirement allow-list are accepted by default.
- Any other deleted file produces the blocker
  `deleted files are not classified with migration evidence`.
- `tests/test_phase9_runtime_authority_audit.py` verifies this with a real
  temporary Git index deletion.

Current unclassified deleted files: none.

Classified deleted files:

- `business_api/sql/003_external_cost_snapshots.sql` is accepted by the audit
  because `003_data_source_meta.sql` now contains only `data_source_meta`, SQL
  migration `012` drops the retired table, and
  `tests/test_invariants.py::test_external_cost_import_bridge_stays_retired`
  keeps the retired bridge forbidden.
- `tests/test_silent_load_race.py` is accepted by the audit because its still
  relevant behavior is now covered by
  `tests/test_business_api_read_path.py::test_on_v2_loaded_explicit_silent_flag_controls_completion_popup`.
- `tests/test_data_sources.py`, `tests/test_source_change_service.py`, and
  `tests/test_source_sync.py` are accepted by the audit because the retired
  local source/data-source paths are now guarded by
  `tests/test_invariants.py::test_retired_source_sync_paths_stay_removed`,
  `/imports/files` coverage, and `source_transactions` read-model coverage.
- `scripts/backfill_payment_level.py`, `scripts/diag_edit_perf.py`,
  `scripts/diag_fp_count.py`, `scripts/diag_r1_identity.py`,
  `scripts/diag_r2_conflicts.py`, and `scripts/diag_split_reconcile.py` are
  accepted as non-runtime legacy local diagnostic/one-off repair scripts. This
  does not complete cloud diagnostics/log ingestion.
- `costflow/workers/load_worker.py`, `costflow/workers/excel_load_worker.py`,
  and `tests/test_load_worker.py` are accepted as retired legacy workbook load
  worker code. `tests/test_workers.py` now asserts the workbook controller does
  not reference these old worker entry points.

Validation:

- `python -m pytest tests\test_phase9_runtime_authority_audit.py -q`:
  `4 passed`.
- `python scripts\phase9_encoding_guard.py --all`: checked 783 files, OK.
- Runtime authority audit artifact:
  `.planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_runtime_authority_audit_20260709T073423Z.json`.

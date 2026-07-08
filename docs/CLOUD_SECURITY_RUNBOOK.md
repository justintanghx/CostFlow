# CostFlow Cloud Security Runbook

This runbook tracks the Phase 9A security baseline for the temporary IP-based
cloud release. Phase 9A must not be treated as complete until these checks pass
or an approved non-high-risk exception is recorded in the cutover packet.

## Phase 9A Blocking Controls

- `business_api` and `admin_service` must keep `/docs`, `/redoc`, and
  `/openapi.json` disabled in staging and production.
- `business_api` must enforce `MIN_CLIENT_VERSION=2.2.0` on protected routes.
- `business_api` must reject request bodies larger than
  `BUSINESS_API_MAX_REQUEST_BODY_BYTES` before auth or business handling.
- `business_api` must use temporary username/IP login lockout:
  `BUSINESS_API_LOGIN_FAILURE_LIMIT=5`,
  `BUSINESS_API_LOGIN_LOCKOUT_SECONDS=900`,
  `BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS=3600`.
- `admin_service` must enforce the Phase 9A password policy for account create,
  approval, and reset: at least 8 characters, at least 3 of lowercase,
  uppercase, digit, symbol, no username substring, and no common weak password.
- `admin_service` must keep public account requests disabled by default:
  `ALLOW_PUBLIC_ACCOUNT_REQUESTS=0`.
- Phase 9A deployment must make the admin-service defaults explicit in both
  the server `.env` and compose service environment. Use:
  `python scripts/phase9_admin_service_hardening.py --apply --json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_admin_service_hardening_<timestamp>.json`.
- New or reset accounts must carry `force_password_change=true` in user
  metadata so the desktop can enforce first-login password change in the next
  client gate slice.
- Existing Auth users created before Phase 9A must also be marked for the same
  password-change gate unless their metadata already carries the current
  password policy version. Use the dedicated script so the stdout report is
  redacted and the full Auth metadata backup stays in local, ignored evidence:

```powershell
python scripts/phase9_force_password_change.py `
  --json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_dry_run_<timestamp>.json

python scripts/phase9_force_password_change.py `
  --backup-json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_auth_backup_<timestamp>.json `
  --apply `
  --json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_apply_<timestamp>.json

python scripts/phase9_force_password_change.py `
  --json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_force_password_change_post_verify_<timestamp>.json
```

  The post-verify target count should be zero. The backup artifact must not be
  committed or pasted into chat.
- Desktop login must record the last successful online authentication time; if
  a remembered user enters offline after more than 7 days without an online
  re-login, the desktop must allow read-only only and block edits/imports until
  the user logs in online again.
- Desktop login must force `admin` / `super_admin` users without a verified
  TOTP factor to complete self-service TOTP enrollment before the main window
  opens. Cancelling or failing the enrollment must fail closed and drop the
  live session.
- Desktop cloud traffic must pin the embedded Kong certificate PEM for the
  temporary IP-based release instead of using `verify=False`.

## Secret Handling

Run this from the cutover worktree:

```powershell
python scripts/phase9_prepare_env.py
python scripts/phase9_preflight.py --json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_preflight_local.json
python scripts/phase9_remote_preflight.py --json-out .planning/2026-07-07-cloud-deploy-cutover/artifacts/phase9_preflight_remote.json
```

The script writes `C:\Users\thuai\.costflow-secrets\phase9-cutover.env`, keeps
existing values, generates only locally generatable passwords/archive keys, and
prints missing field names without printing secret values.

`phase9_preflight.py` is read-only. It checks missing env keys, local toolchain
availability, SSH key / signing PFX presence, and optional SSH reachability
without printing secret values.

`phase9_remote_preflight.py` is also read-only. After SSH/server fields are
filled, it checks remote SSH connectivity, server compose/Kong paths, remote
Docker access, auth-container reachability, GoTrue TOTP runtime posture,
GoTrue health, and the current `/business-api` health/docs surface without
printing secret values.

Do not paste secrets into chat or commit the generated env file.

## Staging Security Smoke

Run after staging deploy and before production cutover:

- Confirm `/business-api/docs`, `/business-api/redoc`, and
  `/business-api/openapi.json` return 404.
- Confirm `/business-api/health` and `/business-api/meta/version` stay public.
- Confirm protected routes reject missing and old `X-CostFlow-Client-Version`.
- Attempt repeated bad `/business-api/auth/login` calls and confirm 429 with
  `Retry-After` after the configured failure limit.
- Confirm failed login responses do not include backend errors, stack traces,
  file paths, DSNs, tokens, or keys.
- Confirm oversized JSON requests return `request_body_too_large`.
- Confirm an admin account with no verified TOTP factor is forced into the
  desktop enrollment dialog and cannot enter the main window until the code is
  verified successfully.
- Confirm direct API calls cannot read or mutate projects outside the caller's
  authorized project scope.
- Confirm ordinary users cannot call admin-only source import or management
  endpoints.

## Production Smoke

Production smoke must be non-disruptive:

- Verify docs/OpenAPI are closed.
- Verify unauthenticated `POST /admin-api/account-requests` returns 404.
- Verify health/version.
- Verify one administrator login path and one ordinary-user login path.
- Verify ordinary-user permission denial on one known forbidden action.
- Do not run brute-force, destructive mutation, or bulk import tests against
  production.

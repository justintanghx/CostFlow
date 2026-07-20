# CostFlow 2.2.2 Cloud Security Runbook

This is the security companion to the unique Phase 0–9 execution plan:
[`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md).
It does not authorize production access. Production remains prohibited until
Phase 8 is fully GREEN; all earlier mutation, fixture, job, performance and
recovery validation runs only against disposable local Docker PostgreSQL.

## Authority and Client-Safety Baseline

- PostgreSQL is the sole shared-business authority.
- Shipping shared-business SQLite reads, writes and fallback are zero.
- `SyncEngine`, `sync_queue`, local conflict inbox and local business
  recomputation are unreachable.
- If session/revision/manifest validation fails or the client is offline, the
  client displays no stale shared-business data and disables business
  mutations/import confirmation.
- Protected APIs enforce `MIN_CLIENT_VERSION=2.2.2` when the Phase 9
  post-promote step raises the minimum version.
- Project/vendor UUIDs are internal ownership keys; display numbers never
  authorize or scope data.
- API authorization and PostgreSQL RLS enforce organization and active-user
  status on reads: every active user can read all non-hidden business data.
  Role, operation and project scope restrict mutations only. Assignable roles
  are exactly `super_admin`, `editor` and `guest`; legacy `admin` and
  `special_editor` values canonicalize to `super_admin` and `editor`.
  Client-side action hiding is not a security boundary, and a rejection is
  never a silent no-op.

## Public TLS and API Surface

Production clients use `https://api.costflowx.com` with system CA and hostname
verification. No `verify=False`, temporary-IP certificate pin or direct public
8443 endpoint is a supported client path.

The four production smoke surfaces are:

- Auth;
- Business API;
- Admin API; and
- AI Gateway.

Production and staging must keep `/docs`, `/redoc` and `/openapi.json` closed.
Health/version surfaces expose no secret, DSN, stack trace, file path, token or
key. Blocking smoke failures return a non-zero exit.

## Authentication and Account Controls

- Login throttling/lockout remains enabled and is tested non-destructively
  before production.
- Password create/approval/reset paths enforce the approved password policy.
- Public account requests remain disabled unless separately approved.
- Super-admin accounts, including legacy `admin` aliases, require a verified
  TOTP factor before the main window opens.
- Authentication/session metadata and credential references may be stored
  locally only through the encrypted/private allowlist; credentials and shared
  business rows are never placed in a local cache.
- Offline or unverified sessions cannot display old shared-business rows or
  perform edits/imports.

## Request, Mutation and Import Controls

- Request-size limits are enforced before business handling.
- Mutations require authorization, idempotency key, base revision, audit/change
  event and authoritative readback.
- Source import confirm revalidates file hash, preview token, base/collection
  revision and affected manual-overlay state.
- Ramp missing/mismatched Link, unresolved duplicate ambiguity or stale preview
  fails closed with zero business writes.
- Jobs prove lease, retry, dead-letter/cancel behavior, output revision and no
  duplicate execution.
- Production smoke is read-only/non-disruptive; mutation, bulk import,
  brute-force and recovery drills stay in disposable local PostgreSQL.

## Secret Handling

- Secrets live only in the approved ignored secret store/environment.
- Never commit, paste into chat, include in evidence, or print secret values.
- Preflight and evidence report missing field names and redacted identities,
  not values.
- Signing material remains outside the repository. Evidence records only the
  approved signer thumbprint, Authenticode result and signed-asset hashes.
- Production backup/env/firewall snapshots are protected artifacts and never
  copied into tracked documentation.

## Phase 8 Security Evidence

Before production access, the same release-final H/tree/archive/snapshot must
bind:

- BUSINESS, PRODUCT and FULL-CLOUD GREEN;
- application restore and formal performance GREEN;
- one full quality gate;
- one no-cache signed build invocation producing the complete immutable asset
  set, including required Full Setup;
- Authenticode and signed-build manifest;
- actual launched process image path/hash/signature; and
- independent signed GUI acceptance, including Full Setup fresh-install,
  startup, login and signature verification.

Identity/hash/count mismatch is RED. Evidence from a prior H cannot be relabeled
or copied to a new H.

## Phase 9 Production Security Sequence

After Phase 8 GREEN only:

1. Capture protected production DB/service source or image/env/compose/Kong/
   feed/firewall backup receipts. Before the first production write, verify
   each receipt's identity, size, hash, reference and readback.
2. Apply migration 042 and the release-final deploy, then read back the
   migration ledger, schema identity, running image, commit and health.
3. Run the four-entry system-CA/hostname smoke, including authentication,
   version/min-client and one authorized/denied permission path.
4. Execute the exact public-8443 sequence:
   provider rule readback → close → external unreachable proof → domain smoke
   → exact-rule reopen/readback/timing → close again → final provider and
   external unreachable proof → final domain/internal communication smoke.
5. Upload version assets and independently re-read size/hash; promote the COS
   feed last.
6. Raise `MIN_CLIENT_VERSION=2.2.2`, then perform feed-based host and Windows
   Sandbox post-promote smoke.
7. Fast-forward `main`, create the annotated `v2.2.2` tag and GitHub Release,
   and read back all identities. If asset upload, tag push or GitHub Release
   creation was interrupted, first perform read-only same-identity readback and
   resume only missing steps; any identity, size or hash mismatch stops release.

The release ends with public 8443 closed. Unknown firewall/rule identity or
unknown production state requires readback and stop; never guess or blindly
repeat a state-changing command.

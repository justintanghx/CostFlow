# Cloud Cutover Runbook

> **2.2.2 EXECUTION NOTICE**
>
> Sections “Scope” through “Go / No-Go Rules” preserve the historical
> local-authority inventory/comparison migration procedure. They are
> **SUPERSEDED / DO NOT EXECUTE FOR 2.2.2** and must not be used to recreate a
> local shared-business authority, fallback or source baseline. The only
> executable 2.2.2 state machine is
> [`COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md).
> Its Phase 9 begins only after BUSINESS, PRODUCT, FULL-CLOUD, application
> restore, formal performance, the unique complete quality gate, signed build
> and signed-image GUI acceptance are all GREEN on one release-final H.

The current sections from “Production Release Entry Safety” onward document
repository entry-point safeguards and rollback receipts. They do not authorize
early production access or change the master Phase 9 ordering.

## Scope

Historical only: this section described the one-time migration from
local-business authority. It is retained for audit provenance, not execution.

Do not use it for normal daily sync.

## Evidence Checklist

Record these artifacts for every cutover attempt:

1. Main authority machine local DB backup path
2. Server/Postgres backup reference from your real backup system
3. Readiness JSON and Markdown paths
4. Authority `inventory` bundle manifest path
5. Each secondary-machine `comparison` bundle manifest path
6. Each bundle-verification JSON and Markdown path
7. Each bundle-comparison JSON and Markdown path
8. One cutover-evidence JSON and Markdown path
9. Release desktop client version/package reference
10. Old client read-only fallback package/reference
11. Final cutover-packet JSON and Markdown path
12. Exact-H deployed-source evidence and immutable application rollback JSON
13. Four-entry production smoke (Auth, Business API, Admin API, AI Gateway)
14. Public-8443 provider command receipts plus the independent snapshot/probe gate
15. GitHub Release API readback evidence

This document intentionally separates "artifact produced by repo scripts" from
"evidence recorded by operators outside the repo".

## Preconditions

Before running the cutover flow:

1. Freeze normal desktop writes for the planned half-day window.
2. Choose one machine as the main authority machine.
3. Create and verify the main authority machine local DB backup.
4. Create and verify the server/Postgres backup.
5. Confirm the staged desktop build points at the formal business API.

## Artifact Commands

### 1. Generate readiness from the main authority machine

```powershell
python scripts/cloud_migration_readiness.py --db <main-db-path>
```

Save both output paths:

- `cloud_migration_readiness_<timestamp>.json`
- `cloud_migration_readiness_<timestamp>.md`

### 2. Export the main authority inventory bundle

```powershell
python scripts/cloud_migration_export_bundle.py `
  --db <main-db-path> `
  --bundle-kind inventory `
  --machine-label <main-machine-label>
```
Save the emitted `manifest.json` path.

### 3. Export each secondary-machine comparison bundle

Run this once per secondary machine:

```powershell
python scripts/cloud_migration_export_bundle.py `
  --db <secondary-db-path> `
  --bundle-kind comparison `
  --machine-label <secondary-machine-label>
```

Save each emitted `manifest.json` path.

### 4. Generate explicit comparison reports

Run this once per secondary manifest:

```powershell
python scripts/cloud_migration_compare_bundles.py `
  --authority-manifest <authority-manifest.json> `
  --comparison-manifest <comparison-manifest.json>
```

Save both outputs for each comparison machine:

- `cloud_migration_bundle_compare_<timestamp>.json`
- `cloud_migration_bundle_compare_<timestamp>.md`

### 5. Verify each bundle manifest against its table files

Run this once for the authority bundle and once for each comparison bundle:

```powershell
python scripts/cloud_migration_verify_bundle.py `
  --manifest <bundle-manifest.json>
```

Save both outputs for each bundle:

- `cloud_migration_bundle_verify_<timestamp>.json`
- `cloud_migration_bundle_verify_<timestamp>.md`

### 6. Generate one combined cutover verdict artifact

```powershell
python scripts/cloud_migration_cutover_evidence.py `
  --readiness-json <cloud_migration_readiness.json> `
  --authority-manifest <authority-manifest.json> `
  --comparison-manifest <comparison-manifest-1.json> `
  --comparison-manifest <comparison-manifest-2.json>
```

Save both outputs:

- `cloud_migration_cutover_evidence_<timestamp>.json`
- `cloud_migration_cutover_evidence_<timestamp>.md`

### 7. Generate the final cutover packet

Run this after the operator has recorded backup and release references:

```powershell
python scripts/cloud_migration_cutover_packet.py `
  --readiness-json <cloud_migration_readiness.json> `
  --authority-manifest <authority-manifest.json> `
  --comparison-manifest <comparison-manifest-1.json> `
  --comparison-manifest <comparison-manifest-2.json> `
  --main-local-db-backup-path <main-db-backup-path> `
  --server-postgres-backup-ref <server-backup-ref> `
  --released-client-version <client-version> `
  --released-client-package-ref <client-package-ref> `
  --readonly-fallback-client-ref <readonly-client-ref>
```

Save both outputs:

- `cloud_migration_cutover_packet_<timestamp>.json`
- `cloud_migration_cutover_packet_<timestamp>.md`

## Go / No-Go Rules

Do not cut over when any of these are true:

1. The cutover-packet report says `packet_ready = false`
2. The cutover-evidence report says `cutover_ready = false`
3. The authority bundle verification report says `ok = false`
4. The readiness report still shows critical blockers
5. The readiness report still shows high blockers
6. `pending_sync_tables` is not empty
7. `conflict_tables` is not empty

Manual review is still required when:

1. Any comparison bundle differs from the authority bundle
2. Any comparison bundle verification report says `ok = false`
3. Any manifest is missing `machine_label`
4. Any bundle kind is wrong (`inventory` vs `comparison`)
5. The cutover packet reports `requires_manual_review = true`

Manual review means a human must decide whether the differences are acceptable
before import/cutover. The tooling must not silently treat those differences as
safe.

## Production Release Entry Safety

`phase9_business_api_deploy.py` is offline by default. A dry-run only describes
configured paths and update keys; it performs no SSH, subprocess or network
inspection. `--apply` is accepted only for `--target prod` and only after the
runner validates a clean exact checkout, the frozen source archive, and the full
eleven-field identity from the formal BUSINESS scenario, plus operator identity,
cutover run, immutable rollback output, validated public-8443 reopen plan and
the production backup receipts. Before the first production write, those
receipts must prove identity, size, hash, reference and readback for the
database, service source/image, environment, Compose, Kong, feed and firewall.
The apply path uploads the exact source binding, applies migration 042,
performs Compose build and service replacement, restarts Kong, and reads back
the migration ledger, schema identity, both required running services and their
image identities.

Production client-IP handling is a deployment invariant. Nginx must overwrite
`X-Forwarded-For` with `$remote_addr`; the Business API may trust forwarded
addresses only from the exact Kong container IP `172.18.0.3`. The maintained
header directives are in
`business_api/nginx-forwarded-client-ip.snippet.conf`. Before any deploy,
Business API recreate, or minimum-client-floor recreate, the runner validates
the enabled `costflowx.conf` and Nginx syntax, then must prove
that `172.18.0.3` belongs to Kong on the active Compose network. After the
recreate it must read back the exact running-container environment value
`BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3`. A missing or different identity is
a blocking failure, not a warning.

The production smoke runner probes these four public entries through one
system-CA, hostname-verifying context:

- `/auth/v1/health`
- `/business-api/health`
- `/admin-api/health`
- `/ai/health`

Any blocking entry or business smoke failure returns a nonzero exit code.
Formal production smoke additionally requires the same BUSINESS scenario and
emits a release-evidence envelope with the complete identity and a separately
hashed machine result. Public-ingress evidence inherits and revalidates that
same binding.

The final signed build must use a new repository-external release workspace.
There is no `SkipBuild` or reusable 2.2.2 dist/release path. Its immutable
manifest binds the formal BUSINESS scenario/Gate and all eleven release
identity fields. The Sandbox receipt must bind that manifest and prove the
actual launched PID, process image path/hash and Authenticode signer. The one
no-cache build invocation emits Setup, Portable and required Full Setup as one
immutable asset set. Full Setup has an independent fresh-install, startup,
login and signature acceptance receipt.
Linux collectors independently rehash the formal scenario and Gate and validate
the producer descriptors embedded in that evidence. Windows host acceptance
independently reopens and rehashes every producer input before accepting the
actual launched signed image. These two layers do not use or introduce an
evidence-root/path-remap manifest.
The application-restore gate independently consumes the same formal BUSINESS
scenario/Gate before touching its loopback database and emits the complete
eleven-field binding plus the shared host re-hash receipt in its own immutable
artifact. Promotion rejects a restore artifact whose raw binding or BUSINESS
receipt differs, and re-hashes both restore child artifacts; no outer manifest
may supply a missing identity.
The one release-final full quality gate performs that same scenario/Gate host
preflight before compile or pytest, so a binding error cannot consume the single
planned complete-gate run.
Prepared promotion explicitly gates BUSINESS, candidate behavior, FULL-CLOUD,
application restore, current-source performance, full quality, signed build,
actual launched image and signed GUI acceptance; the former `staging`
aggregate is not accepted.
The FULL-CLOUD shipping-reachability receipt is mechanical rather than a
declared boolean: it hashes and parses the shipping entry sources to prove the
cloud edit/view/login guards and every retained analysis-override guard precede
local access, verifies the PyInstaller submodule filter and `Analysis.excludes`
binding against the exact forbidden-module set, and incorporates the runtime
authority audit. Any reachable local analysis service, SyncEngine, raw-source
finding or failed entry guard makes the terminal RED.

The explicit `phase9_public_ingress_cutover.py provider-sequence` action requires
both production acknowledgement flags and an operator identity. It executes only
the pre-validated sequence:

```text
Describe → close → Describe → reopen → Describe → close → Describe
```

Every command gets separate immutable stdout/stderr files and SHA-256 receipts.
The executor does not parse Tencent response semantics and does not claim the
port is closed or reopened from exit code alone. Final state is established only
by the existing provider snapshot and external public-probe verifier.
The bound verifier therefore proves, in order: original rule identity; first
close readback; external 8443 failure; four healthy `api.costflowx.com`
entries; exact-rule reopen/readback and elapsed time; second close/readback;
final external 8443 failure; and four healthy domain entries with unchanged
internal container communication. The release finishes with public 8443 closed.

Version assets are uploaded and read back first; `releases.win.json` is uploaded
last. After feed publication and post-promote smoke,
`release_promotion_manifest.py finalize` requires explicit apply acknowledgement.
It verifies the prepared/post-promote binding and clean exact checkout, proves
local and remote `main` are ancestors of the release-final commit, performs a
non-force fast-forward/readback, creates and reads back the annotated `v2.2.2`
tag, then creates and reads back the GitHub Release and every prepared asset
size/SHA. `release.ps1 -ReleasePhase Terminal` refuses to proceed without that
immutable GitHub Release evidence.

If version-asset upload, tag push, GitHub Release creation or asset upload is
interrupted, the next invocation first performs read-only same-identity
readback. It may resume only steps that are still missing when the existing
commit, annotation, size and SHA all match; it never recreates, overwrites or
replaces an existing object, and any mismatch fails closed.

## Rollback Evidence

Before final client release, record these values in the cutover ticket or
deployment record:

- `main_local_db_backup_path = <fill>`
- `server_postgres_backup_ref = <fill>`
- `authority_manifest_path = <fill>`
- `cutover_evidence_json = <fill>`
- `released_client_version = <fill>`
- `released_client_package_ref = <fill>`
- `readonly_fallback_client_ref = <fill>`

Every production `phase9_business_api_deploy.py --apply` run must also create
one new, immutable `costflow.business_api_deploy_rollback.v1` JSON file before
the first server source or configuration mutation. The deploy must stop when
the file already exists or any required binding cannot be proved. The JSON
must record:

- the exact `cutover_run_id` and operator identity for database rollback;
- the prior business_api source archive SHA-256 and its remote path;
- the prior env, compose, and Kong backup paths;
- hash-bound, validated public-8443 reopen evidence that changes only the
  public ingress rule and leaves container networking unchanged;
- exact database rollback, application source/config restore, container
  restart, and public-domain smoke commands;
- a trusted-proxy-preserving restore/restart path that keeps
  `BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3`, reproves the Kong container
  identity, and reads the exact value back from the restored Business API;
- the exact public 8443 reopen and reopened-state verification operations.

The prior business_api source archive SHA-256 is checked again by the recorded
restore command. The recorded restore/restart/smoke command set is evidence,
not an automatic rollback: an operator must execute it in the deployment
record's stated order and retain the resulting database rollback and smoke
artifacts. Rollback is not complete if Nginx no longer overwrites
`X-Forwarded-For` with `$remote_addr`, if `172.18.0.3` is not the active Kong
container, or if the restored Business API does not read back the exact trusted
proxy environment value.

## Rollback Direction

If a severe problem is found after the formal cutover:

1. Stop new writes through the new client.
2. Keep the old client in read-only mode only.
3. Restore server/Postgres from the recorded backup reference if server data is
   already corrupted.
4. Use the recorded authority inventory/cutover-evidence artifacts to determine
   the exact cutover attempt being rolled back.
5. Use the immutable business API rollback JSON for the exact database
   rollback and application restore/restart/smoke commands; do not reconstruct
   commands from memory.
6. Reopen public 8443 only with the validated public-8443 reopen evidence and
   only when the public-domain recovery path requires it; verify the original
   rule identity and TCP/8443 state afterward.
7. Do not re-enable old local write/sync paths as a recovery shortcut.

## Current Boundary

The current Phase 9 repository boundary supports:

- historical readiness/inventory/comparison tooling retained as non-runtime
  migration evidence only
- exact-H production application build/restart/readback with immutable rollback
- four-entry production smoke with blocking exit codes
- controlled public-8443 close/reopen/final-close command receipts
- feed-last promotion, main/tag/GitHub Release finalization and terminal binding

It does not yet automate:

- server-specific backup execution
- production import into cloud Postgres
- automatic execution of the recorded rollback command set

# Cloud Cutover Runbook

This runbook is the first-release execution path for CostFlow full-cloud cutover.
It only uses repository tooling and explicit operator-recorded evidence.
It does not guess server-specific backup commands or deployment mechanics.

## Scope

Use this runbook when you are preparing the one-time cutover from local-business
authority to cloud-business authority for the small-user first release.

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
- the exact public 8443 reopen and reopened-state verification operations.

The prior business_api source archive SHA-256 is checked again by the recorded
restore command. The recorded restore/restart/smoke command set is evidence,
not an automatic rollback: an operator must execute it in the deployment
record's stated order and retain the resulting database rollback and smoke
artifacts.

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

This runbook now has repository support for:

- readiness generation
- authority/comparison bundle export
- bundle verification
- bundle comparison
- cutover verdict generation
- final cutover packet generation

It does not yet automate:

- server-specific backup execution
- production import into cloud Postgres
- release-package publication
- automatic execution of the recorded rollback command set

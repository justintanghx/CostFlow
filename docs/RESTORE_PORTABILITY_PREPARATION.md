# Restore portability preparation

This preparation audit starts from integration commit
`2c56322e67256647ccafb540c9e614921fdba4b3`, tree
`cc3b9b1dcf2fbe2cf9c9df61159754c96d8e9130`. It concerns the retained
`phase9_local_dump_restore.py`, `phase9_application_restore_gate.py`,
`phase9_restore_business_verify.py`, expected-manifest capture and migration
rollback/reapply tools. Preparation and mocked tests do not qualify a production
backup, restore, application readback or container migration.

## Preserve the existing qualification

Reuse the qualified current-snapshot 086 migration rehearsal and its retained
evidence. Do not repeat it to manufacture a new application-restore receipt.
Its nested rollback/reapply and outer rollback demonstrate the bounded migration
contract on the rehearsed target; they do not establish a general downgrade or
production rollback procedure. See the recovery section of
[CLOUD_REGRESSION_RESTORE_NEXT.md](CLOUD_REGRESSION_RESTORE_NEXT.md) and
[CLOUD_QUALIFICATION_NEXT.md](CLOUD_QUALIFICATION_NEXT.md#p2打包安装升级和恢复).

The current release path requires explicit `--release-version 2.4.6`, the existing
isolated-target binding, and `--migration-rehearsal current-snapshot-086` on the
application gate. The restore CLI still defaults to historical 2.2.2; omitting
the current identity cannot qualify a current restore. Leave the existing
binding, owner/ACL preservation and current application gate checks intact.

## Inputs that must be ready before a real restore

| Input | Existing enforcement | Evidence still needed from an authorized owner |
| --- | --- | --- |
| Source and dump | Release commit/tree, source archive and canonical snapshot hashes; exact local dump SHA-256; current target/backup binding | Independent backup completion/readback, exact source database fingerprint, capture time and scope, provider/PITR coverage and recovery point. A Git commit identifies code, not the database. |
| Container image | Immutable digest, local image provenance, unique labeled container, verified identity, loopback port and owned cleanup | Accepted exact Supabase image availability and platform compatibility on the intended recovery host; image alone does not carry volumes or external configuration. |
| Roles, schemas and ACLs | Explicit least-privilege login and NOLOGIN owner placeholders, restore schemas, preserved owners/ACLs, BUSINESS role/RLS/permission checks | Reviewed required global role and membership inventory. Ordinary `pg_dump` excludes cluster-global roles; placeholders alone do not recover memberships or application credentials. Keep credentials outside these inputs. |
| Extensions and configuration | New exact name/version/schema and allowlisted effective-setting assertions below | Independently reviewed source requirements and proof that the image supports them; extension worker/service behavior and BUSINESS session overrides need separate readback. |
| Isolated target | Existing current binding requires distinct source/target fingerprints, approved identity, PostgreSQL 15.8, preserved owners/ACLs and constrained routing | Approved disposable target and its recovery/resource budget. A local mocked container is not this target. |
| BUSINESS | Expected table/data/account/RLS/permission manifest, formal scenario/gate producer binding, source identity, same-instance application and migration outcomes | Actual independently reviewed expected manifest and matching scenario/gate inputs, then restored application readback. Their absence remains a blocker. Never derive expected facts from the restored output to make the gate pass. |
| Rollback | Exact input/output identities, current migration hashes and rollback/reapply outcomes; owned-container cleanup | Approved operational stop/cutover/rollback triggers, exact previous service images and configuration, volume/external-file references, application compatibility, measured recovery time and owner. Cleanup is not a production rollback. |

Use the existing provider/server backup process described in
[STORAGE_LIFECYCLE_RUNBOOK.md](STORAGE_LIFECYCLE_RUNBOOK.md). Do not create a
second backup stack. Non-database files, mount contents, external decryption
material and separately operated services require their own approved inventory
and readback; neither a dump nor a container read API proves complete coverage.

## Extension and configuration assertions

The restore tool accepts repeated `--require-extension NAME=VERSION@SCHEMA`
and `--require-setting NAME=VALUE` before `--verify-command`. These specify
reviewed requirements; the tool does not discover or verify their source.
For example, synthetic inputs can request `uuid-ossp=1.1@extensions` and
`TimeZone=UTC`. These examples are not asserted production requirements.

Plan mode validates their syntax, preserves source/dump fingerprints and records
`runtime_requirements.status: pending` without Docker calls. Invalid or repeated
names fail before Docker. With no requirements, the status is `not_requested`.
An empty extensions list or settings map means that group was not requested;
a passed status covers only the supplied assertions.

In an independently authorized apply, the existing metadata query reads extension
names, exact versions and schemas, plus this fixed setting allowlist:

- `server_encoding`, `lc_collate`, `lc_ctype`, `TimeZone`
- `default_text_search_config`, `standard_conforming_strings`
- `shared_preload_libraries`, `wal_level`, `max_connections`

No requirement is interpolated into SQL, and no extension installation or setting
change is attempted. Extension identifiers support standard hyphenated names;
schema identifiers retain the existing restricted identifier grammar. Versions
are bounded to 64 characters and settings to 256 printable characters; an empty
expected value is accepted only for `shared_preload_libraries`. Use nonsensitive
configuration values only. Unknown metadata fields are omitted and malformed
extension/setting values are rejected.

After a successful dump restore, missing or mismatched requirements fail before
the BUSINESS verifier and follow the existing failed-receipt and verified owned
container cleanup path. A missing extension binary may already cause
`pg_restore` to fail; these assertions do not make an incompatible image usable.
Settings describe the effective `supabase_admin` psql session on the restored
database. They do not prove BUSINESS role/database/connection overrides,
extension workers, restart behavior or application correctness.

Runtime requirement success does not promote absent BUSINESS evidence:
`verification.status: not_requested` remains visible without a verifier.
Only the existing application gate can attest its required BUSINESS and bounded
migration outcomes. A plain restore receipt's `passed` status is scoped to the
requested operations, not whole-system recovery readiness.

## Auditable recovery and rollback record

Before any separately approved rehearsal, bind the accepted source/dump/image
identities, reviewed requirements, exact disposable target and existing approval.
Keep current and previous service images/configuration and the verified backup
references identifiable. Record the stop condition, authorized operator,
application health/readback criteria and recovery-time/RPO expectations.

Retain new output paths for the restore and application gates. Record UTC run
times, sanitized failure codes, source/target identities, artifact hashes,
BUSINESS outcome, migration rollback/reapply hash comparisons and cleanup
outcome. Do not overwrite accepted evidence. If identity verification fails,
the restore tool must refuse automatic deletion of the unverified container;
resolve it through separately reviewed exact cleanup.

Accept a recovery only after the authorized target passes actual restore,
BUSINESS readback and the applicable rollback checks. A failed application check
blocks cutover. No production backup read/copy, database/server connection,
container execution, Tencent call, CI run or paid resource is needed to validate
this preparation with synthetic fixtures.

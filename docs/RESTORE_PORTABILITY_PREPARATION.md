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

## Complete recovery preparation — 2026-10-03

The2026-10-04 [offline component refinement](rehearsal/recovery-components-offline-20261004/README.md)
implements bounded globals/multi-DB/file restore through the retained helper,
adds shared-snapshot oracle import, and corrects the minimum route to fresh
same-host single-DB admission. It supersedes the earlier blanket maintenance
freeze and distinct-host prerequisites below; production qualification is pending.

Workstream D extends the retained entries on qualified source `de6d657c`, and
coordinates with the owner's development integration `d0ccad1a` (tree
`4ad3622179e61d775ba9bac4aa0cf6491643fe0e`). It does not change integration refs.
[Fresh-cluster run37082582776](qualification/archive/2026-10-03-fresh-cluster-qualified/README.md)
qualifies synthetic fifteen-session/seventeen-fresh-proof recovery and TLS on
ordinary PG15.8. Real production data, Supabase globals and the ten-container
stack remain unqualified. Preserve that receipt, the saved `e7a82530` checkout
and the existing Python3.13.7 environment; no full/remote rerun is needed here.

The owner-reported Shanghai Lighthouse `lhins-aj1j9uqu` has four CPUs, 4GB RAM,
40GB root disk and 300GB/month traffic. The 05:38:28 UTC sample reports available
memory1,774,362,624 bytes, root13,866,549,248 bytes and swap204,800 bytes free.
Root space is about12.9GiB and fails the existing15GiB deployment floor. This
single stale sample cannot admit a new staging stack or concurrent production load.
A fresh, separately measured same-host single-DB diagnostic remains the minimum
recovery route; the15GiB deploy floor must not be reused for that route.
The UID/GID998 report and saved TAT `cmd-im4yg8hw` authorize neither backup nor
database/files/credential access. Recovery actions below require a separately
scoped owner operation through the existing administrative channel.

### Bounded consistent coverage

The consolidated [deferred operator package](rehearsal/daily-diagnostic-owner-update-proposal-20261003/README.md)
reuses the existing restricted command with one Content-only update, prepares an
inactive exact-body caller/version ledger, and includes a reproducible ten-service
source audit, backup-gap repair proposal and measured-resource worksheet. It
performs no production operation and requests no owner action during the resting
window. All production coverage, image and capacity decisions remain private
prerequisites; the accepted native synthetic lane is not rerun.

Reuse the existing backup operator and destinations. The legacy no-argument
`admin_service/backup.sh` remains the hourly single-`postgres` export and its
historical retention/transfer path. Its schedule, local file or success message
does not prove complete recovery or encrypted off-host retention. Do not install
this candidate, change cron, delete archives or increase backup frequency as part
of this preparation.
The [legacy terminal repair](../deployment/server-reference/BACKUP_TERMINAL.md)
now requires a nonempty TOC-readable hourly export and makes missing/failed daily
copy exit5 before any local rotation. It preserves local outputs and failed
partials. This repairs an observable false-success condition; the existing
encrypted-copy route is unchanged and complete production recovery remains open.

Prefer an online single-database dump and source oracle sharing one exported
snapshot. Existing `phase9_capture_business_restore_expected.py --snapshot-id ID`
(alias `--snapshot`) imports that snapshot after `BEGIN REPEATABLE READ READ ONLY`
and before its first query, through either its existing DSN or fixed SSH adapter.
Only a sanitized snapshot hash enters evidence. Use the matching database's
`pg_dump -Fc --snapshot=ID`; do not derive the oracle from the restored target.
[PG15 pg_dump](https://www.postgresql.org/docs/15/app-pgdump.html) supports this
online consistent dump, and [SET TRANSACTION](https://www.postgresql.org/docs/15/sql-set-transaction.html)
requires import before the first query. Keep the exporter open until both
consumers have imported ([snapshot lifetime](https://www.postgresql.org/docs/15/functions-admin.html#FUNCTIONS-SNAPSHOT-SYNCHRONIZATION)).

Complete coverage uses `capture.mode=coordinated_snapshots`: briefly fence/drain
all ingress/application/auth/pooler/background writers, export **one separate
snapshot per database**, capture globals/config/image identities under their
metadata-write fence, capture sequence values and establish an immutable/versioned
file epoch or existing file snapshot. A snapshot cannot be imported into another
database ([PG15 implementation](https://github.com/postgres/postgres/blob/REL_15_STABLE/src/backend/utils/time/snapmgr.c)).
Resume verified writers once this common boundary is established; serial dumps
and independent oracle queries may continue online. Preserve exact per-consumer
import/completion, exporter-close, common-boundary and control-plane/file epoch
readback hashes. Measure and bound transaction age, WAL retention, serial I/O,
production load and abort; a short writer fence does not remove dump costs.

Sequence values are [outside MVCC snapshot isolation](https://www.postgresql.org/docs/15/transaction-iso.html).
Capture every sequence's `last_value` and `is_called` during the common writer
fence in a hash-bound `costflow.fenced_sequence_values.v1` artifact, then replay
those accepted values **after** dump restoration and verify them before the
independent oracle. Oracle expectations for these non-MVCC values must use that
independently captured epoch. The coordinated record requires the per-database
sequence artifact and `restore_fenced_values_after_dump` policy hash.

If mutable files/control-plane changes cannot be tied to this epoch, the retained
`maintenance_window` contract remains a reviewed fallback: all writers fenced
through capture, positive quiescence readback and≤60minute maximum. This maximum
is a rejection bound, not a default downtime requirement. Coordinated mode uses
an explicitly reviewed `maximum_capture_seconds` bound≤26h instead, with both
the common boundary and completed capture fresh≤26h. Unexpected writers during
the boundary, missing epoch/sequence/key evidence, partial commands or resource
exhaustion invalidate capture; preserve partials and follow the accepted abort.

| Component | Required private recovery artifact and independent readback |
| --- | --- |
| Databases | Discover every non-template database first. Capture full custom-format dumps of `postgres`, `_supabase` and every additional discovered database, with owners/ACLs, large objects, schema/data/sequences and migration ledger. Record each exact hash/bytes and successful archive listing; database/default settings and ACLs need explicit metadata capture. |
| Globals | Existing authorized `pg_dumpall --globals-only` capture, with roles, memberships, role settings, ownership and tablespaces; include private credential hashes where needed. Map source roles/settings to fresh-image bootstrap roles and tablespace paths before any restore; never execute globals blindly over an initialized Supabase cluster. |
| Files | Exact reviewed persistent mount/file list with ownership/modes/symlinks and checksums, including custom PostgreSQL/pgsodium configuration and external AI/cache state where required. A live PGDATA tar is not a logical database backup. |
| Configuration | Active Compose plus every overlay, Kong/pooler rules, startup scripts, effective environment/secret references, external TLS and source/dependency identity. Values required for recovery stay encrypted/private; credential/decryption custody stays separately recoverable. |
| Attachments | File/object inventory linked to database references and verified content; if genuinely absent, a nonempty independently reviewed absence inventory. Missing Storage/Realtime containers do not prove attachments absent. |
| Images | Ten exact running container IDs → image IDs → registry digest/platform plus matching effective startup/mount/network/config identity; current and one verified rollback. Projection and retention use the Business image. Owner-observed tags are discovery inputs, not verified pins. |
| Oracle | Existing `phase9_capture_business_restore_expected.py` with explicit current release identity and authorized source read-only transaction. Import the same database snapshot before queries; capture schema/data/account/RLS/permissions, migration hashes and canonical BUSINESS expectations independently. Capture non-MVCC sequence expectations under the short fence; never derive expected facts from the recovered target. |

A serial PG15 custom dump and cluster globals are separate operations; the
coordinated boundary or accepted maintenance fallback binds databases and files.
[PostgreSQL15 pg_dump](https://www.postgresql.org/docs/15/app-pgdump.html) covers
one database and [pg_dumpall](https://www.postgresql.org/docs/15/app-pg-dumpall.html)
covers globals. The retained restore helper now has an explicit
[bounded component mode](../deployment/server-reference/RECOVERY_COMPONENTS.md)
which applies reviewed globals, serial mapped databases, sequence values and
private file/config/attachment staging. Actual key custody and service startup
still need private live readback; code/coverage validation does not grant scope.

### Coverage/oracle manifest and encrypted private transfer

The inert [coverage template](recovery_coverage_manifest.template.json) intentionally
fails validation until actual independently reviewed facts populate it. The
private scope inventory lists **every** discovered database/mount/external
dependency and binds positive absence decisions; the JSON descriptors bind its
hash and each complete nonempty artifact. Keep actual dump/global/file/config/
attachment/oracle artifacts, raw inventory and credentials outside Git, images,
TAT outputs and CI artifacts. Even hashes/counts can be private; sanitize a
separately approved summary before sharing it.

The retained ops entry has an offline branch which reads only the named JSON
record, not an environment file, artifact contents, Docker or the server:

```bash
python -B scripts/phase9_ops_backup_restore_monitoring.py \
  --recovery-coverage-manifest "$PRIVATE_COVERAGE_RECORD" \
  --expected-recovery-coverage-sha256 "$REVIEWED_COVERAGE_SHA256" \
  --expected-source-fingerprint-sha256 "$REVIEWED_SOURCE_SHA256" \
  --expected-dump-sha256 "$REVIEWED_POSTGRES_DUMP_SHA256" \
  --expected-canonical-snapshot-sha256 "$REVIEWED_CANONICAL_SHA256"
```

Exit0 means the record's contract/bindings pass; it explicitly reports
`external_assertions_verified=false` and `production_restore_accepted=false`.
It rejects incomplete components, omitted pooler metadata, floating image tags,
unsupported or unbound consistency epochs, overlong captures, stale records, derived or mismatched oracles,
plaintext transfer, collocated key custody, unverified readback/quota and
unbounded retention. It cannot establish the truth of owner/provider assertions.

The owner must choose **one existing private** destination: already-operated
OneDrive first, or an existing Tencent recovery/export destination whose actual
coverage and zero-added-cost quota/traffic are verified. A Lighthouse snapshot,
managed-database backup and Docker PostgreSQL export are distinct recovery
layers. Do not infer one from the other or use a new COS bucket. Retain the
selected existing policy, bounded byte ceiling and1–60day window; inventory its
present usage first. The repository does not activate rotation or delete remote
copies. If existing quota or retention cannot accommodate the capture without
spending/deleting, stop for the owner's concrete selection.

After that separate approval, the existing backup entry accepts this manual mode:

```bash
bash admin_service/backup.sh --encrypted-copy \
  "$PRIVATE_REVIEWED_BUNDLE_TAR" "$REVIEWED_BUNDLE_SHA256" \
  "$EXISTING_AGE_PUBLIC_RECIPIENTS_FILE" "$EXISTING_RCLONE_CONFIG" \
  "$OWNER_SELECTED_UNUSED_REMOTE_AGE_KEY" "$EXISTING_PRIVATE_OUTPUT_DIRECTORY"
```

The owner supplies the six concrete private inputs; this task creates none.
Use an already-controlled native X25519 age recipient and separately recoverable
decryption identity. [age's recipient-file interface](https://github.com/FiloSottile/age/blob/main/doc/age.1)
performs noninteractive public-key encryption; the wrapper rejects plugin
recipients and inherited `RCLONE_*` routing overrides. Existing `age`, rclone
and GNU timeout must be available. The initial preparation had no installed
`age` and used a synthetic encryption command, with no usable key. The bounded
native passphrase follow-up below subsequently qualified an isolated official
binary; the production recipient/key-custody route remains unqualified.

The bundle must be hash-bound, nonempty and at most1GiB. Existing output directory
must have mode0700 and rclone config0400/0600. The output filesystem must have
bundle-size plus3GiB free before encryption. Source hash is rechecked after
encryption; publication cannot replace an existing local ciphertext. Encryption,
upload and streamed readback each have600second TERM plus10second KILL bounds;
destination stat has60seconds plus10. One transfer/checker and one attempt per
stage are used. No retry loop, scheduling, remote creation or deletion occurs.

An existing destination or uncertain stat blocks upload. The wrapper uses
`copyto --immutable --ignore-existing --error-on-no-transfer --checksum` and compares the entire
ciphertext readback SHA256, limiting readback to ciphertext-size plus one byte.
[rclone copyto](https://rclone.org/commands/rclone_copyto/) ordinarily overwrites;
the installed1.60.1-DEV local-backend experiment also showed `--immutable` alone
overwriting. The explicit precheck and `--ignore-existing` are retained controls.
`--error-on-no-transfer` makes an existing-file skip return9, so a raced-in object
fails the transfer stage even when its ciphertext matches. Matching readback
alone proves bytes present, not that this attempt transferred them. Integration
review reproduced that false success on the retained local rclone backend and
verified both matching/different raced-in destinations fail without replacement.
Encryption in those tests is synthetic; no age or private-provider qualification
is implied. Require one exclusive writer across all clients and a unique remote
object key: stat/ignore-existing still cannot close a race between the backend's
existence check and write. No atomic provider object lock or concurrent-writer
no-overwrite guarantee is claimed. [rclone cat](https://rclone.org/commands/rclone_cat/)
supplies bounded readback. Success reports ciphertext hash/bytes/readback only,
with `retention_verified=false`. Failed/complete local `.partial` and `.age`
paths are preserved (successful publication uses a hard link); reconcile those
literal paths under the existing reviewed cleanup procedure.

### Restore, deployment and rollback gates

Use the retained local restore with the existing current staging binding and
formal application gate. Add `--recovery-coverage-manifest` and its exact
`--expected-recovery-coverage-sha256` **before** `--verify-command`; the coverage
source/dump/canonical hashes must match the caller, and its BUSINESS-oracle hash
must match the verifier's exact `--expected-manifest` bytes. Omitting this
optional complete-coverage input preserves the historical single-database test
path and cannot qualify whole-system recovery. The restored target's actual
globals/files/pooler/attachments/config/key readback is still required. For the
same-host diagnostic, use the component mode when its own measured budget fits;
the loopback application helper and no-network diagnostic retain separate scopes.

The restore entry defaults to1CPU/1024MiB, no swap,256 PIDs and json-file2MiB×1.
Explicit `--cpus 1–2` and `--memory-mib 512–2048` are syntax checked before Docker.
It verifies those live HostConfig values before database work; drift fails and
cleans only an identity-verified owned container. Images are locally inspected
against the supplied immutable digest before creation and `--pull never` prevents
an implicit acquisition. These limits bound that container, not the whole host,
application child processes or restore disk. [Docker's memory/swap semantics](https://docs.docker.com/engine/containers/resource_constraints/)
make equal memory and memory-swap limits disable container swap.

Before an approved isolated recovery, measure host/cgroup headroom and reserve
the selected container limit plus application/verifier overhead. Measure complete
database sizes, target data/WAL growth, images, raw and encrypted archives and
temporary clone requirements; a1GiB compressed archive does not imply a1GiB
target. The operator must supply a measured disk budget and stop on drift/OOM,
timeout, loss of routing isolation or unavailable controls. No new ten-container
target or restore load is admitted to production by its05:38 sample. A fresh
accepted budget can admit one same-host isolated DB container without any new
host; prefer that route. Only a measured scoped size/reserve failure justifies
selecting another already available target. Do not start ten services there
casually; synthetic/sanitized full-stack qualification uses existing cloud CI,
with no real production backups or credentials and no activation in this task.

Current restore uses `--release-version 2.4.6`, preserves owners/ACLs and requires
the existing `current-snapshot-086` application/migration rehearsal. It is not a
generic schema downgrade. Production deploy reuses `phase9_business_api_deploy.py`
and `production_deploy_gate.py`: fresh≤10minute live evidence;15GiB root free,
≤65% usage,≥12GiB projected afterward, backup directory≤3GiB; accepted hourly≤2h
and daily-secondary≤26h evidence bound to the exact source; current/rollback/
candidate image sets and exact per-service identities. Include database recovery
clone, image staging, temporary files and WAL/log reserve in projected bytes.
Do not lower these floors to accommodate the current sample.

Validate complete ordered migration hashes and prior schema/security ledger;
unrecorded partial migration or unsupported release/profile must fail before
mutation. Reuse the current deploy entry's maintenance/quiescence/verified clone,
configuration backup, immutable `--no-build --pull never`, image/runtime/log and
BUSINESS readback. Do not run the archived Supabase upstream Compose/init scripts.

Before public ingress reopens, failed migration/image/health/security/BUSINESS
readback triggers the retained `_restore_upgrade_maintenance` cutback: stop
writers, verify original DB/clone OID and metadata, restore exact configuration
and preceding images, prove old readiness, then restore approved ingress last.
After public writes resume, automatic DB cutback is forbidden: preserve the
current database and use reviewed forward repair or a separately approved
reconciliation. The historical `phase9_production_rollback_binding.py` emits a
2.2.2 binding and must not be reused as current2.4.6 rollback authority. The
current deploy entry's release-specific rollback is the retained path. Any
uncertain rollback keeps ingress closed and retains both states for the owner.

### Minimal future owner sequence and remaining barriers

1. Through the existing administrative channel, authorize one private scope
   inventory: all databases, ten current/rollback image/config/mount identities,
   actual backup/provider coverage and measured resource/traffic/quota facts.
   The report-only UID998/TAT route is insufficient; create no grants/keys here.
2. Select one existing private destination, existing encryption/decryption
   custody and concrete retention byte/day budget. Evaluate the same-host
   single-DB route with fresh measurements first; select another existing target
   only if its measured scope cannot fit.
   Choose capture/abort window, measured RTO and acceptable RPO; the historical
   hourly schedule is not a verified SLA. No selection or copying has occurred.
3. Approve one coordinated online capture with the brief common boundary, or a
   concrete maintenance fallback, using the inventoried source backup identity;
   privately read back every component and independently capture the source
   BUSINESS oracle. Encrypt the complete reviewed bundle, verify remote bytes,
   then record actual coverage/provenance; never upload a production dump to CI.
4. On the selected isolated target, privately reconcile globals/bootstrap roles,
   restore every database/file/config/attachment with matching image/key custody,
   run the retained current application/migration/security/auth/pooler/job readback
   and measure recovery time. Dispose only ownership-verified literal targets.
5. After release qualification and a new passing live capacity/backup/image gate,
   separately approve current deploy plus its maintenance-window rollback.
   No deployment, production mutation, CI activation, main merge or paid resource
   is authorized or claimed by this preparation.

### Native synthetic encryption follow-up

Starting from reviewed integration `1acafab6` (including skipped-transfer rejection
and signed-input parent-alias protection), an owner-authorized local follow-up
ran official age v1.3.2 against a 240,000-byte nonbusiness fixture. The official
[Linux/amd64 release](https://github.com/FiloSottile/age/releases/tag/v1.3.2)
archive SHA256 is `cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10`;
the independently hashed extracted binary is
`eb7dd1b518f0a307c99cd97782623c5321da049154b04acd2d98d21aa7bc9b2c`.
Only `age/age` was extracted into a private task workspace; no system install,
keygen, plugin, provider credential or persistent-access creation occurred.
Checksum verification against the official HTTPS release is recorded; a
maintainer-signature verification is not claimed.

The test-only passphrase was generated in memory and supplied through a private
controlling PTY with echo disabled before input. It never entered argv, env,
files or logs. Native encryption/decryption and transferred-ciphertext recovery
matched the source SHA256. Corrupted ciphertext, wrong/missing passphrase and
missing identity-file paths returned failure. Last-chunk corruption left
196,608 bytes of partial plaintext: decrypt into a private new partial path and
require **exit 0 plus complete expected plaintext SHA256** before any restore or
publication. File existence or an initial readable chunk cannot attest success.
Preserve failed partials for literal reviewed cleanup; do not accept them.

The already-operated local rclone 1.60.1-DEV backend copied/read back the native
ciphertext, rejected an existing destination and a real permission-denied copy,
and detected tampered readback. Matching/different destinations appearing after
the simulated missing-path stat both produced actual local rclone exit 9, preserved
their bytes and emitted no success receipt. Only that stat/write interleaving
was simulated; the local copy/skip operation itself was native. These tests
preserve `--error-on-no-transfer` and do not prove a provider's atomic creation.

The transfer test uses a clearly labelled adapter to supply the already native-
encrypted ciphertext of the **same** source bytes to the retained wrapper. This
qualifies passphrase crypto and local transfer as separate layers; it does not
claim production X25519 recipient encryption/custody or remote end-to-end recovery.
The [original sanitized receipts and hash index](rehearsal/native-age-synthetic-20261003/README.md)
contain no passphrase, raw plaintext/ciphertext, binary or private configuration.

Reproduce only in an authorized isolated Linux workspace with the verified
binary, existing rclone and the unchanged locked Python 3.13.7 environment:

```bash
COSTFLOW_TEST_AGE_BINARY="$VERIFIED_PRIVATE_AGE_BINARY" python -m pytest -q \
  tests/test_backup_native_encryption.py tests/test_backup_encrypted_transfer.py \
  tests/test_prepared_signing.py::test_prepared_package_rejects_parent_alias_output_inside_signed_input \
  -o junit_family=xunit1 --junitxml="$NEW_SYNTHETIC_JUNIT_PATH"
```

The native case is opt-in and reports an explicit skip when no verified binary
is supplied; it cannot silently claim native encryption qualification. The
executed selected set passed 22 tests with no skips. No full gate, CI or production
command was run.

The next owner decision is one concrete **existing private** destination/prefix,
an exclusive writer across all clients, existing separately recoverable recipient/
decryption custody, and measured available byte/traffic/retention quota. The
OneDrive configuration, authentication route and provider behavior are still
unverified. If exclusivity cannot be established, select an existing destination
with independently proven conditional create; do not replace that proof with
local tests. Provider atomic create, real recovery, production custody and full
installer qualification remain open, with no new retention or deletion scope.

### Existing OneDrive destination and metadata discovery proposal

The owner reported existing OneDrive, Google Drive, iCloud Drive and Baidu
Netdisk accounts at `2026-10-03 11:02:18 UTC` (private source marker
`Sentinel_1c171ddf1a508191b45ce2ec1aeb4f7f`). This is account availability,
not current server authentication, free quota, private sharing or upload approval.
Evaluate the already-operated **OneDrive** path first. Other existing accounts
are fallback candidates only after owner selection; this proposal adds no app,
account, subscription, credential, storage, grant or automatic job.

Repository facts establish why a current narrow read is needed:

| Source | Existing declaration; not live discovery |
|---|---|
| `admin_service/backup.sh` | Default `onedrive:costflow-backups`; daily copy; configuration selected by `COSTFLOW_RCLONE_CONFIG`. Historical missing/failed copy ended in local success; the [repository candidate](../deployment/server-reference/BACKUP_TERMINAL.md) now exits5 and skips local rotation. Installed bytes/behavior remain unobserved. |
| `admin_service/onedrive-upload.sh` | Default `onedrive:CostFlowBackups`; `/home/ubuntu/.config/rclone/rclone.conf` unless overridden; full backup-tree copy; deletes hourly objects older than 30 days and daily objects older than 180 days. |
| [release transition evidence](RELEASE_2_4_0.md#applied-transition-readback) | Historical compressed backups, OneDrive download/hash receipts and unchanged hourly/daily/01:30 jobs; evidence of an operated route, not fresh account access or full recovery coverage. |

`CostFlowBackups` and `costflow-backups` differ by a hyphen; never merge their
identities or assume the default currently executes. Neither installed script
may be invoked for discovery: both have writes, and retention has deletion
effects. A timestamp/size or historical "upload done" line cannot attest a
complete, current, encrypted backup.

**Handoff to the report-connection operator:** use the separate fixed-operation
approval path in [READ_ONLY_HOST_INVENTORY.md](READ_ONLY_HOST_INVENTORY.md#staged-action-time-approvals-drafts-not-requests-to-execute-now).
Do not extend or invoke saved TAT `cmd-im4yg8hw` for this purpose, add reads to
UID/GID 998, attach a grant, or expose arbitrary shell/paths. The following is
a scope specification, not an installed helper or a runnable approved command.
The operator resolves technical paths from existing job declarations and binds
the resulting exact files, binary/hash, host, operation body and action window;
the nonprogrammer owner is not asked to supply config paths or command strings.
The current startup/COS/output-isolation and effective-policy barriers still
apply. Preparation/publication grants no server execution authority.

1. **Local route metadata, separately approved, no network.** One no-argument
   operation on `lhins-aj1j9uqu` reports installed hashes and matching job
   schedule/user/timezone, the literal configured remote alias/type/prefix and
   the selected config file's existence/owner/mode. Candidate scripts are the
   documented `/opt/costflow/backup.sh`, `/opt/costflow/onedrive-upload.sh` and
   `/home/ubuntu/cf-backup.sh`; read only matching installed cron declarations
   and recognized nonsecret routing settings. Parse declarations without
   sourcing/evaluating shell or dumping cron, `.env`, logs or configuration.
   Unsupported syntax, multiple unresolved routes, inherited routing overrides
   or an unexpected path produces `unknown`/`blocked`, not a guessed fallback.
   The implemented first probe below does not execute rclone at all. A static
   allowlist extracts only a selected section name/backend `type` and recognized
   nonsecret route declarations. Other config fields, including token/secret
   lines, are discarded without parsing or emitting their values. No full config
   is copied, persisted or returned. Encrypted config returns an encrypted/
   unresolved type marker; no password prompt, token decoding/export, decryption
   or account reconnect. Actual rclone version/hash is later operator work,
   outside this first probe's execution scope.
   Stat only known CostFlow hourly/daily directory entries (bounded, no recursive
   walk), returning counts/bytes and at most the latest two artifact metadata
   records. Never open/hash/download a dump. Existing small sanitized checksum/
   completion receipts may supply a hash/source/completion binding; otherwise
   those fields remain null. Mtime is labelled mtime, not capture completion.
2. **Selected account quota/object metadata, separately approved after step 1.**
   Pin the actual existing drive and exact discovered prefixes in a new fixed
   scope. Internal rclone calls are limited to `about <selected-remote>: --json`
   and `lsjson --stat --no-mimetype` for at most two bound backup prefixes and
   the corresponding two known latest backup object keys. No root-folder
   listing, recursion, content read, transfer, link creation, config wizard,
   new consent or fallback to another account. Backend-native hash metadata,
   if returned, keeps its actual algorithm and is not relabelled SHA256.
   The operator reviews the installed backend version first; the local
   rclone 1.60.1-DEV test binary is not a server-version observation.
   Return numeric quota fields and generic existence/status codes only; retain
   null when unsupported. Existing sign-in use belongs to this approved private
   backend, never agent argv/environment/output. Do not run normal rclone against
   a writable live config under a promise of zero mutation: OAuth refresh can
   update stored tokens. A reviewed boundary must prevent durable config/session
   mutation and token renewal, or this step remains blocked. If that boundary
   is unavailable, obtain quota and Manage Access facts through the owner's
   already-signed-in OneDrive UI; account/session renewal is a separate approval,
   not an automatic discovery fallback.
3. **Privacy summary, no new sharing.** An owner-authorized existing-account
   permission read or OneDrive Manage Access view checks the selected folder
   and inherited access. Reduce the result to owner-view-complete yes/no,
   anonymous-link yes/no, organization-link yes/no, unexpected-access yes/no,
   inheritance-checked yes/no and `private_verified` true/false/unknown. Never
   return identities, emails, URLs, share IDs, bearer headers or raw permissions.
   Rclone quota/stat success alone cannot set `private_verified=true`. Missing
   owner visibility or unresolved inherited access leaves privacy unknown.

Proposed envelopes for operator review are one in-flight operation, no concurrent
backup/restore/readback load, local deadline 40 seconds, remote deadline 120
seconds and at most 8 KiB of sanitized output (1 MiB internal capture limit).
Target memory is at most 128 MiB for the metadata process chain; this limit is
not qualified until the existing execution boundary can enforce it. Use bounded
single-attempt calls, cleared routing environment and no debug/HTTP dumps;
terminate only the exact owned process chain on timeout/output/resource breach.
Fetch fresh existing host and monthly traffic-headroom metadata first. There
is no database/Docker operation, file-content scan or additional service in this
scope. An unenforceable envelope, required new tooling, authentication renewal,
unexpected route or privacy ambiguity stops the operation. Raw API output never
goes to TAT output, Git, CI artifacts or a public link; live sanitized metadata
remains in the approved private owner channel.

The minimum private result has observation time/host/operation binding,
installed-script and rclone hashes, job schedule/user, config-present/mode-safe,
selected alias/type/prefix, drive binding hash/type/region, quota total/used/free/
trashed (null allowed), prefix existence and at most two latest-object records
(nonbusiness key, bytes, mtime, optional prior completion/hash/source binding),
privacy booleans and generic error codes. It must explicitly keep
`production_restore_accepted=false`, `provider_atomic_create_qualified=false`,
`transfer_performed=false` and `discovery_execution_approved=false` in the draft.
Actual discovery receipts bind their own action-time approval rather than
copying the draft approval flag. No access or quota observation has been made
by this proposal.

Official semantics checked on 2026-10-03:

- [Rclone OneDrive](https://rclone.org/onedrive/) supports existing OneDrive
  remotes, but current hash defaults and server-version compatibility must be
  checked. QuickXorHash/SHA1 are not a SHA256 recovery oracle. Its link command
  defaults to anonymous scope, so link creation is excluded entirely.
- [Rclone about](https://rclone.org/commands/rclone_about/) returns quota bytes;
  absent fields mean unavailable/unlimited metadata, not proven spare space.
  [Microsoft quota](https://learn.microsoft.com/en-us/graph/api/resources/quota?view=graph-rest-1.0)
  notes that Personal quota includes multiple Microsoft services. Existing
  account ownership or nominal plan size cannot establish available capacity.
- [Rclone configuration](https://rclone.org/docs/) and the
  [pinned OAuth implementation](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/lib/oauthutil/oauthutil.go)
  confirm token updates can persist during authenticated use. Read-only content
  intent alone does not establish a read-only credential/config operation.
- [Microsoft drive retrieval](https://learn.microsoft.com/en-us/graph/api/drive-get?view=graph-rest-1.0)
  can provision a missing drive via `/me/drive` or `/users/.../drive`. Reuse only
  the already-established drive ID; do not discover by provisioning a new drive.
- [Microsoft permission reads](https://learn.microsoft.com/en-us/graph/api/driveitem-list-permissions?view=graph-rest-1.0)
  can include sensitive link fields, and a non-owner sees only permissions
  applying to that caller. Filter before output and require complete owner
  visibility/inheritance review for a private-destination claim.
- [Microsoft upload sessions](https://learn.microsoft.com/en-us/graph/api/driveitem-createuploadsession?view=graph-rest-1.0)
  expose conflict controls. This is API capability, not proof that the retained
  rclone path binds an atomic create-only precondition. The local race receipts
  and `--immutable --ignore-existing --error-on-no-transfer` remain insufficient
  to claim provider atomic create; that qualification stays open.

**Destination proposal:** reuse the verified active private OneDrive account and
its actual existing CostFlow backup namespace. Prefer the friendly name
`CostFlowBackups`; if the live route is `costflow-backups`, preserve that exact
route rather than create a second top-level folder. Subject to later write
approval, reserve an `encrypted-recovery` child outside the historical
`hourly`/`daily` retention selectors, with unique UTC-plus-bundle-hash `.tar.age`
objects, no overwrite and one authorized writer across server jobs, desktop
sync and manual clients. This is a proposed prefix, not a created folder.
Statically check the actual installed retention selectors before claiming the
child is outside their reach. Keep existing schedules and retention unchanged;
there is no new rotation/deletion policy. Current coverage validation accepts
a bounded existing policy of at most 60 days; a discovered 180-day or unbounded
offsite policy is not automatically compatible. Do not shorten/delete history
to make it fit: report the policy mismatch for later owner review.

Zero added spend is conditional on measured remaining quota accommodating the
accepted existing retention, planned complete encrypted bundles and version/
retry reserve, plus existing Lighthouse traffic headroom for upload and full
encrypted-byte readback. A single <=1 GiB transfer cap does not prove the whole
retention fits. Discovery performs no upload and cannot measure the missing
production bundle by reading business data. If capacity is insufficient, stop
and evaluate another owner-selected existing account; do not purchase capacity.

The later encryption route requires an **existing** accepted public age recipient
on the capture side, separately recoverable private identity held off-host,
existing account-recovery access and an owner-designated emergency custodian.
Only nonsecret recipient fingerprints/custody references enter receipts; private
identities, recovery codes and OAuth tokens never enter Git, CI, reports or the
ciphertext folder. The synthetic ephemeral passphrase supplies no production
custody. If existing usable identity/custody is absent, report the barrier;
create no keys or new sharing/access from this proposal.

After the read-only facts, ask the owner only to confirm reuse of the identified
account/private folder, who can recover it when the owner is unavailable,
whether it can remain dedicated to the CostFlow writer, and whether the verified
existing quota/retention and recovery window meet their needs. Technical paths,
drive IDs, command flags, token handling and resource enforcement are operator
work. A concise owner-facing draft is:

> 建议继续用您已经在用的 OneDrive CostFlow 备份文件夹，后续只保存加密副本，
> 不新增订阅或费用。先单独批准一次范围固定的检查，只确认现有备份位置、
> 容量、最近备份的时间/大小和文件夹访问范围；不会读取业务数据、上传文件、
> 创建密钥或修改权限。检查结果出来后，只需您确认继续使用该账户，以及您
> 不在时由谁取回备份；具体路径和命令由操作人员核实。

This is preparation for the integration owner/report operator to review, not a
permission request or an execution authorization. Current OneDrive access,
private sharing, quota, custody and complete production recovery remain
unverified until their separate evidence is accepted.

The earlier destination proposal's rclone command-shape probe used the already-installed local rclone
1.60.1-DEV with a private synthetic config containing just remote types and an
unrelated description, no credential fields. `listremotes --long` yielded the
selected alias/type; the output filter omitted the unrelated remote/description,
and the mode-0600 config hash stayed unchanged (0.116 seconds). Remote network
operations were not requested. The private synthetic receipt is
`/workspace/costflow-native-age-20261003/metadata-discovery-local/synthetic-command-probe.json`,
SHA256 `8ac0c74892bcc2dfac9658e0bee47e0f2bfdcea6988202da1abdffb37c407852`,
ordinary seven-day test output. This verifies a local command shape, not the
server version, live credential boundary, OneDrive access or the proposed helper.
That destination proposal was documentation-only and needed no repeated full
product/recovery gate.

### Implemented first local metadata operation

[`scripts/ops_backup_metadata.py`](../scripts/ops_backup_metadata.py) now implements
the first local step. It is a temporary, standard-library-only metadata helper,
not a backup/capture/transfer service. It never starts a subprocess, executes
rclone/backup scripts, contacts an account, reads dump bytes, opens `.env` or
process environment values, writes a file, modifies permissions or deletes
anything. Static shell declarations are parsed without sourcing, `eval` or
command substitution; defaults are labelled **not effective environment values**.
Effective running-job routing, host identity, account access and recovery
acceptance remain unverified. The cloud target must be independently bound by
the owner/operator; the helper's instance label is an expected target, not a
cloud identity observation.

The scoped reads are:

- The three documented script basenames beneath `/opt/costflow`, `/opt/supabase`
  and the specific CostFlow/Supabase children of `/home/ubuntu`. Discover at most
  two directory levels; do not descend into volumes, database data, storage,
  backups, personal folders or an arbitrary caller path. Hash only those bounded
  script source files; return no source lines.
- Matching CostFlow/Supabase cron files plus the exact root/ubuntu cron spools,
  reducing output to matching script/schedule/user and allowlisted nonsecret
  routing declarations. No raw cron or unrelated command/secret values appear.
- The two documented root/ubuntu rclone config files and narrowly validated
  `rclone.conf` declarations under the known config/rclone directories. Return
  selected alias and allowlisted backend type only; no tokens, drive/account IDs, passwords,
  client secrets, descriptions or other accounts. No config hash is emitted.
- Known local CostFlow hourly/daily/cluster backup directories and compatible
  declared `backups` roots. Stat matching final filenames; ignore temporary
  suffixes. Report count/bytes and the latest two objects per directory. A small
  existing `.sha256` sidecar supplies only a **recorded assertion**; invalid
  sidecars are visible as invalid. `hash_verified=false` and `completed_at=null`
  remain true for the statted files because their content was never opened.
- The already-defined optional owner recovery-metadata record, if present,
  within its 8 KiB, closed-schema boundary. Return it as a prior assertion with
  `local_artifact_binding_verified=false`; do not equate that record to a current
  dump or independently accept its completion/readback claims.

Reads use descriptor-relative `O_NOFOLLOW` traversal, checked root/ubuntu
ownership, no writable ancestors, ordinary single-link files and before/after
inode/size/time checks. Resolve the existing ubuntu home UID from filesystem
metadata, without NSS/account-network calls. Config/owner metadata must be
private. Size, entry, deadline, ownership, alias/schema or output violations
return one fixed blocked JSON record without partial success or raw errors.

The helper refuses execution from the repository and rejects every argument.
Only a root-owned, mode-0400 `probe.py` inside a root-owned mode-0700 ephemeral
`/run/costflow-backup-metadata-<exact-source-SHA256>` directory can pass its
source binding. Ubuntu 22.04 `/usr/bin/python3.10 -I -S -B`, cleared environment,
trusted standard-library paths and the host namespace are checked before target
reads. Address space is limited to 128 MiB, CPU to 5 seconds, descriptors to 32,
core dumps disabled, report/file-size ceiling 8 KiB; internal alarm 37 seconds,
outer timeout 40 seconds plus 3-second kill grace. The filesystem traversal has
its own 35-second deadline, 512 entries per directory/2048 total, eight script
maximum, 128 KiB individual text/64 KiB config/1 MiB aggregate text limits.
No file is opened for writing; the size limit permits bounded stdout capture.

The exact temporary execution body is in
[`ops_backup_metadata_probe.command.txt`](ops_backup_metadata_probe.command.txt),
with no trailing newline. Its hashes, literal ephemeral entry and inactive
approval/scope fields are bound in
[`ops_backup_metadata_probe.scope.json`](ops_backup_metadata_probe.scope.json).
Source SHA256 is `c3b1b483334fbad2d8e0c07050240f1b444c3483d5b8ca34f254d66b6f9e61d9`;
body SHA256 is `f8e361277f83a6beb9296fbc85ae2dfc17a8e8e4ef6fbfd5d8bc61106956c4a6`.
Neither artifact stages, installs or executes anything. All staging, execution
and retirement approvals are false; the actual interpreter hash/action window
are intentionally null. No new operator identity, grants, keys, saved command
or permanent installation is required or performed by this preparation.

**Ops handoff:** verify the published source/body hashes, existing interpreter
identity, fresh host headroom and trusted exact-target/private-output route.
Obtain one action-time owner approval that explicitly includes placing this
single private ephemeral helper and running this exact no-argument body. Use
owner custody through the existing private console or an already-qualified
channel; do not expand UID/GID 998 or invoke/modify `cmd-im4yg8hw`, add a new CAM
grant or silently substitute arbitrary shell. Any existing path collision stops
staging; no overwrite. Proposed retirement is only the two literal paths in the
scope record, through a separately reviewed cleanup list. The probe itself
contains no staging or cleanup code. TAT startup/COS/output-isolation barriers
are not solved by this helper.

Owner-readable purpose/scope for later review:

> 这次只检查服务器上的备份元数据：确认现有备份脚本、两条 OneDrive 备份
> 路径的静态配置，以及本机备份文件的时间、大小和已有的小型校验记录。
> 不执行备份或 rclone，不访问网盘、不读取备份正文或业务数据，不上传、
> 删除或修改账户、权限、定时任务。操作人员将使用一次性私有程序；放置
> 程序和执行这一次检查仍需单独批准，现有只读报告命令保持不变。

Focused validation covers actual synthetic descriptor/file operations,
redaction and traversal, malicious shell/config/schema inputs, symlinks/hardlinks,
permissions, file replacement, input/deadline/output budgets, startup/source
binding and exact inactive artifact hashes. A native Linux Python 3.13.7 child
also ran the collector on synthetic files with the actual kernel resource limits;
it explicitly did not qualify the runtime preflight. Python 3.10 compatibility
is source-checked with its grammar, compatible standard-library APIs and Ruff
`--target-version py310`; native Ubuntu/Python 3.10 execution is not claimed.
No production or authenticated-remote operation has run.
The final focused set passed **138 tests** (50 new probe tests plus 88 retained
host-inventory regressions), no failures/errors/skips, in 0.65 seconds. Ruff,
format, documentation consistency and the inert rebuild-reference check passed.
[Original synthetic JUnit and hash-bound qualification](rehearsal/local-backup-metadata-synthetic-20261003/README.md)
are archived separately from the earlier native-age and destination-draft work.
The existing host reporter SHA256 remains
`13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.

### Owner-console delivery with fixed runtime and one approval

The original probe above remains byte-for-byte unchanged. The later delivery
packet replaces the earlier staging/interpreter-null draft for the proposed
**single local metadata operation**; the old scope and its evidence remain
historical, unchanged. The owner does not need to find a Python hash, choose a
temporary path, install software or create any permission.

- [Nonsecret upload program](rehearsal/owner-backup-metadata-delivery-20261003/costflow-backup-metadata-owner-20261003.py)
  embeds the exact 30,254-byte probe in a plain bytes literal. The reviewed
  delivery code compiles that hash-verified literal to reuse its filesystem
  reader; it does not fetch or evaluate external source. The repository delivery
  template has an empty payload and its direct entry is blocked.
- [Short Chinese owner instructions](CostFlow-本机备份检查-一次性操作说明-20261003.txt)
  require one upload and two pastes in the existing retained **OrcaTerm private
  console**. Their 747/625-byte chunks concatenate exactly to the
  [1,372-byte fixed launcher](ops_backup_metadata_owner.command.txt). The owner
  uploads the program under its fixed name to `/tmp`, without overwriting an
  existing object, then pastes both chunks in the same terminal within ten
  minutes. No hash calculation, API execution or fixed reporter command is used.
- [Closed approval scope](ops_backup_metadata_owner.scope.json) binds source,
  package, launcher, instructions, literal cleanup paths, resource limits,
  freshness policy and all runtime hashes. Existing host Python 3.10.12 SHA256
  `45692c3da2492563eabf0a8f5dc18d20dc9c34ffe3a18202563e00bae684be91`
  comes from the previously verified owner bootstrap/V3 identity. The launcher
  checks that identity and the existing env/timeout pins before staging.

The console launcher opens the upload once with no-follow/nonblocking flags,
checks exact size, checksum and stable identity, and seals both that snapshot and
its numeric file identity in separate Linux memory descriptors. Isolated Python
executes the sealed snapshot. The upload is not reopened as executable source.
Root/Ubuntu 22.04, trusted standard-library files, no loader preload, host/systemd
namespace, at least 384 MiB MemAvailable and 1 MiB free `/run` are checked before
staging. Instance selection remains bound to the owner's existing trusted
console connection; the probe does not attest a Tencent instance identity.

One action-time approval covers uploading this one fresh nonsecret file,
creating the root-owned mode-0700 `/run/costflow-backup-metadata-<probe SHA256>`
directory and mode-0400 `probe.py`, running the existing fixed metadata body
**once**, and retiring only those two newly created paths plus the exact fresh
upload. Consuming the upload before execution prevents a concurrent stale
snapshot from running again after the temporary lock disappears. Existing
paths, replacement files and unexpected directory contents are preserved;
retirement checks original identities, uses unlink/rmdir only and never recurses.
Cleanup failure is visible. An interruption without a terminal receipt requires
later inspection of the exact paths, without an automatic retry or broad cleanup.
There is no permanent installation, new account/key/storage/grant, TAT action,
UID/GID 998 change or reuse of `cmd-im4yg8hw`.

Delivery and child each have a 128 MiB address-space limit (256 MiB combined
maximum); CPU limits are 8/5 seconds, descriptor limits 48/32, core dumps zero.
The 64 KiB delivery file-size ceiling permits only its bounded source staging;
probe output remains 8 KiB and combined stdout 12 KiB. The outer deadline is
55 seconds plus three-second kill grace, the child 40 plus three seconds. No
database/backup job, network account access or production load is part of this
operation.

Native compatibility is now tested on an isolated build from the official
[CPython v3.10.12 tag](https://github.com/python/cpython/tree/v3.10.12), pinned to
commit `b4e48a444ea02921ce4b701fe165e6cfd4cf5845`. **29 native Python 3.10 tests**
pass, including real sealed-memory snapshots, bounded child capture, actual
kernel resource limits, synthetic source staging/retirement and the unchanged
collector. **79 project-Python focused tests** pass. This proves the tested
engine/standard-library paths; it does not qualify actual Ubuntu host preflight,
OrcaTerm execution, production restore or OneDrive. The retained Python 3.13.7,
saved e7a82530 checkout and original report helper are unchanged.
[Packet, native output and qualification](rehearsal/owner-backup-metadata-delivery-20261003/README.md)
record the exact tested identities and delivery status.

At the original packet's publication, its scope had no unresolved runtime
hash/window fields, while both Library saves were blocked by a connection
failure before any create. Its frozen scope records that preparation state.
Parent subsequently completed the identical ordered Library batch and obtained
the one owner approval; the actual outcome is recorded below. Those later
events do not turn the original synthetic qualification into production
metadata/restore acceptance or authorize another execution.

### Actual owner receipt: permission block, cleanup completed

The earlier packet/delivery status is its immutable preparation snapshot.
Parent subsequently saved its identical bytes to Library and the owner approved
the single operation at **2026-10-03 12:08:49 UTC**. At **12:13:36 UTC**, parent
forwarded the actual owner-console receipt: outer `local_probe_blocked`, inner
`unsafe_ownership_or_mode`. The receipt reports the fresh upload, created probe
file and created directory all removed. No backup configuration result was
obtained; the generic error does not identify the failed path or how far the
collector progressed. This is an executed, blocked metadata operation, not a
restore/destination qualification. [Normalized receipt and diagnosis evidence](
rehearsal/backup-metadata-permission-block-20261003/README.md) preserve that
distinction and the parent-reported Library identities.

The approved probe/package/launcher/instructions/scope remain unchanged at
commit `6237554cadef421de1b5d3cf4134439f21e55fec`. No chmod, ownership change,
production retry, new helper installation or report-command/grant change has
been performed by this workstream. The owner approval was for one attempt;
a later diagnostic is a separate proposed action, not a retry authorized by
that receipt.

The source uses a root-only reader for interpreter/stdlib/ephemeral-entry
preflight, then a collector reader allowing `{0, UID owning /home/ubuntu}`.
An ordinary ubuntu-owned mode-0750 directory, mode-0755 script or private
mode-0600 file is accepted when that UID was derived. There is no blanket
root-only application-file assumption. Conversely, if `/home/ubuntu` itself is
root-owned, that derivation supplies no nonzero ubuntu UID: another UID's files
will be rejected. GID/group names are never used by this policy.

Every ancestor is checked. General files/directories reject group/world write
bits (`mode & 0022`); private rclone/config metadata leaves reject all
group/world access (`mode & 0077`). These distinct causes share the same error:

| Category in execution order | Possible rejected metadata |
| --- | --- |
| Runtime/ephemeral preflight | Non-root interpreter/stdlib/source ancestor, or group/world-writable ancestor; much of this was already checked by the successful outer delivery preflight. |
| Script discovery before source reads | `/opt/costflow`, `/opt/supabase`, `/home/ubuntu`, selected depth-two project/scripts/admin_service/config directories or the three script basenames; mode 0775/0777 or a UID outside the derived allowlist. |
| Cron | `/etc/cron.d` and matching entries; `/var/spool/cron/crontabs` ancestors plus root/ubuntu spool files. Mode 1730 is rejected on the spool directory before the optional leaf is tested. |
| rclone configuration | Known/declaration-bounded config ancestors, or `rclone.conf` mode 0644/0640 or a disallowed owner UID. No config hash/content is returned. |
| Backup metadata | Known/declared backup directory ancestors and matching final files/sidecars, including artifacts owned by a service UID such as 999 rather than root/derived ubuntu. |
| Optional owner completion record | Existing `recovery-metadata.json` with group/world access or owner outside the allowlist, for example UID 998. |

**Confirmed compatibility defect, actual first failing path still unknown:**
the [official Ubuntu cron 3.0pl1-137ubuntu3 source package](
https://archive.ubuntu.com/ubuntu/pool/main/c/cron/cron_3.0pl1-137ubuntu3.debian.tar.xz)
sets the spool directory to root:crontab and **1730** in `debian/cron.postinst`.
The original general-ancestor rule rejects its intentional group-write bit.
An actual synthetic directory with that mode reproduces the same error even
when no cron leaf files or matching scripts exist. Ubuntu's normal cron layout
therefore cannot pass this part of the current collector. Earlier synthetic
fixtures used private 0700 directories, so they did not cover this platform
layout. This finding does not prove that cron was the first rejected path on
the owner's host. Preserve system permissions while diagnosing it.

The minimal next proposed action is the
[874-byte fixed stat command](ops_backup_permission_diagnostic.command.txt):
one paste in the existing owner private console, no upload or staging. It
executes only existing coreutils `stat` on **34 fixed known paths**, with a
cleared C environment and ten-second timeout/two-second kill grace. Return
requested path, numeric UID/GID, numeric mode and type only. No regular target
file contents, source/config tokens, dumps, directory enumeration, account-name
lookup, rclone, backup jobs or mutations are involved. Missing optional paths
produce their normal fixed-path errors and stat exit 1; that is useful diagnostic
information, not acceptance or a reason to retry the full probe.

Stat reports a leaf symlink without printing its target. It may resolve an
intermediate directory symlink, so these observations cannot establish the
original descriptor-relative no-follow trust contract. The command also does
not discover the nested project paths or declared extra config/backup paths.
If a first-path distinction remains necessary after these fixed observations,
prepare a separately reviewed, fixed-path metadata check for that exact path;
do not expand this command into a recursive scan or read content through a
failed trust boundary. A future corrected collector needs fresh reviewed bytes
and execution approval; this diagnostic is not that correction or permission.

### V2 after the owner's 12:33:17 UTC permissions report

The owner-forwarded stat event `Sentinel_c37bef178d58819198417bbccd0b794e`
reports `/var/spool/cron/crontabs` as numeric **0:112, mode 1730**, root's leaf
as 0:112/0600 and ubuntu's as 1000:112/0600. The private rclone file is
0:1000/0600 beneath ubuntu-owned ordinary directories; that file's GID is not
an unsafe-access condition because its group permissions are zero. These are
forwarded observations from a separate owner action, not a server invocation or
independent no-follow verification by this workstream. The prior V1 receipt
remains blocked, and its one execution approval remains consumed.

The new [V2 collector](../scripts/ops_backup_metadata_v2.py) retains the ordinary
reader's rejection of group/world-write paths. A separate **fixed stat-only**
branch opens the cron directory through root-owned, nonwritable no-follow
ancestors, requires exactly root UID 0, GID 112 and mode 1730, then stats only
`root` and `ubuntu` leaves. Those must be single-link ordinary files with their
observed UID, GID 112 and mode 0600. It never opens either crontab's contents.
A changed identity, symlink, unexpected owner/group/mode or absent spool appears
as optional metadata drift/absence. That cannot suppress useful core static
metadata; a deadline still stops the operation. No production chmod/chown,
blanket group-write exception or NSS name resolution is involved.

Content scope is the three observed scripts, the one observed private rclone
configuration, and bounded checksum sidecars within the three observed backup
directories. It does not discover nested home/project directories or follow
script-declared extra paths. It reads neither system-cron content nor an optional
owner completion record. `matching_system_cron=[]`, the unread flags and
`cron_job_routing_complete=false` make this incomplete routing evidence explicit.
A result of `metadata_only` does not accept a backup, configuration credential,
effective route, remote destination, full hash or production restore.

Permission failures now include fixed stage/path-category/reason codes and
numeric observed UID/GID/mode/link/type data. They omit arbitrary path input,
exception text, configuration values, credentials, dump contents and unrelated
remote names. No-follow I/O failures retain their stage/category too. A blocked
child's diagnostic survives the delivery wrapper.

The [versioned owner packet](ops_backup_metadata_owner_v2.scope.json) binds
new source, package, launcher and [Chinese instructions](CostFlow-本机备份检查-V2-一次性操作说明-20261003.txt).
The original six V1 artifacts stay byte-identical to commit `6237554c`.
The V2 launcher remains two console chunks, **750 and 820 bytes**, beneath the
observed 900-byte paste limit, with the original host binary pins and resource
caps. It removes only its root-private staging source/directory. It preserves
the uploaded program: a stat/unlink pair cannot guarantee deleting the same
inode when its owner can replace the pathname between those calls. Accordingly,
**one execution is an approval constraint, not a technical one-shot lock**.
The instructions require one launch, no retry and fresh approval for any later
execution; the owner may dispose of their own fresh upload through the existing
file UI after the receipt.

[Focused evidence](rehearsal/owner-backup-metadata-delivery-v2-20261003/README.md)
qualifies the synthetic collector, permission diagnostics, sealed launcher,
bounded child capture, staging cleanup and preservation race regression using
project Python 3.13.7 and native Ubuntu 22.04 Python 3.10.12. The Ubuntu fixture
uses the actual 0/1000/112 numeric identities in a network-disabled, read-only
container with a private 16 MiB synthetic tmpfs, 256 MiB memory and one CPU.
That container is in this execution workspace; it is not an additional stack on
the Tencent server. Its Python package revision differs from the pinned host
binary, so this is not live host preflight qualification.

Next, save the exact V2 program and instructions in Library, then obtain a fresh
owner approval bound to these hashes before any server execution. Do not reuse
V1's approval, TAT command, UID/GID 998 report access or earlier diagnostics as
execution authority. Even after a useful V2 result, selecting the exact existing
private OneDrive folder, encryption-material custody, retention limit and an
authorized provider readback remains separate work. No keys, storage, account,
production dump, deployment, migration or CI activation is created by this V2.

### V3 proposal after the owner's V2 stat-observation block

The parent forwarded owner event `Sentinel_d5fd88ba7a60819194ccdfdabae2d9d9`
at **13:07:03 UTC**: V2 delivery/inner probe were blocked by
`backup_metadata.backup_artifact.group_or_other_writable`, observed UID/GID
1000:1000, mode 0664, ordinary file, one link, allowed UIDs `[0,1000]`.
The receipt did not identify the file key/directory. It reported root-private
probe/directory removal and upload preservation, not independently rechecked
by this workstream. That V2 approval is consumed. Do not change host permissions
or retry V2; no new production operation follows from this receipt.

The mistake is treating a stat-only artifact observation as a content-trust
check. [V3's reviewed proposal](rehearsal/owner-backup-metadata-delivery-v3-20261003/README.md)
uses explicit **partial-observation schemas**, with coverage always unknown.
Strict runtime/home identity and script/config content-read checks remain.
Each optional script/config/directory receives an explicit absent, unsafe unread,
unavailable or observed record, retaining useful independent observations.
Backup/sidecar leaves use repeated no-follow stats; neither body is opened.
Writable/foreign-owner/nonregular/link/race flags cannot authorize content access.
Nonregular sizes do not become dump-byte totals. Sidecar hash assertions are
not read in V3 and stay unknown. Config credentials remain redacted and unused.
Cron, system-cron/completion/extra-path exclusions remain unchanged.

The existing package/resource/stdout caps stay fixed. Per-file oversize and
local directory observation limits become visible incomplete optional records;
global resource/deadline/output failures still block. When necessary, omit only
artifact detail rows with explicit counts, while preserving all fixed sections
and aggregate warnings. Matching stat pairs do not imply an atomic snapshot,
backup completeness, credential validity, routing, transfer or recovery.

[The new scope](ops_backup_metadata_owner_v3.scope.json) and
[Chinese proposal/instructions](CostFlow-本机备份检查-V3-修订方案及一次性操作说明-20261003.txt)
are for parent review first. V1/V2 byte evidence is frozen. No V3 server execution,
permission change, Library save, transfer, deployment or CI activation is
performed by this preparation. After proposal acceptance, exact Library delivery
and fresh V3 owner approval are still required. Destination privacy, existing
encryption custody/retention and real full-stack/data restore remain unqualified.

### Owner-forwarded V3 result and existing OneDrive metadata proposal

The parent forwarded owner event `Sentinel_6752a60c89b88191bb1a48f990db5565`,
observed **13:33:13 UTC** on 2026-10-03 and received at **13:34 UTC**.
[Sanitized result and provenance](rehearsal/owner-backup-metadata-v3-result-20261003/README.md)
bind its reported probe SHA256 to the frozen V3 source at `9bff9acb`.
The no-error, untruncated `partial_observation` supplies three installed script
hashes, declared `onedrive:CostFlowBackups`/config routing, selected config type
and permissions, user-cron stat permissions, and four local artifact size/mtime
observations. The home artifact is mode 0664/untrusted. Sidecars were absent;
no dump/sidecar contents, hash, completion, remote account, effective job routing,
privacy or restore was verified. Bounded config bytes were read and credential
fields discarded; no token was decoded, used for authentication or returned.
Cleanup is owner-reported, not independently checked here. The one V3 approval
is consumed. The earlier V3 proposal remains frozen preparation evidence, not
the current execution history; this result grants no new operation.

The new [existing OneDrive metadata review scope](rehearsal/onedrive-existing-metadata-proposal-20261003/README.md)
selects that exact declared route and two known keys. It supersedes the earlier
generic directory `lsjson --stat` command suggestion **for this next proposal**:
upstream v1.60.1 can enumerate a directory or its parent, so use exact keys with
`--stat --files-only --no-mimetype`, plus quota. This performs no root/sibling/
children listing or content request. Client root-item/path bootstrap metadata
must be explicitly within the final approval; a strict zero-root-item-metadata
scope cannot use this rclone shape. The installed rclone path/hash/version,
existing drive/region/override binding and enforceable memory boundary remain
unknown. Those need a separately approved local identity step before any fresh
remote packet/approval; workspace rclone is not a production identity.

The revised proposal permits **existing authentication maintenance only after
explicit new approval**, correcting the prior blanket no-renewal draft for this
separately reviewed action. Ordinary refresh can use an existing stored grant,
rewrite the existing config and create/remove auth temp/`.old` files; it never
authorizes new login, consent, account, scope, credential export or backup-object
deletion. Source review also found that config-save failure can be logged while
the metadata call exits zero, and OAuth has its own bounded internal retry loop.
The future packet must sanitize and surface these failures, enforce its reviewed
envelope and stop without rerun, credential rollback or repair. No OneDrive
account call, new runnable remote packet, server invocation, grant expansion,
transfer, deletion, deployment or restore has occurred in this workstream.

[Focused offline evidence](rehearsal/onedrive-existing-metadata-proposal-20261003/offline-checks.json)
records four successful local synthetic CLI-shape checks, 18 byte-identical
frozen artifacts, and a negative Go startup check under the old 128 MiB
address-space cap. Do not treat that cap as a qualified rclone resident-memory
limit. Official upstream source inputs have a [hash manifest](rehearsal/onedrive-existing-metadata-proposal-20261003/source-review.json).
No product code changed or broad/full cluster rerun was performed. Remote
quota/object metadata, privacy, encryption custody, retention, transfer and real
production-data/ten-container restore remain separate unresolved gates.

### Minimal local OneDrive identity packet and practical memory readiness

The parent requested a small local diagnostic rather than requiring a perfect
sandbox or an invented memory floor. The [new fixed local identity packet](rehearsal/onedrive-local-identity-owner-20261003/README.md)
reuses the frozen V3 reader and its sealed-memory launcher. It observes the two
normal rclone candidate paths, streams bounded SHA256 reads, executes exactly one
existing safe binary's `version` with `/dev/null` config, and extracts only
selected config routing enums/binding hashes/override-presence flags. It returns
current available memory and measured helper/child RSS without setting Go's
address-space limit. It neither stages root files nor calls an account, refreshes
tokens, changes config, creates a unit/grant or alters reporter/TAT authority.
Candidate order does not claim the effective scheduled PATH. No token/private
ID is returned; the bounded credential-bearing config bytes are locally read
and its token fields discarded without decoding or authentication.

This supersedes the preceding proposal's mandatory before-version manual code
review, 384 MiB free-memory floor and mandatory kernel-memory boundary as local
readiness requirements. The narrow diagnostic trusts the existing root-owned
ordinary binary and reports its actual identity. One fresh reviewed helper and
owner approval remain required before **local** server execution. The exact
upload fits the existing 64 KiB cap; its two console chunks remain under 900
bytes. The repository template itself refuses direct unsealed execution.

For the later three-call quota/exact-file operation, choose a responsible budget
from those measured facts, bounded time/output and owned-child RSS monitoring.
An existing cgroup/systemd transient unit is optional hard enforcement only
after its exact creation/retirement is scope-approved; do not change production
security or add paid infrastructure to satisfy a hypothetical sandbox. The
monitor is a polling watchdog, not a kernel hard RSS cap. Provider initialization
can fetch root/path metadata and ordinary existing OAuth renewal can use the
provider and replace auth config/temp/`.old` files. A new approval must explain
that limited network/auth maintenance; no new login, consent, permissions,
upload, backup deletion or sharing follows. Privacy/transfer/real restore gates
remain separate. This preparation executes neither the server nor an account.

### Preferred low-burden local identity check

The parent requested eliminating another 63 KiB upload/launcher ceremony for
this purely local prerequisite. [Two independent complete pastes](rehearsal/onedrive-short-local-check-20261003/README.md),
**880 and 895 ASCII bytes**, now provide fixed binary/stat/SHA256/local-version
and selected-config enum/drive-binding-hash observations. They use cleared
environment and timeouts; require safe fixed executable and private root:1000/
0600 config boundaries; never stage files, change permissions, call an account
or output tokens/raw config. Config traversal uses no-follow directory/leaf
descriptors and a bounded read. This diagnostic does not claim atomic identity
or effective scheduled PATH. The larger packet remains byte-identical as a
fallback for a specific need; it is no longer the preferred owner prerequisite.

Parent review and a fresh local-only approval cover one use of each command,
through the existing private owner console. There is no Library/helper upload
or staged-source cleanup in this route. No server/account invocation has occurred
here. Eleven exact-command synthetic cases passed on native Ubuntu/Python 3.10.12
with the existing checksum-matched Debian rclone. The blocked official-release
download is recorded honestly, without retry or authenticity claims. Later
remote metadata access must separately explain provider initialization and
existing-token/config maintenance; it still excludes upload/deletion/sharing/
new login or permissions. Real recovery and destination acceptance remain open.


### 2026-10-03 owner local observations and v1.74.3 metadata packet

Owner-forwarded events `Sentinel_2cd6740fc1348191bc1a2f0e146957bb` (14:53:38 UTC)
and `Sentinel_a78e55b8849881918b5cbf2ab1d89981` (14:54:57 UTC) establish reported
local rclone v1.74.3 path/hash/stat and the selected OneDrive Personal drive hash.
The null reported region remains ambiguous; the runner checks the documented
absent-region global default internally. No independent host/cloud identity or
remote-account result is claimed. Both local paste approvals are consumed.

The [bound metadata packet](rehearsal/onedrive-metadata-owner-20261003/README.md)
archives those observations and compares the exact owner executable hash/size
with the executable in the official ZIP, whose digest matches official published
release checksums over normal HTTPS. PGP/tag signatures were not independently
verified. Seven official v1.74.3 source files are hash-bound. This supersedes the
prior v1.60.1/null-identity proposal without changing any frozen V1/V2/V3 packet,
short local pastes or larger local identity fallback.

The next owner action is one explicit approval covering quota/two exact keys,
necessary root-item/path bootstrap and existing-token refresh/normalization with
private config replacement/normal auth-temp cleanup. One 15,760-byte noncredential
upload and one complete 705-byte hash-checking paste run a bounded sanitized
observer, reusing five existing process/identity helpers; no local prerequisite
cycle, new backup/Graph framework, scope/grant, permission repair, staging
directory or CI activation. v1.74.3 config backups use randomized `.old` names;
Save can attempt twice at low-level-retries=1 and fail only through stderr.
Any stderr/nonzero/binding/resource failure stops further calls. The wrapper
never repairs config, rolls back rotated tokens or blindly cleans auth files.

31 project tests/29 subtests,16 native Python3.10 tests and7 isolated packaged/
official-binary local-fixture checks passed; nanosecond timestamp validation was
fixed for Python3.10. No account/server call or full product/cluster rerun.
Quota, private destination/retention, encrypted transfer and real production-data/
full10-container recovery remain unqualified until their separate terminals.

### 2026-10-03 15:18:12 UTC owner approval; receipt pending

The parent forwarded owner approval `Sentinel_eb436c8ad33c819193258a285d4c904e`
for one bounded OneDrive quota/two-key attempt including necessary parent/root
metadata and ordinary existing-token refresh/save. The
[separate approval/delivery record](rehearsal/onedrive-metadata-owner-result-20261003/README.md)
binds the unchanged dd6435ef packet, exact15,760-byte program and705-byte paste;
Library delivery is parent-reported, not independently fetched here. Owner
execution through the retained selected OrcaTerm connection is the sole
executor; this workstream must not call the server. Receipt remains pending;
there is no retry, altered program, broader search, repair or transfer authority.
The prepared scope/qualification retain their historical preparation state.

### 2026-10-03 15:21 UTC completed owner metadata observation

The [bounded owner result](rehearsal/onedrive-metadata-owner-result-20261003/owner-forwarded-result.json)
reports234,397,840,179 bytes free (218.30GiB), and the exact daily object at
174,699,150 bytes / `2026-10-02T16:01:07Z`, matching forwarded local V3 stat.
This is not full-hash identity, capture completeness or consistency evidence.
The hourly key is `not_observed`, not a verified HTTP404: reviewed v1.74.3
OneDrive `NewFs` can suppress a failed parent lookup, and files-only `StatJSON`
can return null for absent/directory/excluded-root cases. Do not infer the
hourly file was not uploaded or rule out every internal lookup failure.
Config changed under approved existing-auth maintenance, reported safe after
the call; stored-token persistence remains unproven and auth-temp files were
not inventoried/cleaned. The one-attempt approval is consumed. No retry,
config/token rollback, credential repair or additional remote check follows.
Private destination, encryption custody/retention, transfer and complete real
recovery remain separate. This workstream has not called the server/account.

### 2026-10-03 15:39:46 UTC A/B approval and same-host TAT preparation

The parent forwarded literal owner approval
`Sentinel_647e19172f348191a2983f386a0767ff` for the limited fixed-operation
channel/helper (A) and existing-backup same-host isolated trial (B). D does not
interpret C. The [reviewed proposal and first fixed resource candidate](rehearsal/same-host-recovery-tat-proposal-20261003/README.md)
preserve the report command and15GiB floor, constrain the existing exact target,
and describe owner bootstrap/access, agent/override restrictions and remaining
restore guards. No new grant, command, helper installation or host invocation
has occurred in this workstream. Approval does not prove these controls exist.

The candidate embeds a standalone Python3.10 local backup/resource helper into
one parameter-disabled command. It reads bounded meminfo/root statvfs and only
the exact dated daily file, two installed backup/upload scripts and root/ubuntu
crontabs. It emits full SHA256/stable-file flags, a format enum and sanitized
schedule/mention facts, with per-file visible failures and no payload/command/
credential output or copy. It never admits or starts recovery; no full gate
rerun. Exact size/hash and focused/native checks are bound in the proposal.
Saved e7a82530/Python3.13.7 and the existing reporter remain unchanged.

The15GiB/65%/projected12GiB constants belong to production deployment; they are
unchanged. The historic12.91GiB root sample fails deployment, but does not
prohibit the read-only check or independently budgeted small diagnostic. Same-
host recovery still needs a fresh complete archive/data/WAL/temp/Docker/production-
reserve and memory/health budget, enforced limits and job non-overlap. Those
measurements have not been accepted. The retained restore uses default Docker
networking plus a loopback port, so it requires a tested no-network/no-port
adapter before this trial. ID-scoped TAT Invoke permits user/cwd/timeout/COS override fields; no verified
existing enforcement boundary or bootstrap capability is available here.
One public pinned-image pull also failed on this workspace's Docker backing
store capacity; no complete Supabase image, restore container or production
payload was acquired. No retry, prune, platform change or data transfer followed.

### 2026-10-03 new fixed command and actual settings readback

The owner created `cmd-580w5nc8` and reported its separate exact-resource policy
association (`Sentinel_cd9aa11973848191b686257c2b46da61`,
`Sentinel_062e7c9652e081919f793572545c8e30`). Two authorized bounded TAT settings
reads succeeded from this selected environment. All settings matched, but the
saved body omitted only the final LF:11668B/`9e7f628b…` instead of the frozen
11669B/`a579a1…`. **No Invoke was sent.** The frozen proposal/program/body remain
unchanged. [Caller, exact readback and EOF comparison evidence](rehearsal/backup-check-client-readback-20261003/README.md)
record the blocker and a successfully tested native Python3.10 EOF variant,
whose embedded Python is byte-identical. Execution still requires exact body
restoration or explicit acceptance of that bound wire variant.

The new adapter reuses the accepted report transport and requires no additional
mediator. It rejects all override fields and uses a separate designated one-shot
ledger; old report state/approval are not reused. Record the current worker and
state continuity, effective no-COS/custody and existing startup acceptance before
live execution. Current private read activation does not enable execution.

### 2026-10-03 16:41:33 UTC one bounded fixed backup check completed

The parent explicitly accepted only the reviewed final-LF EOF serialization,
without widening A/B scope or changing the frozen program. The adapter now
accepts exactly11668B/`9e7f628b…`, reread all settings and invoked `cmd-580w5nc8`
once using the existing new unconsumed D ledger. [Actual result and acceptance](rehearsal/backup-precheck-result-20261003/README.md)
bind invocation `inv-w9f5wwgcvf`, task `invt-w9f5wwgcvg` and RequestId
`8f8a56d1-ea9d-4c3f-b53d-b2eef0b69606`. Root available13.01GiB/usage66.86%,
MemAvailable1.57GiB, SwapFree54.69MiB. Both installed script hashes and cron
hashes were observed, but the selected daily returned
`selected_file_unavailable_or_unsafe`; no daily SHA or readability was obtained.
This does not diagnose absence/corruption or the effective schedule.

The check explicitly refused recovery admission and created no container/DB.
Its ledger is terminal/consumed, the private execution flag is disabled again,
and no automatic retry, wider read, repair, restore or transfer follows. The
exact EOF selector rejects every other body variation; frozen packet/helper,
original policies and old report state remain unchanged.345 client checks pass;
the independently budgeted real restore remains blocked on the stated facts.

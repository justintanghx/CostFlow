# CostFlow 2.4.0 release status

Updated 2026-09-27 10:17 UTC. **Signed local assets are ready; production release
awaits the reviewed zero-fee storage transition, fresh capacity preflight and final delivery qualifications.** No 2.4.0 production migration, deployment,
asset upload, feed promotion, version-floor change, main update or tag/release
creation has occurred. The user authorized packaging and release, then requested
that remaining V2 work be completed before publication. Further P1–P5 performance
research and P6 remain deferred under the previously agreed scope.

## Frozen candidate and verification

- Product candidate: `69f8f8849f0583e74b34e57601b86b024e11ec6c`.
- Tree: `0d560d6870ed575225b729095fd5ed3ffadc568a`.
- Retained full Gate: 8344 passed, zero failures/errors, 35 additional subtests,
  one existing manual opt-in skip; real PostgreSQL lane 658 passed with zero skip.
- Product build inputs remain the exact passed archive; the later local restore
  health-probe repair is separately qualified operational tooling. The archive is verified byte-for-byte across 1474 files (1515 ZIP entries
  including directories). Isolated build-only Git metadata binds the real
  commit/tree without switching or modifying the primary checkout, or registering
  another task worktree. No Gate waiver or result rewriting was used.
- The retained build entry generated and signed the asset set once. Certificate
  `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896` and its CA chain passed; application,
  Setup and Full Setup Authenticode are Valid. Portable and Full package contain
  the same signed application bytes. Packaged `--self-test` exited 0 with
  `SELFTEST_OK`, including native imports and Qt offscreen initialization.

| Asset | Bytes | SHA-256 |
|---|---:|---|
| CostFlow-Full-Setup-2.4.0.exe | 181139224 | `49eaad40027b2cf2fc3812c445cb0b4482bbd7abb264be9350766375434cdb36` |
| CostFlow-win-Setup-2.4.0.exe | 184093800 | `ea9e3ccd23713e9d5a344a9aba2c2b4bd869840f8cfe8f07fca2437a3a21a6a9` |
| CostFlow-win-Portable-2.4.0.zip | 179622694 | `92f0a0fe0d5bddde6e397ef8e6abe2f341b1d341c9936aa307a9d7086d23fa8c` |
| CostFlow-2.4.0-4ea6ae8ed6de-full.nupkg | 179623904 | `4ea6ae8ed6dec6de5912108888950e84495dd24717b63b508f1809b0358faa9d` |
| CostFlow-2.4.0-a160857d08ec-delta.nupkg | 112326053 | `a160857d08ec9cee1985373e5ffef009116f3195c795aec8bf2c39c439bd1c02` |

Signed-build manifest SHA-256:
`2299ad3e6e60ffd5321d2010eac52a7d80af549f4472f6f04d9bd0643f336972`.
Prepared feed SHA-256:
`e8c5c7539505833070bd17cbfe8367044cef4a15a58257a92cb555702ee516d3`.
These are local preparation artifacts, not public release readbacks.

The server image was built locally from the same archive. Its real API, repository,
executor and retention modules import successfully under Python 3.13.15,
psycopg 3.2.3 and orjson 3.12.0. An isolated network-disabled development process
returned health/version responses and was stopped; this is not production
database/authentication readiness. Docker archive SHA-256 is
`704aeaacfdb12560fca1016b766566458b3a2b2a1849588ea7d0b3a2b32c901c`
(113348096 bytes). Archive config image ID is
`sha256:9abff2effd64af7a63416e8ca6c00fc4dcc31f36ea7544b9fe1a7e5a86ffbcb8`;
the local Docker manifest-list identity is
`sha256:4a4617b57fafc01a21c783d40a29f0d62dc95b40b6495017d08eee0143deff78`.
The eventual loaded production image must be read back, not inferred from the
manifest-list ID. No image was loaded or built on production.

## Actual production blockers

Read-only capture at 05:44 UTC found 12965244928 bytes free (about 12.07 GiB),
68% root usage, and 5219314420 bytes in the backup directory (about 4.86 GiB).
The retained deployment contract requires at least 15 GiB free before deployment,
at least 12 GiB projected after deployment, at most 65% root usage and at most
3 GiB in the backup directory. All three directly observed checks fail; projected
migration/recovery space is not yet qualified. The historical 2.3.4 capacity
exception was explicitly limited to that image-only release and is not reused.

Production remains on source `c2f889cb`, migration 060, with 34411 source rows,
4193678127 database bytes and zero queued/leased/running compute jobs at the
read-only capture. V2 requires migration 086 and a verified recovery path; merely
replacing the desktop or server image is insufficient. Current application images,
backups, configuration, database and user files were not modified.

The existing 05:00 UTC production dump is 1726593002 bytes. Its archive header was
read successfully, but the slow local transfer was interrupted at 222920704 bytes
while the required capacity decision is pending. The partial file and interruption
record are retained, explicitly unqualified. At that checkpoint no full restore or production-data
upgrade/recovery pass had been established; subsequent results are below. This
does not invalidate the completed synthetic
060-to-086 rehearsal and retained PostgreSQL Gate, whose environment limits remain.

## Remaining delivery work

### Current authority: existing infrastructure only, 2026-09-27

The user explicitly rejected expansion and additional charges. The 80 GiB
proposal below is superseded and must not be executed. No paid order, package
upgrade, new disk, or production restart was submitted. Continue on the existing
40 GiB host, retaining the signed candidate, backup coverage and recovery checks.
The next evidence is a complete existing-backup restore and measured migration/
recovery footprint, plus individually reviewed obsolete release artifacts.
Historical financial snapshots are not disposable merely because they occupy
space: migrations 067--069 retain revision-bound access to them. Do not delete
that history or treat PostgreSQL row-count estimates as actual empty-table proof.
Any cleanup still requires its exact reviewed manifest; the current numerical
deployment gates have not been changed.

### Existing-host validation, 2026-09-27

The existing daily archive was downloaded completely from the already operated
OneDrive backup location: 1726592927 bytes, SHA-256
`a1270f48b946d45ffd5a0030fe7c9d0b513f3a512466865c53356c65f59b8c10`,
matching the original server file. Earlier partial transfers remain unqualified.
An isolated, network-disconnected PostgreSQL 15.8 container restored all archive
sections, owners and ACLs. Fresh-image prerequisites included existing source
roles and the source-identical GraphQL wrapper that Supabase records as an
extension member: pg_dump includes its ACL but omits its definition. Its single
ACL entry was reordered and then restored; no archive assertion was discarded.
The restored database has 34411 source rows, 440 project-master rows, 46536
historical rollup rows, 876 runtime snapshots and migration ceiling 060. Both
production and this restore have no cron.job relation; the pending HTTP queue is
empty. This is a database-archive restore, not complete cluster/IdP qualification.

A full custom export with internal compression disabled, streamed through zstd
level 3 with a 128 MiB long-distance window, produced 205138189 bytes versus the
original archive's 1726592927 bytes (88.1% smaller). The 6042235454-byte raw stream
was decoded and verified byte-for-byte by SHA-256
`507e56352adeb04719bdcb3ce2d928b03b3eaac291338fe95e473e6055319008`.
Local export took 263.896 seconds and added 147591168 RSS bytes. These are local
operational measurements, not production throughput or V2 performance acceptance.
The original backup counts/frequencies, all historical data and numerical deploy
gates are unchanged. Applying a new backup format still needs exact scripts,
restore/readback qualification and a reviewed transition/recovery procedure.

Creating a production-data recovery clone exposed an inherited-image health
probe defect in the local rehearsal. The image's CMD-SHELL pg_isready probe has
an outer Docker timeout of two seconds, shorter than pg_isready's default.
During cloning, Docker kills the shell and leaves an orphaned pg_isready child.
PostgreSQL runs as PID 1 and interprets that child's exit 2 as a crashed server
process, restarting the cluster. A process trace identified pg_isready PID 274
as the same PID in the crash log. Production overrides the image with a direct
CMD probe and a five-second outer timeout; do not attribute this local failure
to production or to WAL_LOG versus FILE_COPY.

The local restore tool now explicitly uses `exec pg_isready ... -t 1` inside a
retained two-second outer bound. Health checks remain enabled; this changes
neither product nor production settings. The new command-boundary regression
failed before the repair; all 18 focused checks and Ruff pass after it. A fresh
container created by this exact tool revision restored the entire decoded archive
(pre-data/data/post-data: all exit 0) and passed both clone strategies and recovery.
The baseline fingerprints match the original archive for all original columns in
107 public tables; no PostgreSQL restart occurred in any measured stage.

One earlier FILE_COPY clone completed. Using its verified identity, the actual
060-to-086 upgrade, injected migration failure rollback and database cutback
passed. Upgrade took 12.791 seconds and generated 83529000 WAL bytes; cutback
took 8.399 seconds and generated 142792 WAL bytes. The schema, migration ledger
and all original columns in 107 public tables match after cutback. These are
local diagnostics and do not erase earlier failures. The repaired fresh-container run subsequently passed: default WAL_LOG clone
25.693 s / 3351906704 WAL bytes; FILE_COPY clone 16.807 s / 615024 WAL bytes;
060-to-086 upgrade 9.119 s / 83161536 WAL bytes; actual cutbacks 8.336 s and
8.349 s. Injected migration failure rolled back. Schema, migration ledger and
all original public-table columns match after cutback. These local results do
not promise production timings; the compact restored database is smaller than
the live 4193678127-byte database and cannot substitute for that capacity input.
No production mutation or new infrastructure charge occurred.

The operational deploy helper now explicitly selects FILE_COPY inside its existing
PostgreSQL 15.8 identity/quiescence/ACL/settings/recovery guards. The local restore
probe and deployment checks pass together (231 tests); backup inspection and
restore-stream checks pass (22 tests). Complete `.dump` and `.dump.zst` files are
recognized, and decoder failure cannot be treated as restore success. This is
a separately qualified operational-tool revision, not a new product build or
a claim that the earlier full Gate executed these later tool changes.

### Capacity follow-up, 2026-09-27 06:12 UTC

The user's continuation was interpreted as resolving capacity while retaining the
deployment thresholds, not accepting the historical image-only exception.
Read-only inventory found one fully allocated 40 GiB disk, no second durable
filesystem, and 12963233792 bytes available on root. Docker reports only
742.2 MB reclaimable, including images whose rollback eligibility still needs
individual review; this is not an approved deletion list.

The backup excess is recurring, not just old release debris. The existing hourly
script retains dumps for 70 minutes and daily dumps for 1430 minutes. At the
capture it retained two hourly dumps of 1726593002 bytes each and one daily dump
of 1726592927 bytes, already exceeding the 3 GiB backup-directory ceiling. The
separate daily SQL export occupies another 1732470280 bytes. Deleting one old
file without addressing retention would not make the next backup cycle compliant.
The database is approximately 3.91 GiB; its required recovery clone, candidate
image, migration growth and WAL must also fit the projected-free-space gate.

The existing OneDrive daily archive `daily/costflow-20260927.dump` has the same
1726592927-byte size and QuickXor value as the server copy. Server SHA-256 is
`a1270f48b946d45ffd5a0030fe7c9d0b513f3a512466865c53356c65f59b8c10`.
This is inventory/checksum evidence, not a full remote SHA-256 readback or restore.
The 13:00 local-time hourly dump was absent from the queried OneDrive path;
the existing upload job runs daily at 01:30, not after every hourly backup.
Do not assume an hourly archive is offsite before deleting its local copy.

A read-only direct OneDrive download was also attempted. Its observed throughput
was about 0.09 MiB/s, implying over five hours for this archive. Only the
identity-checked task-owned local transfer processes were stopped; the 22020096
downloaded bytes remain as an explicitly unqualified `.partial` file. No backup
was deleted, retention changed, disk resized, image removed, or production
service/database/feed modified. The signed assets and successful Gate remain
unchanged. A reviewed production storage/backup-retention change is required
before this release can advance; general continuation is not treated as an exact
cleanup manifest or permission to weaken recovery protection.

### Superseded expansion proposal, 2026-09-27 07:15 UTC

The user approved continuing with a production storage and backup-space policy
adjustment while preserving existing backup coverage. This authorizes preparing
the concrete change, not an unpriced purchase or an unannounced shutdown.
Read-only recheck at 07:14 UTC found 12977885184 root bytes available (68% used),
5219606528 backup-directory bytes, the same fully allocated 40 GiB disk and all
ten existing containers running.

The proposed target is an 80 GiB system disk and a 10 GiB backup-directory ceiling.
Keep the existing hourly/daily retention and OneDrive schedule. Five overlapping
dump-sized files during midnight rotation are about 8.04 GiB at today's size;
10 GiB provides a bounded directory allowance rather than removing that check.
Retain the separate root-free, projected-free, usage, backup freshness, target,
hash/readback and exact image checks. Reserve a provisional additional 18 GiB
for the approximately 3.91 GiB recovery clone, WAL, migration growth, backup/export
overlap, image loading and operational growth. Combined with the retained 12 GiB
post-deployment floor, that proposal requires at least 30 GiB free before the
operation. The 18 GiB allowance is planning headroom, not a measured upper bound:
the production-data rehearsal must check it before deployment, and any excess
requires a revised budget rather than omitting costs.

Tencent's current [Lighthouse upgrade procedure](https://cloud.tencent.com/document/product/1207/51730)
states that system-disk expansion can accompany a package upgrade, potentially
requires shutdown/restart, and packages cannot be downgraded. The selected
instance's actual eligible package, supplementary charge, renewal price and
maintenance window remain unconfirmed. The available browser is at the Tencent
login page; user login is needed to obtain the account-specific quote. No order,
shutdown, disk operation, backup deletion or gate-code change has been performed.

Before execution, bind the instance identity and exact offered package/price;
verify backup/recovery readiness and obtain the concrete paid-operation and
maintenance authorization. After expansion, read back the actual block device,
filesystem, free space and existing service/image identities. If partition growth
did not occur, diagnose it before any filesystem command. Infrastructure recovery
uses the verified backup/snapshot and service recovery path; do not promise a
package downgrade or disk shrink. Then implement and verify the approved capacity
policy in release tooling, preserving the signed product bytes and explicitly
binding the deployment-tool revision separately. Storage expansion is release
capacity work, not evidence that the deferred V2 performance targets passed.

1. Resolve the capacity/backup-retention decision and qualify actual production-data
   upgrade, recovery, old-client/server compatibility and signed installation/update.
2. Pass fresh backup/image/capacity preflight, deploy the prebuilt image and migration
   under the retained recovery procedure, and verify authoritative business smoke.
3. Upload immutable assets, publish feed last, complete the real 2.3.4-to-2.4.0
   canary, then version floor and main/tag/GitHub Release/download readbacks.

Real IdP/session/sleep and third-party entry qualifications remain unverified;
packaged self-test is not a replacement. Original reference-environment performance
targets, deferred P6, and unresolved historical Lark conflicts/unauthorized cleanup
remain separately documented. No new continuous implementation or A/B work started.

Local evidence and frozen assets are under
`C:/Users/thuai/AppData/Local/Temp/CostFlow-240-release-69f8f884-20260927/`.
Initial Windows PowerShell 5 UTF-8 parse failure occurred before build and is
retained; running the unchanged source under installed PowerShell 7 completed the
build. An initial probe named a nonexistent executor module; the corrected probe
used the actual Compose entrypoints and passed. Neither required product changes
or rebuilding signed bytes.

## Concrete zero-fee storage transition (prepared, not applied)

The user forbids expansion or increased fees. No purchase, production write or
cleanup has occurred. The existing 40 GiB instance, backup schedules and numerical
deploy gates remain the boundary. The previous expansion proposal is superseded.

Two existing backup producers can retain the same content and schedules using
streaming zstd level 3, one worker, a 128 MiB long-distance window and checksums:

- `/opt/costflow/backup.sh`: complete `pg_dump -Fc -Z0` archive -> `.dump.zst`.
  Complete local export/restoration qualified 205138189 compressed bytes versus
  1726592927 bytes for the existing archive. Original source/metadata are retained.
- `/home/ubuntu/cf-backup.sh`: retain `pg_dumpall`, compress to `.sql.zst`.
  A read-only pass over the actual existing cluster SQL archive produced
  199700065 bytes versus 1732470280 gzip bytes. Decoded SQL SHA-256 is unchanged:
  `7375ff18ca8568b37562b8c12189598331fb9712fb9334852a593d8e6575b058`.
  The on-server encode/decode/hash pass took 107.78 s; reported maximum child RSS
  was 151604 KiB (not aggregate pipeline memory). This proves lossless format
  conversion, not an independently qualified full cluster/IdP restore.

Both prepared scripts passed `bash -n` as LF bytes. They verify the compression
checksum before publishing `.tmp`, preserve hourly 70-minute/daily 1430-minute
retention, and recognize both old and new complete formats. The cluster script
also gains `set -euo pipefail`, so a failed dump cannot publish an apparently
successful compressed archive. OneDrive destination and frequency stay unchanged;
new transition artifacts require explicit upload/readback on that existing path.
No second backup stack or paid service is introduced.

The exact original -> prepared script SHA-256 bindings are:

- `backup.sh`: `e37f82ffa89e18911987201477f6ba8176890c011fde0e9fad4dd031cd8ebc75`
  -> `67892ba789ed7bb5a8d7db828f7f913888ccc8c970de6d3a0289626022df6621`.
- `cf-backup.sh`: `409bba872ed43ff6be3b95390dfb2e124181ff43323ce1f06ccb85d8487ee4d6`
  -> `aa1c41a3d8071000eefcbb2d361135925fd9c0a496e0d1b745fb31fe868e5c08`.

Before switching either script, preserve and hash-bind its exact original bytes,
owner and mode. A failed new export leaves the old complete archives usable.
Rollback restores those exact scripts; new compressed archives remain readable
using `zstd -dc --long=27`, followed by the appropriate retained restore entry.
Do not overwrite an uncertain remote artifact, change cron frequency, delete
business/history rows, prune Docker, or retire current/rollback images.

### Literal conditional cleanup manifest

These five files are proposed for explicit review; none has been deleted. Each
requires fresh literal path/type/size/SHA verification. No directory is removed.

| File | SHA-256 | Required condition before retiring this file |
|---|---|---|
| `/opt/costflow/backups/daily/costflow-20260927.dump` | `a1270f48b946d45ffd5a0030fe7c9d0b513f3a512466865c53356c65f59b8c10` | Original point remains in verified existing OneDrive and the restored local evidence; a fresh compressed daily recovery point must be verified first. |
| `/home/ubuntu/backups/costflow-20260927-030001.sql.gz` | `1fbce95bb55d2f5f8812f3513d13ff5d41747f32fe80dd80fe2c66ac5b2ff27f` | Preserve the exact same decoded SQL in a verified `.sql.zst`, with the decoded SHA above. |
| `/home/ubuntu/costflow-233-95d623fb-20260909/candidate-image.tar` | `18ef74baa93590342f8caf45a59397821d426f9f5f552e9d0b1e0f4ba91d04b4` | Only obsolete transport archive; retain the directory, Compose files and all current/rollback images. |
| `/home/ubuntu/costflow-233-4368969c-20260909/candidate-image.tar` | `9c155e1c6f9dc701d45db7611f0949eb9d71e099920fcb089337ef99f29aa83e` | Same restriction; neither a live image nor current/rollback archive. |
| `/home/ubuntu/costflow-232-7bd2a483-20260908/candidate-image.tar` | `edb054f69c1550e4b05998670cc3dad7952fc48b616e1431f3cf89ba263021f8` | Same restriction; neither a live image nor current/rollback archive. |

Existing hourly archives retain their ordinary schedule/expiry; do not delete
unverified hourly recovery points early. Consequently rotation may need to
complete before the forecast becomes true. The daily transition adds a fresh,
accurately timestamped point; it does not relabel today's new content as the old
midnight backup. The old midnight point remains independently recoverable.

At the 13010575360-byte available-space snapshot, three compressed primary
archives, the losslessly converted cluster archive and the three retired transport
archives project about 18.11 GiB available. Reserve 6 GiB for the live 4.19 GB
source database clone, candidate loaded image plus transport archive, migration
and WAL growth, backup overlap and operating growth. This projects about
12.11 GiB remaining, above the retained 12 GiB floor but with little forecast
margin. This is NOT a passing gate: require a fresh live readback after the
transition, use actual file/image/database sizes and abort deployment if the
forecast or any other readiness check fails. No numerical threshold is lowered.

The frozen prebuilt image additionally connected to the isolated migrated data
using actual synchronous and asynchronous psycopg, read 34411 source rows and 440
project-master rows, and ran the real Uvicorn process with production repository
configuration. Its IdP remains intentionally unconfigured; this is not auth,
real signed GUI update, or complete production readiness. An earlier probe
incorrectly equated `/health.configured` with DB readiness; its failed assertion
is retained. That field denotes IdP configuration, and the corrected report
explicitly records `real_idp_qualified=false`.

An attempted full SQL-compression download hit its ten-minute transfer bound;
the partial file remains unqualified. The subsequent hash-only server-side pass
avoided bulk transport and passed. Two initial hash-only commands failed before
execution because Windows text-mode stdin introduced CRLF; the LF byte-mode pass
is the successful evidence. These failures are retained, not overwritten.

Evidence/scripts and the machine-readable five-file manifest are under the
existing release root's `rehearsal/` and `storage-policy/`. Product sources and
signed assets remain unchanged; no generated product documentation update is
needed for these operational-tool changes. Production deployment, formal auth,
signed update/canary, feed/floor/main/tag/release readback remain pending.

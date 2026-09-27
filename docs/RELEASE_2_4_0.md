# CostFlow 2.4.0 release status

Updated 2026-09-27 19:36 UTC. **The approved 2.4.0 release is complete;
the final terminal receipt is ready/passed.** The frozen
2.4.0 image is running, migrations 061–086 are verified,
and the complete rollback database/configuration remain retained. Formal smoke
has 32 passing checks and no skip/failure. The initial 401 was confirmed as a
smoke-harness omission: the shipping client's Admin session registration and
actor-session header were missing. Production RED/GREEN/ended-session rejection
proof passed with unchanged product authentication; 21 focused tooling tests and
Ruff pass. All prior failed evidence remains unchanged.

All five COS payloads passed complete public download/hash readback; feed was
published last. The sixth genuine 2.3.4→2.4.0 login-page delta update passed at
18:55:51 UTC, including exact installed image/signature, all-package content,
self-test exit 0 and second-launch activation/exit 0. Floor promotion passed
at 18:59 UTC with fresh backup/capacity evidence and same-image restart readback.
GitHub main/tag promotion, immutable Release publication and complete independent
download/hash readback of all five assets passed. The final release-tail checks
also passed. The user approved autonomous operation and completing the release.
No expansion or new paid infrastructure is used. Exact retirement of failed
closed database OID322906 and the separately bounded floor-only capacity policy
were approved and verified; complete deployment capacity gates were not lowered.
Further P1–P5 performance research and P6 remain deferred under the agreed scope.
Earlier sections record historical failures and authorizations, not current blocks.

- Release: https://github.com/justintanghx/CostFlow/releases/tag/v2.4.0
- Full installer: https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/CostFlow-Full-Setup-2.4.0.exe
- Final evidence: `promotion/terminal.json` under the release root below;
  SHA-256 `e0aaf5841dbc500fb24188f556f330916aeaac015ec0e7ea2b63507fb127b15e`.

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
manifest-list ID. The archive was subsequently loaded and its config ID verified
on production; no production build was performed.

## Initial production blockers (historical capture; current transition below)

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
replacing the desktop or server image is insufficient. At that initial capture,
application images, backups, configuration, database and user files were unchanged.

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

## Concrete zero-fee storage transition (approved and applied, 2026-09-27)

The user forbids expansion or increased fees and approved this literal transition.
Both backup scripts are installed with exact original rollback copies; the five
files below were retired only after their identity/recovery checks passed. No
purchase, business-data change or service deployment occurred. The existing
40 GiB instance, backup schedules and numerical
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

These five files were explicitly approved and retired at 2026-09-27 13:21 UTC.
Every literal path/type/size/SHA was freshly verified before deletion. The
retirement recovered 3797924775 bytes; no directory or loaded image was removed.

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

### Additional installed-image preflight (review required)

The fresh Docker inventory also contains four historical images outside the
current/one-rollback sets. They were NOT in the approved five-file manifest and
remain installed. All running and stopped containers were checked; none references
these four IDs. The retained deployment gate requires an exact installed-image
inventory, so these cannot be omitted from evidence or relabeled as current.

| Proposed image retirement | Exact image ID |
|---|---|
| `costflow-business-api:perf-4368969c-20260909` | `sha256:6a62b3259d8e638da642e1da48a1a45a413fb97266a08c90f6be7bd8d6b82adf` |
| `costflow-business-api:perf-95d623fb-20260909` | `sha256:723005c4c2cf527bb79c4bad5c960ac2107206b73979b334d70c6a33b69176d0` |
| `costflow-admin-api:224-final-52787d37` | `sha256:4cc3fb204163194b9c8466bc458b44b2e35f91d996fa02ffacebb3be55c3e0f1` |
| `costflow-admin-api:224-final-9c638341` | `sha256:9dccc0f3774f2559a36b0a4d9627e19e60cb12fc3ef77b8f9a313bffce3ce85b` |

If approved, recheck exact IDs/tags and all container references, then use
individual non-force `docker image rm` operations. No prune, filesystem deletion,
container/volume removal or current/rollback image removal is proposed. Preserve
business current `7f16ee611f8c`, rollback `8d2fce079486`; Admin current `86a477d88771`,
rollback `1da76e255496`; AI current `bd30c9a1f7e0`, rollback `ff1fa8fe191d`; and all
five infrastructure images. Shared layers mean the displayed virtual image sizes
are not a promise of reclaimed disk space. This proposal introduces no fees.

### Applied transition readback

Both approved script hashes above are installed. Exact original files remain at
`/opt/costflow/backup.sh.pre-240-20260927` and
`/home/ubuntu/cf-backup.sh.pre-240-20260927`, with original ownership/modes retained.
The native 21:00 hourly run produced a complete 200896855-byte `.dump.zst`.
Hourly cron, daily 03:00 cluster export and 01:30 OneDrive copy remain unchanged;
the existing offsite script copies instead of synchronizing deletions, retaining
hourly points for 30 days and daily points for 180 days.

Two transition artifacts passed server checksum/decode checks and complete
OneDrive download plus SHA-256 readback:

| Existing offsite daily destination filename | Bytes | SHA-256 |
|---|---:|---|
| `costflow-20260927-release240-205200.dump.zst` | 200896853 | `f53880eb8102f7cde2744e77bde43e81e37841743236f0df5941ea9777f6a82d` |
| `costflow-20260927-030001.sql.zst` | 199700065 | `641349ec49dce42496a38f364deb75a48cef25ffcad69f1845830fccdc2a287f` |

The original midnight recovery point remains in OneDrive with the same object
identity/hash metadata; its full retained local archive was freshly rehashed to
`a1270f48b946d45ffd5a0030fe7c9d0b513f3a512466865c53356c65f59b8c10`.
The cluster conversion retains the original SQL content and original file age.
Slow server readback streams were stopped by exact task process identity; their
timeout/partial-hash receipts remain FAILED. Existing bounded range-download
verification completed both full files; interrupted transfer ranges and first
failure records remain available. A partial hash is never accepted as readback.

Immediately after cleanup, root available space was 17898065920 bytes (16.669 GiB)
and `/opt/costflow/backups` used 2167922199 bytes. The 6 GiB deployment reserve would
leave only 10.669 GiB, so that observation does NOT pass the 12 GiB projected floor.
The uncompressed 20:00 hourly archive remains until normal rotation; no early
hourly deletion, lowered reserve or capacity exception is authorized.

At 14:13:55 UTC, after the normal 22:00 local hourly rotation, available space was
19405422592 bytes (18.073 GiB), projected after the unchanged 6 GiB reserve
12962971648 bytes (12.073 GiB), backup directory 642226051 bytes (0.598 GiB),
and the retained gate's calculated usage 54%. Both remaining hourly `.dump.zst`
files passed complete compression checksum verification. These capacity fields
pass, with only about 75 MiB above the projected floor; they must be captured
again immediately before deployment. This is not a complete deploy-gate pass:
the four extra installed images still await the separately requested retirement
approval, and other fresh preflight components remain mandatory.
Evidence: external `storage-policy/post-2200-rotation-readback.json`. Its command
parser correctly recognizes `rclone --config ... copy`; the earlier
`unchanged-offsite-schedule.json` parser incorrectly reported `uses_copy:false`
because it expected `copy` immediately after `rclone`. The script itself was
unchanged, and its SHA remains `3af85ba4f7821de4967ffb20970d1338c33491fe7ac5c0019165bf40935aac75`.

### Shipping installation input diagnosis

The canary version named 2.3.4 while its Setup/Full constants still bound 2.3.3.
Operational tooling now binds actual published 2.3.4 bytes: Setup 187505296 bytes,
SHA `b888249d776b3d12276f47b5a465043377d918380c5f3832cec222b923ea750e`, and Full
183035399 bytes, SHA `227e0f40bb3cf07b73b8926f4f9fdefd1d9114c95923fb042ff0e6a274fbe97c`.
Actual Setup download, Authenticode and metadata were checked, not only mocked tests.

The default public CA file has root thumbprint `39FF2D05329E5FDAD1FBA342AE75715DE63B4058`;
the published Setup/application signer instead chains to the retained public root
`87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4`. Both prior failed isolated runs remain.
A network-enabled control did not resolve the wrong trust input; that exploratory
network option was removed, retaining the original offline baseline rehearsal.

Two genuine Setup installations independently produced updater SHA
`df8295eebecffb908fa867740473e9d23de8d3c3975b00111fd1e0c94c63c9be`
(3874440 bytes, Authenticode Valid, signer `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`).
The user's existing updater is a different signed binary, SHA `c4e5ad038e362adc9fb1550bca06165581e9037d473862e6f4e8ee9a382a2c6c`.
It was read/copied only, never changed. The genuine installer output is retained
as a hash-bound witness for the independent clean baseline verification. The
installer still creates its own updater; no binary/package is copied into an
installation, and updater hash/signature/version assertions remain mandatory.
These are release-harness inputs and diagnostics, not rebuilt product assets.

At 13:46:21 UTC a new, independent offline Windows Sandbox installation passed
the unchanged baseline terminal using the genuine updater reference and matching
public CA. Setup exited 0; installed version is 2.3.4; seeded package, application,
native updater, source-after hashes and signatures all match. The application
SHA is `c1af54d77f7a696e5c5bce64be6436a3f1cb52c9730ff67847cec223b0950844`.
The sandbox processes terminated and the user's installation was untouched.
This proves the real baseline installation, not 2.4.0 GUI/login/update acceptance.
Retained canary focused checks: 56 passed; Ruff passed. The original full product
Gate remains bound to the frozen product, and is not claimed to cover these later
operational-tool changes. No product/generated-symbol documentation change is needed.

### Existing Compose chain and real background completion

The current three managed services share 17 ordered Compose files. The final
2.3.4 override is JSON, and six historical paths require privileged reads. The
deployment tool now accepts the genuine JSON format and uses non-interactive
privileged reads when necessary, keeping the regular-file, non-symlink, size,
hash and complete-chain checks. Backup destinations retain the operator shell's
private creation mode; generated configuration rollback uses elevated writes
with mandatory before/after hashes. No old configuration ownership or mode was
changed. The live full-chain hashes and native Docker Compose parsing passed
read-only (`storage-policy/deploy-configuration-readonly-plan.json`).

A local Linux fixture exercised actual permission denial, protected source
read/copy, the generated restore command, rejection of a tampered backup, and
rejection of missing files/symlinks. Initial operations ran as `nobody` and the
privileged branch under the existing WSL root; this does not claim a local sudo
policy identical to production. Production's existing `sudo -n` read path was
verified separately. Focused deployment checks: 61 passed, 156 deselected; Ruff
passed. Evidence: `rehearsal/protected-config-permission-result.json`.

The frozen prebuilt image also completed the natural bootstrap chain against
the isolated restored 34411-source-row database: fingerprinting, split rebuild,
vendor resolution, supplier rollups and project rollups all reached persisted
`succeeded` status. The final bounded observation took 516 seconds for the
remaining work; it is not the total bootstrap duration, because earlier probes
had completed fingerprinting and split rebuilding. The earlier short probes
remain failed/incomplete records. The native executor exited 0 and the owned
database container was stopped. No manual queue/version advance was used.
Retention's real apply loop had independently completed a zero-deletion cycle.
Evidence: `rehearsal/prebuilt-bootstrap-completion-result.json` and the earlier
queue/process receipts. These prove nonproduction process/background execution,
not production performance, IdP, GUI or update-canary acceptance.


### 14:48 UTC continuation: approved images and first apply refusal

The user explicitly directed continuation after the four-image approval hold.
All four previously listed IDs/tags and every running/stopped container reference
were rechecked, then removed individually without force. Every other installed
image, container, volume and directory was preserved; actual freed space was
77398016 bytes. The frozen image was streamed directly into Docker without
retaining another server archive; loaded tag and source labels were verified.

The complete pre-load capacity/backup/image gate passed. The fixed total 6 GiB
budget includes image preparation: 245182464 bytes had already been consumed
when the remaining deployment reserve was calculated as 6197268480 bytes.
This accounts for completed work once; it does not reduce the total budget.
Seven prewrite backup components and the actual provider firewall API readback
passed; the formal current COS feed and its complete baseline package were read.

The first apply stopped before configuration writes, service maintenance or
migration because the existing rollback parent is root-owned 0755. The tool now
creates only a missing run-specific child using existing sudo authority, mode
0700 and the SSH operator's UID/GID; it does not change the existing parent.
A real Linux rehearsal also exposed the old shell AND-list allowing an early
absence-check failure to continue. Every protected-file test is now a separate
fail-fast command. The generated command's replay is rejected and the existing
archive remains byte-identical; an enduring real-shell regression covers it.
The failed attempt and local rehearsal remain under the external deployment and
rehearsal evidence directories. No product assets were rebuilt or re-signed.


The second apply preserved all configuration backups but stopped at the first
container identity guard, before the actual stop command. The unprivileged
Docker inspect emitted a blank stdout line on permission denial; the sudo
fallback appended the correct identity, making the exact shell comparison fail.
All nine current container IDs, names, images and running states were independently
read back unchanged. No database clone or migration started. The automated
recovery also encountered the same guard and remains recorded as incomplete;
the 19 original configuration files were then explicitly restored using the
generated hash-checked restore command and independently rehashed (15:07 UTC).

The client stop/start guard now discards only completely empty output lines,
retaining exact nonempty identities and state checks. Real-shell regression
covers both the permission-fallback blank line and rejection of identity drift.
The affected deployment/recovery selection passed 43 checks; the earlier WSL
CRLF/diagnostic encoding failures are retained as test-harness failures, corrected
without changing product or identity assertions.


The third attempt entered controlled maintenance and verified a complete
pre-upgrade database clone. Windows then refused to create the SSH process for
the 109854-character migration command (WinError 206); migration SQL was never
sent. The rehearsed automatic cutback completed successfully, restored the
previous release and reopened public entry at approximately 15:12 UTC. The old
source OID 262624 is now the closed failed database; live `postgres` uses verified
clone OID 322906. All ten services are running again. This is a failed deploy with
a verified recovery, not release acceptance.

Long SSH commands now travel as exact UTF-8 bytes on stdin to remote `bash -s`,
avoiding both the Windows argument limit and CRLF rewriting. The complete
109854-character generated migration command was executed against the owned
isolated PostgreSQL container through the same Windows/binary-stdin/Linux-shell
boundary. Its existing 086 ledger remained identical; exit 0, 10.651 seconds.
The earlier complete 060-to-086 schema migration rehearsal remains the migration
behavior evidence. The owned container was stopped. Focused checks: 44 passed;
Ruff passed. No product source or signed assets changed.

A complete custom-format export of the closed failed database has been created:
`/opt/costflow/backups/daily/costflow-20260927-pre240-1511.dump.zst`, 200898221 bytes,
SHA-256 `218a9d9ce758b3584956c3b24c3fc9242b85df26dacdf9a5c47edd596806406f`.
Compression checksum and decoded archive catalog passed; export connection access
was closed again. Copy to the existing OneDrive daily destination completed at
15:28:50 UTC. Independent full download then verified all 200898221 bytes and
the exact SHA-256 above (311 seconds); receipt is
`rehearsal/pre240-failed-offsite-readback/result.json` in the external release
evidence directory. This satisfies the proposed retirement's offsite backup
precondition, but does not authorize the database deletion.

### Concrete recovery-space retirement proposal

Only after that exact archive has passed independent OneDrive download/hash
verification, the next approved cleanup would drop this closed database:
`costflow_230_failed_70c31c6823d5f245e290`, OID **262624**, observed size
**4193678127 bytes**. It is the former source preserved by attempt-03 cutback;
no migration or post-reopen user writes reached it. Recheck exact name/OID,
closed connections, zero sessions, unchanged live `postgres` OID 322906, and the
backup hash immediately before a non-FORCE DROP. Never target `postgres`, roles,
volumes, another database or the original offsite backups. This proposal is
pending explicit approval; no database has been dropped.

After a successful 2.4.0 deployment and canary, the then-extra business rollback
image `sha256:8d2fce079486a02dd7409d34a6ab11149bf8640d91a84d93d038870199c10c00`
would also need separate retirement approval to meet the current-plus-one-rollback
inventory. Keep candidate `9abff2effd64` and previous current `7f16ee611f8c`;
recheck all running/stopped container references before non-force image removal.
No other image or filesystem deletion is proposed.

Both exact objects and conditions were presented together for user approval.
While that approval is pending, fresh read-only checks found 34411 source rows,
migration 060, zero active compute jobs, all services running, 12 installed
images and 14762209280 bytes free. The 23:00 local hourly export completed at
15:01:23 UTC and passed its checksum. Capacity remains below the unchanged
15 GiB pre-deployment threshold. Attempt-04 preparation code is saved but has
not been run; it refreshes backup and firewall evidence before any deployment.

The complete deployment-tool module subsequently passed **221 tests** on the
final transport/permission corrections. This is operational-tool qualification,
not a replacement or repeat of the frozen full product Gate.


Recovery readback found one additional smoke-input mismatch: the existing
Supabase Auth gateway requires the application's public anon API key for its
health route. Without it the gateway correctly returns 401; with the existing
configured anon key the actual route returned 200. The smoke tool now supplies
that key only to the Auth health request and never records it in receipts.
It still requires 200 and changes no production gateway/authentication policy.
All 15 smoke-tool tests and Ruff passed, including key scoping and non-disclosure.

The four restored public entry health checks passed. The first additional
credentialed recovery probe ran its synthetic lockout check but its temporary
wrapper failed to serialize the dataclass result; that missing report is not a
pass. The next captured probe retained the resulting 429 failures and skipped
credentialed paths as FAILED. Read-only server state confirmed the expected
username/IP lock expires at 15:36:38 UTC. No lock rows were cleared, expiry moved,
credentialed assertion skipped for acceptance, or security rule relaxed.


### Attempt-04: strict Compose mode readback caught a release wiring defect

The user approved the previous two-object retirement proposal on September 28
local time. Exact database OID 262624 was closed, had zero sessions and retained
both local and fully verified OneDrive exports. Non-FORCE DROP reclaimed
4193824768 bytes; all other database identities were unchanged. Old image
`8d2fce079486` remains, pending the already-approved successful-deploy/canary
condition. No broad prune, volume or directory removal occurred.

Fresh hourly backup, provider firewall, exact images and unchanged capacity gates
passed. Attempt-04 used the fixed six-GiB total deployment budget, including
726298624 bytes already consumed since its immutable preparation baseline. The
projected remaining free space was 13037346816 bytes. A new FILE_COPY recovery
clone passed identity/metadata verification. The candidate reached container
readback, where `business_api scalar edit mode environment readback is not exact`
correctly failed release qualification. Automatic cutback restored the verified
clone as live postgres OID 322933 and reopened the public entry. Attempt-04 is
FAILED, not a partial release success.

A read-only reproduction using the actual 17-file Compose chain showed that the
candidate override carried source identity but omitted both selected mode fields.
The old base-file patch path adds the scalar variable, but successor deployment
intentionally preserves that base and appends an override. Consequently the
container had no scalar environment key although exact readback required even
an explicitly empty value. The repair forwards the validated publication and
scalar modes in the final override for both API and executor; it does not relax
readback or activate a new experimental mode. The same real Compose merge changed
from RED to GREEN for requested eager/empty. Six real network-disabled container
checks also passed across eager/empty, deferred/empty and deferred/atomic modes.
The full deployment-tool module passed 224 tests. Product source, signed assets
and the frozen product Gate were not changed or rerun.

New closed failure database `costflow_230_failed_6c80c47c65e3e79fb192`, OID 322906,
is 4159329071 bytes and had zero sessions in recovery readback. This is a distinct
object from the already-deleted approved database. It remains preserved; its
full export/offsite backup is in progress. No subsequent deployment has started.
Evidence: external release directory `deployment/attempt-04/`,
`deployment/approved-failed-database-retirement.json`,
`rehearsal/scalar-compose-red.json`, `rehearsal/scalar-compose-green.json`, and
`rehearsal/scalar-runtime/result.json`.


### Remaining whole-release capacity decision (not implemented)

A read-only check of the retained version-floor entry found that it reuses the
full deployment gate: 15 GiB available and at most 65% root usage. This applies
again after the deployment has retained its complete database recovery clone.
At 16:26:32 UTC the server had 14383484928 bytes available. Removing only the new
failed database would yield approximately 18542813999 bytes; reserving another
current-size recovery clone yields a conservative 14349135872 bytes (13.36 GiB),
1756991488 bytes below the later 15 GiB gate. Thus deleting the failed database
alone does not establish a complete release path. No further deployment should
be started on that assumption.

Read-only Docker inventory found only about 9.5 MB build cache; the existing
conditionally approved old business image has about 11 MB unique content. Neither
covers this gap. The active database, verified recovery clone, current and one
rollback images, existing backup retention and filesystem reserve must not be
silently sacrificed to meet a number. No filesystem reserve has been changed.

Concrete policy proposal, requiring explicit user approval before implementation:
keep full deployments at the existing 15 GiB/65% initial capacity gate and the
fixed six-GiB release budget. Only the later minimum-client-version operation,
which edits the existing configuration and recreates the same verified API image
with --no-build --pull never (no migration, clone, or image acquisition), would
use a separate operation selector in the same gate implementation: at least
13 GiB available before the operation, at least 1 GiB reserved for it, at least
12 GiB projected afterward, and at most 67% root usage. This is a numerical
policy revision, not an existing pass or an automatically authorized exception.
All freshness, backup, exact image inventories, signed canary, TLS, rollback and
runtime readback assertions stay required. A payload must not be able to select
this smaller operation budget for a full deployment. The database recovery clone
remains intact. Negative phase/capacity tests and a local same-image restart/
rollback rehearsal must pass before this path can be used.

The new failed-database cleanup proposal is separately bound to name
`costflow_230_failed_6c80c47c65e3e79fb192`, OID 322906, zero sessions/closed state,
and protected live postgres OID 322933. Its 201676955-byte custom export has
SHA-256 `fe3e357bff51eadd0a187dc51016f6762f12df8dded0939725f30ea9d4cb09b6`;
copy to the existing OneDrive daily destination completed at 16:25:07 UTC.
Independent full download/hash verification subsequently completed in 211 seconds:
all 201676955 bytes and the exact SHA-256 above passed. Receipt:
`rehearsal/pre240-attempt04-offsite-readback/result.json`. The two exact decisions
were presented together to the user at 16:29 UTC. No cleanup of this new object
or floor-gate policy change has been authorized or executed.
Evidence: `deployment/recovery-retirement-attempt04-manifest.json`,
`deployment/floor-capacity-readonly-proposal.json`, and
`deployment/attempt-04/failed-database-export.json` in the external release root.


### Approved bounded floor policy and recovery cleanup executed

The user explicitly approved both remaining decisions and unattended login using
existing test credentials. The new closed failure database OID 322906 was
rechecked against its exact name, closed/zero-session state and complete local/
OneDrive hash-bound export, then dropped without FORCE. It reclaimed
4152864768 bytes; live postgres OID 322933 and all other database identities were
unchanged. All backup copies remain. Receipt:
`deployment/approved-attempt04-database-retirement.json`.

The shared capacity validator now binds the operation to its caller. Only the
2.4.0 version-floor entry selects `version_floor`, requiring explicit matching
evidence, 13 GiB initially, at least 1 GiB reserved, 12 GiB projected afterward,
and at most 67% usage. It rejects candidate images. Full deployment continues
to select `deployment` by default and rejects floor evidence, including attempts
to relabel insufficient capacity. Backup, freshness, identity and rollback
checks remain unchanged. Gate/deploy focused checks: 250 passed; Ruff passed.

A real frozen-image API process with the previously restored, network-isolated
PostgreSQL verified three separate same-image containers: before 2.3.4, promoted
2.4.0, then restored 2.3.4 after a deliberately rejected readback. Each actual
`/meta/version` response matched; largest observed writable layer was 4096 bytes.
The one-GiB operation reserve remains mandatory, not replaced by this observation.
This does not claim IdP or production canary qualification. The initial isolated
harness lacked the required DB configuration and a second harness checked the
nominal Docker network mode instead of its disconnected network membership;
those failed harnesses were retained and corrected before the passing real-PG
run. The task API container was removed after exact identity checks, and the
existing isolated restore database container was stopped. Evidence:
`rehearsal/floor-restart-postgres-02/result.json`.

## Release-smoke session integration qualification (2026-09-27)

The production run in `deployment/attempt-05/smoke.json` remains failed and
unchanged. The focused regression demonstrates the missing registration/header
before the repair. All 21 maintained smoke checks and Ruff pass after the tooling
repair. An extra explicit run of the tail tests plus the retired 2.2.2 contract
module returned 147 passed and one stale lane-expression assertion in
`test_release_222_contract.py`; that file has been in the retained historical
`collect_ignore` set since 2.2.3. It was not newly excluded or edited. This extra
run is not described as all-green and does not replace the frozen product Gate.

Read-only production confirmation after attempt-05: migration086, 34411 source
rows, no active compute jobs, live postgres OID322933. Retained closed rollback
is `costflow_230_rollback_144745af577445542a0e` OID328403. The 18-file Compose
chain resolves the requested future 2.4.0 floor with the unchanged 9abff2 image;
this is configuration preflight, not a floor promotion receipt.

Live session boundary proof at 17:28:04 UTC passed on the unchanged deployed
product: valid token without actor session returns 401 `actor_session_id_required`,
registration through the real Admin heartbeat changes the same request to 200,
and ending that test-owned session returns 401 `session_unknown`. Tokens and
credentials are absent from the proof receipt. The first diagnostic probe used
the wrong error-envelope level; it was corrected to read the actual `error.code`,
without changing responses or authority. Formal full smoke is run separately.

## Public feed and desktop transport qualification (2026-09-27)

At 17:35:16 UTC, all five signed payloads completed public full-download SHA-256
readback; the feed was published last with no-cache/no-store and its expected
`e8c5c753...` hash. The owned publication lock was released by the retained tool.
The exact prepared/feed receipts remain under the release root's `promotion/`.

The first two full Sandbox runs passed genuine 2.3.4 install/signature/byte checks
but failed the test harness's initial `Invoke-WebRequest` feed precheck, before
login or update. The second captured `ConnectFailure`/`ConnectionRefused`.
Three bounded isolated network probes included the same request, launcher and
baseline-install path; they observed ProxyEnable=0, no loopback proxy, and
successful public GETs. Those probes did not capture the failing sandbox's
proxy state, so they could not exclude a per-session proxy difference.

The harness feed precheck now uses one native HttpWebRequest GET with system
TLS/proxy policy, no redirects or retry, unchanged 60-second limits, exclusive
output creation and the same full hash/size checks. The shipping client still
must perform its own actual update. Real HTTP protocol checks prove one request
per scenario and rejection of redirects, 401 and changed content. All 60 retained
canary-tool checks and Ruff pass. The first host protocol-test run exposed a
PowerShell 5 module-autoload difference; it now explicitly imports its built-in
Utility module and verifies the specific failure reason, not merely nonzero exit.
The third complete Sandbox run also failed with ConnectFailure/ConnectionRefused;
the failure was therefore not IWR-specific. A single-first-request diagnostic
using the retained runner and complete Sandbox configuration then reproduced it
and captured the actual failed request's proxy: 127.0.0.1:7890, ProxyEnable=1.
Successful probes had ProxyEnable=0. This establishes a guest-local inaccessible
proxy as the connection-refusal cause in that reproduction.

The harness now disables only an enabled simple loopback proxy inside the
disposable WDAGUtilityAccount guest, verifies the registry readback, and refreshes
that PowerShell process's proxy. Host settings and remote proxies are preserved;
TLS, timeout, download hashes and the shipping GUI update assertions are unchanged.
All 65 canary-tool checks pass, including guest identity and remote-proxy guards.
The fourth complete run is in progress. No successful update or floor promotion
is claimed yet. The first five new fixture cases hit host PowerShell script-file
execution policy; the fixture now uses the existing command-mode test approach
without changing execution policy or touching real registry settings.

The fourth run passed the public feed precheck and the real 2.3.4 GUI downloaded,
applied and auto-restarted the candidate. It failed at reconstructed-package
readback: the harness incorrectly required recompressed ZIP bytes to equal the
published full ZIP. Its proxy observation was already disabled, so that run alone
does not demonstrate that the new proxy mutation branch executed.

An independent reconstruction with the same immutable baseline, delta and genuine
Update.exe reproduced the exact failed Sandbox hash `6c3a6f9e...`. All 2,610 file
names, lengths and contents (409,757,411 bytes) equal the signed full package;
both content digests are `fa85339d482c8645ebaff19aa214bab9ec7b7338636572bf23c16443ddfaf40e`.
Evidence: `promotion/reconstruction-diagnostic-01/result.json` under the release
root. This is diagnostic evidence, not a replacement shipping canary.

The harness retains the actual reconstructed archive in fresh Sandbox evidence
and reuses the already-gated product package-content verifier against the
immutable full package. Downloaded delta/full assets still require exact byte
hashes; installed EXE bytes, Authenticode, process lineage and GUI terminals remain
mandatory. Downstream floor/finalization revalidate the retained archive. Added
tests reject changed, additional and missing content; all 79 canary/content checks
and Ruff pass. The fifth complete GUI update run is pending; no floor promotion.

The fifth run exercised `guest_loopback_proxy_disabled=true`, then completed the
real login-panel delta update, auto-restart, installed version, exact EXE bytes
and Authenticode checks. It failed the harness self-test exit-code check although
the actual receipt contains SELFTEST_OK. An independent same-signed-binary PS5
reproduction (`promotion/self-exit-diagnostic-01/result.json`) returned null without
holding Process.Handle and zero with the handle held; both processes truly exited
and wrote SELFTEST_OK. Self-test and second-launch now hold their process handles
and explicitly reject missing/nonzero exit codes, recording both exit codes.

The retained real client log also established that v2.3.4's login update panel
uses `verified delta→full` and directly spawns apply; it does not emit the main
window's on_finished callbacks. The published c2f889cb source confirms this path.
The harness accepts that exact entry only with ordered PID-bound native package
completion, VELOPACK_RESTART and application relaunch evidence, in addition to
the observed baseline-GUI → updater → candidate process chain. Main-window
callback assertions remain for their own route. Wrong PID, absent completion and
hook-only launch are rejected. All 148 canary/tail checks and Ruff pass; sixth
complete update run is pending. No product or signed artifact changed.

## Real update and floor terminal (2026-09-27 18:59 UTC)

`promotion/canary.json` is ready/passed, bound to `windows-canary-06`. The real
signed login-page entry downloaded the exact delta, reconstructed and applied
the package, and automatically restarted 2.4.0 through the observed updater PID.
All content, installed image/signature, SELFTEST_OK with exit 0, and second-launch
foreground/exit 0 checks passed. Guest loopback proxy remediation was exercised.
No login credentials were needed: the shipped login page exposes the update
entry before authentication. Test windows were closed and unused private login
inputs cleared. The previous five failed runs remain failed and retained.

Only the previously approved unreferenced image `8d2fce079486...` was retired
after this successful canary; other image identities were unchanged. The first
helper invocation correctly rejected the operational checkout's different HEAD
before any remote action. Running against the verified frozen build Git metadata
then passed; the primary checkout was neither switched nor reset.

The fresh floor gate observed 14,061,047,808 bytes free and 12,987,305,984 projected
after its 1 GiB reserve. `promotion/floor.json` is ready/passed; the minimum version
is 2.4.0, with same-image service restart and public readback. The original env
backup and complete database rollback remain protected.

GitHub preflight initially failed because the WindowsApps Python launcher could
not see the existing GitHub CLI roaming configuration. Direct native Python
3.14 with UTF-8 could read that same configuration and authenticate successfully;
no credentials/configuration were copied or changed. The first two finalizers
failed before remote mutation. `github-finalization-03` is performing the normal
immutable publication and full download readback. GitHub transfer is slow but
progressing; this is not yet a completed final release receipt.

## Final delivery (2026-09-27 19:36 UTC / 2026-09-28 03:36 Beijing)

The GitHub Release is published, non-draft and immutable with all five exact
signed assets. Each asset was independently downloaded in full and matched the
signed manifest's bytes and SHA-256. `promotion/github-finalization-03/` contains
the three main/tag/GitHub readbacks plus those downloaded files. Finalization
exited zero. `promotion/finalized.json` is ready/validated and the subsequent
`promotion/terminal.json` is ready/passed, with no substituted stage evidence.

Fresh remote readback confirms main and the annotated v2.4.0 tag target are
`69f8f8849f0583e74b34e57601b86b024e11ec6c`, tree
`0d560d6870ed575225b729095fd5ed3ffadc568a`; the tag object is
`90a71a2c144e22c06656220457d1e3550e9bc940`. Later fixes are release tooling,
tests and operating records on `codex/costflow-data-path-repair-v2`, separately
verified and pushed; they did not rebuild, re-sign or relabel the frozen product.
No additional product Gate or generated product-document run was needed for
these tooling/documentation-only changes. The retained product Gate remains
8,344 passed, 35 additional subtests and one existing manual opt-in skip, with
658 real PostgreSQL tests passing without skips; production smoke is 32/32.

All task Sandbox sessions/windows and temporary test-login inputs are closed or
cleared. Failed and successful raw evidence, signed build inputs, original user
files, `.codex/` and `.costflow-release/` remain retained. No broad cleanup,
worktree creation, primary checkout switch, infrastructure expansion or new paid
service occurred. Current plus verified rollback server resources are retained;
only the explicitly approved failed database and obsolete image were retired.
This release turn ran approximately 2h38m including installation and network waits.

This completes the authorized packaging/release task. It does not convert the
original reference-environment performance targets into a pass: additional
P1–P5 performance research and P6 remain deferred. Existing real long-lived IdP
refresh/sleep/third-party environment gaps and historical source conflicts remain
recorded, without automatic follow-up implementation or cleanup authorization.

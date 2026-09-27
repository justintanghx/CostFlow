# CostFlow 2.4.0 release status

Updated 2026-09-27 05:44 UTC. **Signed local assets are ready; production release
is blocked by capacity preflight.** No 2.4.0 production migration, deployment,
asset upload, feed promotion, version-floor change, main update or tag/release
creation has occurred. The user authorized packaging and release, then requested
that remaining V2 work be completed before publication. Further P1–P5 performance
research and P6 remain deferred under the previously agreed scope.

## Frozen candidate and verification

- Product candidate: `69f8f8849f0583e74b34e57601b86b024e11ec6c`.
- Tree: `0d560d6870ed575225b729095fd5ed3ffadc568a`.
- Retained full Gate: 8344 passed, zero failures/errors, 35 additional subtests,
  one existing manual opt-in skip; real PostgreSQL lane 658 passed with zero skip.
- Later task-branch changes are status documentation only. Build inputs are the
  exact passed archive, verified byte-for-byte across 1474 files (1515 ZIP entries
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
record are retained, explicitly unqualified. No full restore or production-data
upgrade/recovery pass is claimed. This does not invalidate the completed synthetic
060-to-086 rehearsal and retained PostgreSQL Gate, whose environment limits remain.

## Remaining delivery work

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

### Approved planning direction and pending provider quote, 2026-09-27 07:15 UTC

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

# Image-only release controller

The production `scripts/image_only_controller.py --apply` entry requires exact
independently reviewed plan, source-module and evidence bindings before it can
construct the adapter or acquire the existing lock. Without `--apply`, it checks
inputs only. These scripts are operational tooling, not permission
to operate a target. The release coordinator must review the final operational
commit, exact artifacts, real rehearsal, complete roles and fresh target evidence
before operating the production path. Missing or inconsistent evidence refuses.

## Fixed source correspondence

The 2.4.26 application artifacts remain bound to application commit
`5f0faa4db928ef81e2c94ce57e791ef8f196de02`. The compatible bridge remains bound to
`c0fdf09500e5f3901141df434a5ab18b2ccd85f5`. Their archive, source and config/OCI
identities are checked explicitly; existing images are never relabeled.

This integration adds release operations and focused tests. It does not change
application/UI code, Dockerfile or PyInstaller inputs, and does not rebuild or
relabel the signed desktop package or images. The existing production capacity
validator logic from operational commit `d1442d54cbe7d0b0ded0e8389e9e28df2014f76a`
is unchanged; its UTC import now uses the equivalent Python 3.10-compatible
`timezone.utc` alias. All eight operational modules passed real Python 3.10.12
in-memory compile/import checks, including UTC identity and normalized `Z`/offset
deadlines, without invoking services. Those exact bytes and affected checks, plus
the immutable application/full-Gate/A-B proofs, remain
separate from the future operational controller commit and its affected checks.

## One owner and fresh evidence

`single_lock_release.locked_release` owns the existing production write-lock
inode once, using nonblocking flock with readonly/no-follow/close-on-exec open.
It neither creates/replaces that inode nor accepts an outer nested lock. The
owner remains held through fresh checks, staging, serial recovery/candidate
loads, switch, bounded recovery and final readback.

The target-local adapter in `release_io.py` reads the complete installed image
and running-container inventories, real configuration, database identity,
selected backup content and current disk data. It computes referenced hashes
from those actual observations. Arbitrary supplied hash syntax is not evidence.
Plan/review hashes still require independent approval outside the controller.
The entry binds all eight operational modules, inventory/role/rollback sources,
every input document and the three read-only probe files. It accepts no cached
gate file in place of the same owner's fresh observations.

Docker may return mount arrays in different orders. The target reader requires
unique destinations and the exact complete source/destination/read-write mapping,
then encodes actual mounts in the already approved order. Missing, extra, duplicate
or changed mounts still refuse; ordering alone does not change the target identity.

Production staging receives the two exact archives directly from one bounded
input pipe, recovery first and candidate second. There is no free second source
copy on the target. The fixed byte boundaries, EOF, SHA-256 and complete archive
descriptor are checked. Missing/extra bytes or drift leave partial files and
refuse. Every OCI blob, index/platform/config link and uncompressed diffID is
verified. Docker Desktop OCI IDs are not substituted for classic config IDs.

Fresh same-filesystem production samples must cover root, Docker, staging
parent, import temporary and backup locations in the actual daemon namespace.
Current available bytes minus the remaining phase peak must retain 12 GiB.
Existing archives/layers are not charged twice. Growth/recovery allowances and
observed consumption remain explicit. Percent utilization is a warning, not a
replacement operation or a paid-expansion prerequisite. Administrator-dependent
reads fail closed if unavailable; access is not assumed or expanded.

The selected completed backup is freshly hash/integrity/projection checked
against one read-only repeatable-read database snapshot and the actual target.
Only the independently reviewed bounded recovery scope is claimed. A separate
secondary backup record retains its own target/completion/readback/age checks.
The unflocked daily backup also requires a fresh process/schedule check and a
transaction deadline before its next run; the primary backup lock alone is not
sufficient. No backup service, schedule, retention or whole-database freeze is
introduced.

After the existing drain boundary, the selected required state, target, disk
reserve and backup window are checked again before first replacement. Later
writes are not silently treated as covered by an earlier dump. Resolved base
Compose, generated overrides and only explicitly authorized dependency hashes
are checked before each up. No new credential-file reads are discovered.

## Failure handling

A known failure before the first actual replacement restarts unchanged original
containers. A determinate post-switch verification failure makes one bounded
recovery to the fixed compatible bridge. A timeout, interruption or ambiguous
mutation result is different: terminate/reap the client process group, retain
the owner during bounded readonly observations, record manual-readback state,
and issue no automatic retry or opposite mutation. Client termination does not
prove the daemon cancelled its request. An operator must reconcile uncertain
daemon state before a new attempt, including after owner process death.

## Isolated mechanisms fixture

After separate resource coordination, the stdlib Linux mechanics harness is:

```sh
python3 -B tests/release_controller_fixture/linux_harness.py
```

It checks real flock contention/release, bounded pipe/EOF, timeout classification
and nested process-group termination. It does not run Docker or prove a service
switch. Run only the affected case when reusing unchanged prior evidence.

`tests/release_controller_fixture/prepare_local_fixture.py --help` describes the
explicit isolated fixture inputs: a new workspace, existing exact current and
PostgreSQL image IDs, the fixed two archive paths, and a coordinated loopback
port. `--start-local-fixture` is required. It creates limited-memory synthetic
process roles in the fixed app images plus a tiny isolated PostgreSQL, verifies
a real local dump and generates a local-only plan. It prints the matching
`scripts/rehearsal_entry.py --execute-isolated-rehearsal` command. There is no
pull, build, cleanup or production target. Use a separate workspace and
`--fail-candidate` to exercise a determinate switch-failure/bridge-recovery case;
that run must return nonzero with an independently read `rolled_back` state.
If the desktop address pools are exhausted, `--existing-fixture-network` may
reference an explicitly named empty bridge owned by this fixture family; it never
deletes networks or changes daemon address pools. PostgreSQL readiness uses TCP,
so the image's temporary initialization socket is not mistaken for its final server.

Only the synthetic fixture's internal/external readiness probes wait up to 30
seconds for HTTP 200, with each request limited to 3 seconds. Late HTTP 200 and
permanent failures still refuse; the internal exec wrapper is bounded at 35
seconds. This does not change production assertions or the fixture drain check.
Regenerate and bind the fixture probe hashes for each reviewed attempt.

The Desktop lane really loads the existing fixed TARs idempotently after checking
that their tags cannot retarget another image. It preserves the full installed
set, verifies all layer identities, and samples actual Docker backing storage
plus the physical host-volume cap. Fixed read-only shell/PowerShell scripts cross
the WSL/Windows boundary via stdin, avoiding multi-layer command-line quoting.
Ubuntu root space is never presented as Docker backing space. This does not
measure the production first-import peak or change production presence rules.

The HTTP/process service is synthetic, not the actual CostFlow API/worker or
genuine authentication. It proves only real Docker/Compose/control mechanics,
configuration/identity preservation and recovery/readback. Actual application,
PostgreSQL business and unaffected authentication proofs remain the separately
identified fixed-image A/B and full-Gate evidence. Do not automatically combine
them into a production-equivalent acceptance or deploy-ready receipt.

The real `8ececc2f` fixture attempt reached staging/load/drain and replacement,
then recovered to the fixed bridge with HTTP 200 after its single-attempt candidate
probe failed. Its unchanged switch/recovery mechanics remain separate evidence.
The bounded-readiness revision subsequently completed the coordinated real Compose
success run on 2026-11-10, with exit zero, independent fixed-candidate source/HTTP
readback, and graceful stop of the four owned fixture containers. This remains
mechanism evidence rather than a production deployment or authenticated business
receipt. The target-mount ordering correction has separate focused checks and real
read-only Python 3.10 target-function verification; it does not alter mutation or
recovery methods. Independent review must bind the precise composed evidence.

Keep private target/configuration/backup/role reports, actual container IDs,
generated fixture instances and execution receipts outside Git. Store the final
operational source/artifact mapping with controlled release evidence. Application
documentation generation and unrelated full-Gate/A-B reruns are unnecessary for
this tooling-only integration; changed operational layers still require their
own review and affected verification.

## SFH backend candidate 31ce52ca

The migration-free SFH operation binds the reviewed application archive
separately from the operational commit. Each managed role uses its own current
image as its recovery target. The controller verifies the full installed
inventory, both archive descriptors and the retained base and patch digests.
Only the candidate is staged and loaded. Both resident origins stay protected
through final readback.

The SFH admission accepts a separate reviewed receipt covering real isolated
API and executor switches, both mixed-version combinations, the original pair,
and recovery after a determinate failure. The review binds the operational
commit, module bytes, archive identities, role-specific candidate runtime
fingerprints and the fresh backup and capacity inputs. The existing production
lock and the 12 GiB reserve also apply to this operation.

### Bounded selected-state replay

The SFH collector sends the same COPY text through the same row
normalization. It sorts batches of 65,536 binary SHA-256 values and merges
the anonymous runs in global byte order. Every occurrence contributes to the
same digest. Each COPY section releases its runs after calculation. The
capacity review binds an independent /dev/shm mount and explicit spill and
memory reserves. The collector refuses a changed mount, exhausted scratch,
or a read that exceeds its deadline.

The live comparison uses one read-only REPEATABLE READ transaction. ACCESS
SHARE locks precede snapshot acquisition for the entire approved table
set. On PostgreSQL 14 or later, non-inherited heap tables are read in
disjoint physical page ranges with the unchanged 90-second statement
limit. A missing table, unsupported layout, or truncated stream fails
closed. The controller validates freshness from the start of that snapshot.
Only a reviewed completion for the latest finished hourly archive can enter
the locked release.

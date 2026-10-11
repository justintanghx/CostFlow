# Isolated Linux test runtime

Current task startup uses the [cloud handoff](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009),
with stable 95fda bootstrap and a separately frozen work source. This runtime
recipe and its dated failures do not configure or publish that environment.
The coordinating task's 2026-10-09 readout records PG9 in runtime3301, 41 ABI and
21 incremental checks, and the combined 109 passing on `55abd62e85d675549648f01aad04a0bc2ac9d93f`
/ tree `084ac7ee8ef8eddd4e558c0fbfa6454fe8507334` in 6.43 s. This docs-only task
does not rerun those checks or independently read their original JUnit.
Earlier failed attempts below retain their original checkpoint status; the later
scoped result does not qualify automatic Install/Start, Windows, full CI or
production recovery. Those items remain unverified in the current handoff.

This preparation recipe lives on `prep/cloud-test-runtime-20261008`, based on
`96496fa5304f0b1f13c51e24d7580eb8d176d478`. It prepares ordinary-user software
outside the checkout. It does not replace the published Recovery checkout,
interpreter, virtualenv, bootstrap helper, CI paths, product or production data.
It never runs Actions, sudo, root, privileged containers or host-network containers.

`requirements/cloud-test-runtime.json` pins linux/amd64 Docker Official Images
for Python 3.13.7 and PostgreSQL 16.15, the existing Supabase ABI image digest,
and Microsoft's PowerShell 7.4.13 archive with its published size and SHA-256.
The Python.org and PostgreSQL FTP source downloads returned 403 in this task;
those operations stopped. The independently authorized Docker image route was
available. No mirror, proxy, permission or credential was changed.

## Preparation

Run with the already verified Python 3.13.7 and an independent fresh directory
named `CostFlow-cloud-runtime-*`. Review workspace and Docker daemon storage
headroom first: workspace free space does **not** establish daemon free space.
The three images total 1,220,142,844 compressed bytes; the PowerShell archive is
72,482,320 bytes. Expanded layers and locked dependencies need additional space.
The recipe requires 12 GiB workspace headroom and caps these public artifacts at
2 GiB compressed. Pull/download/setup/smoke bounds are 360/180/600/60 seconds.

```bash
python -I -B scripts/cloud_dev.py prepare-test-runtime --runtime /workspace/CostFlow-cloud-runtime-example --component python
python -I -B scripts/cloud_dev.py prepare-test-runtime --runtime /workspace/CostFlow-cloud-runtime-example --component postgres
python -I -B scripts/cloud_dev.py prepare-test-runtime --runtime /workspace/CostFlow-cloud-runtime-example --component pwsh
python -I -B scripts/cloud_dev.py prepare-test-runtime --runtime /workspace/CostFlow-cloud-runtime-example --component abi
python -I -B scripts/cloud_dev.py prepare-test-runtime --runtime /workspace/CostFlow-cloud-runtime-example --component dependencies
```

Each component writes its first attempt before performing work. An existing
attempt is refused, including a failure. Preserve partial files and original
logs; do not reset or retry a refused official source. Installations use only the
normal local Docker socket and an empty task-local Docker configuration.
Public Python files are copied from a stopped, ordinary-UID container. Created
containers have no network, no host mounts, no capabilities, no new privileges,
2 CPUs, 512 MiB memory and 64 PIDs. Cleanup checks exact ID, image, name, user and
nonce label before removing only that container, then verifies absence.

`dependencies` reuses `cloud_dev.py setup` and the unchanged hash-locked build
and development inputs. It preserves existing transport proxy variables verbatim
and discards inherited Python, package-index, Docker and credential settings.
The new `setup --symlinks` option uses standard Linux venv links so relocated
Python loads its own shared library. Default setup behavior is unchanged.
The active runtime is `<runtime>/venv-linked/bin/python`; doctor requires all
113 active locked requirements, pip consistency and optional Tencent SDK absence.
PowerShell receives only task-local XDG cache/config/data locations. HOME is not
redefined. Only the archive's non-executable `pwsh` file receives owner execution.

## Functional checks and fixture boundary

```bash
python -I -B scripts/cloud_dev.py test-runtime-smoke --runtime /workspace/CostFlow-cloud-runtime-example --component python
python -I -B scripts/cloud_dev.py test-runtime-smoke --runtime /workspace/CostFlow-cloud-runtime-example --component pwsh
python -I -B scripts/cloud_dev.py test-runtime-smoke --runtime /workspace/CostFlow-cloud-runtime-example --component postgres
python -I -B scripts/cloud_dev.py test-runtime-smoke --runtime /workspace/CostFlow-cloud-runtime-example --component abi
```

Python checks normal memfd sealing/readback, pidfd open/signal 0, affinity and
descriptor closure. No ctypes, syscall fallback, os monkeypatch or site override
qualifies these checks. PowerShell compiles a GCC shim and executes actual
`Add-Type` / `DllImport`, requiring return 1. PostgreSQL runs as the image's
non-root `postgres` user with a private tmpfs and no network: all nine tools,
share files and hstore library, a Unix-socket-only cluster, synthetic hstore/table,
custom dump/archive listing, globals dump, shutdown and no-response proof.
There is no LD_LIBRARY_PATH override. Container deletion removes its tmpfs data.

PG is currently a **container runtime**. Its `/usr/lib/postgresql/16/bin` and
`/usr/share/postgresql/16` paths exist inside that container. Copied host tools
failed because the host lacks ICU 72; the failed extraction is retained.
Do not set host `COSTFLOW_TEST_PG_BIN` / `COSTFLOW_TEST_PG_SHARE` to those container
paths. The retained PG9 fixture still needs a compatible host installation or an
explicit later centralized container fixture route. `COSTFLOW_TEST_PWSH` can point
to `<runtime>/pwsh/pwsh`; existing public-root fixtures already isolate XDG paths.
Original `ci_native_prerequisites.py host_checks/prepare`, its fixed host paths,
71-node manifest and root11 contracts remain unchanged and unqualified here.

## Cloud task and hosted CI responsibilities

Canonical startup and exact local source/lock identity still apply to cloud tasks.
The GitHub identity required by `ci_native_prerequisites.py source/prepared` and
its fixed host PATH/PG locations belong to formal hosted CI accounting; they are
not prerequisites for the independent `prepare-test-runtime`,
`test-runtime-smoke` or cached `pg9-container` routes. Use existing verified
components through those entries without synthesizing a GitHub run identity.
Retain root11's real privilege contract separately; component success does not
qualify root11, the complete 71-node host preparation or full CI.

In the 2026-10-11 task inventory, the accessible runtime contains only verified
PowerShell 7.4.13. The pinned official CPython 3.13.7 component is absent, so its
real memfd/pidfd smoke waits for that dependency; another interpreter version
does not satisfy the component pin. No tests are rerun to recreate prior proof.
Daemon-capacity access was denied: do not use alternative probes to bypass that
boundary, infer daemon capacity from workspace space, download images or request
security expansion in this task. Preserve prior evidence and continue independent
cloud work that has its own verified components and applicable authority.

## Observed task result, 2026-10-08

- The fixed Recovery Python build has `HAVE_MEMFD_CREATE=0`; isolated `-I` and
  `-I -S` inspection both lack memfd/pidfd/seal/signal exports. Official same-version
  Python has those exports and normal functional calls passed on this kernel.
- Python image digest, architecture, interpreter version and owned-container
  absence passed. A copied venv loaded host libpython 3.13.5 and was rejected;
  its directory and first failure remain. A separate linked venv passed doctor.
- PowerShell archive SHA matched; missing executable bit and read-only default
  cache caused separate saved failures. Owner execution and task-local XDG paths
  allowed actual 7.4.13 startup and GCC/Add-Type/DllImport return 1.
- PostgreSQL 16.15's isolated socket/hstore/dump/list/stop check passed and its
  container was verified absent. The host ICU failure remains a separate failure.
- The Supabase ABI image pull failed with daemon `no space left on device`.
  No retry or prune was performed; no ABI container was created or qualified.

Failed `venv`, `venv-network-preserved`, PG extraction, failed reports and daemon
partial cache are preserved. Successful software/images are task caches, not
backups; ordinary outputs follow the seven-day repository retention policy.
This task does not publish a reusable environment or qualify Windows, root11,
signing, restore, staging, production or the complete original native chain.

## Retained PG9 in cached compatible userspace

`cloud_dev.py pg9-container --legacy-exec --runtime <runtime> --output <runtime>/evidence/<new-stage>`
uses only the already cached PG16.15 image ID and digest, with `--pull=never`.
The explicit `pg9_container.source_files` list is copied byte-for-byte into a
task directory; that directory, a synthetic UID1000 passwd file and the existing
Python/venv-linked prefixes are mounted read-only. No whole workspace, Git,
credential directory, host library, root filesystem or Docker socket is mounted.
The venv's original symlink target stays at its exact container-visible path.

Before any tests, the execution side checks every staged source hash and nonce,
UID/GID1000, Python3.13.7, all113 locked requirements and pip consistency. This
also proves actual daemon bind visibility, rather than assuming matching hostnames.
The container has network none, a read-only root, no capabilities/new privileges,
2 CPUs, 2 GiB memory and 128 PIDs. The unchanged 1 GiB temporary budget is split
into896 MiB `/tmp` with `noexec` and128 MiB dedicated
`/tmp/costflow-pg9-legacy` with `exec`, mode0700 and UID/GID1000. Both retain
`nosuid,nodev`; only legacy1 uses the dedicated pytest temporary directory.
`--legacy-exec` requires explicit task authority; without it the driver refuses
before any Docker command. The image's unused data
volume is overridden by a separate 1 MiB tmpfs, so no anonymous volume is created.

The driver first imports QtCore/QtGui/QtWidgets (30 seconds), then runs the original real-psql fixture node (60 seconds), then the
exact nine manifest nodes once (180 seconds), only if that node passes. Identity
has30 seconds and the whole container intrinsically expires at270 seconds.
The original tests, conftest, clean child environment, socket-only cluster,
share/hstore, assertions and skips are preserved. No Qt fixture/plugin or loader
dependency is masked; a missing system library is a blocking result, not permission
to add a host library or change RPATH. Source/output cannot overwrite an earlier
stage. First failure logs and any partial result remain available.

JUnit, SQL fixture lifecycle and process/socket readback are collected from the
exact container. Cleanup verifies ID/image/name/user/nonce, removes only that
container and its private tmpfs, and verifies container absence. Successful PG9
in this userspace would qualify those nine retained contracts only; original
host paths/host_checks, root11, full71 and production remain separate.

The first cached-userspace attempt passed execution-side UID1000, exact bind
content and113-lock/Python3.13.7 identity checks. Its one-node attempt exited3
during pytest-qt configuration: `libglib-2.0.so.0` was missing. No PG test
assertion or nine-node attempt ran. That original error is retained; no plugin,
fixture, host library or RPATH was changed, and the exact container was removed.
The daemon archive API could not retrieve the private tmpfs report directories;
its two failures are retained. Identity stdout and the original pytest traceback
remain intact, while the uncollected tmpfs JSON files are unavailable and must
not be reconstructed as original evidence. That checkpoint added a four-file
`docker exec cat` collection repair with an offline test, without a real retry
in that phase. The next bounded output repair below replaces that collection path.

## Qt dependency and exit-time output repair — 2026-10-08

One scan of all three installed PyQt6 extension modules and their bundled Qt
libraries in the pinned PG16.15 userspace found nine missing SONAMEs:
`libglib-2.0.so.0`, `libgthread-2.0.so.0`, `libGL.so.1`, `libEGL.so.1`,
`libfontconfig.so.1`, `libX11.so.6`, `libxkbcommon.so.0`, `libfreetype.so.6`,
and `libdbus-1.so.3`. The exact package mapping and preparation limits are in
`requirements/cloud-test-runtime.json`. The earlier mistyped PyQt5 probe and
its cleanup evidence remain failures, separate from the complete PyQt6 scan.

The one official-source package preparation attempt used the existing image's
signed repositories, an ordinary temporary image filesystem, bridge networking,
2 CPUs, 512 MiB memory, 64 PIDs and a 300-second expiry. No host mounts or host
packages were involved. Capacity was checked before creation. Index and archive
tmpfs were each capped at64 MiB; total download/storage allowance was128 MiB.
`Acquire::Retries=0` and `APT::Update::Error-Mode=any` reject stale/missing indexes.
The signed-index step exited100: `Temporary failure resolving 'deb.debian.org'`
and the image's existing PG repository hostname. No package installation or
derived image was produced. Original errors and exact-container absence are
preserved. No DNS/proxy/source replacement, host-network workaround or retry was
performed. Exact package versions and SHA256 remain unavailable, not invented.
Before a future installation, the authenticated resolver must enumerate all
resolved versions, package SHA256 and total bytes, enforce the definition's
bound, download those exact packages, verify them and install only those bytes
in that isolated image. This definition alone does not prove a usable Qt layer.

The test entry now runs identity, real Qt imports, the original one node and the
original nine nodes in order, stopping at the first failure. The270-second
container cap remains; the additional Qt phase consumes the same total budget.
Fixtures, plugins,113 locks, node manifest and all SQL assertions are unchanged.
The outer attached process captures combined stdout/stderr from startup with a
4 MiB live limit and a deadline, instead of waiting for an unbounded log to finish.

Before each phase process exits, including a nonzero pytest result, it exports
only `identity.json`, `qt.json`, `junit.xml`, `sql.json`, `process-cleanup.json`
and `phase.json`. Each frame binds run nonce, original source hashes, selected
nodes, exit code, file lengths and SHA256; missing files are explicitly missing.
All report bytes per phase are bounded at1 MiB. The host validates, fsyncs and
reads back the captured report files and complete receipt before exact-container
cleanup. It never expects stopped-container tmpfs to remain readable. A hard
kill or truncated frame preserves earlier bytes and complete earlier frames,
records incomplete export and cannot pass. A failed phase with a complete export
still has `passed=false`; output completeness is separate from execution success.

Focused offline verification covers pytest exit3 with missing JUnit, real child
nonzero exit and SIGKILL, bounded stdout/stderr and deadline, export identity/hash
tampering, and receipt/report readback before cleanup. It qualifies these output
boundaries only. The blocked Qt layer does not qualify PG9, original host prepare,
full71, root11, Windows, production or reusable environment publication.

## Private signed Debian Qt closure — 2026-10-08

The later host-route preparation keeps the earlier DNS failure intact. It uses
the host's existing TLS/proxy transport only for official `deb.debian.org`
metadata and package bytes, without copying proxy credentials into containers.
`sqv --keyring /usr/share/keyrings/debian-archive-keyring.gpg --cleartext`
verified all three InRelease signatures under its normal policy. The public
signers are Debian's bookworm automatic/stable and trixie automatic archive keys.
The authenticated Release SHA256 is
`c8394efad1f4e1a7440d044a3598dee3266171d189990fb7b8a2331f346a3801`.
Its date is 2026-07-11; it contains no Valid-Until header. Date and validity
checks remain enabled. The signed SHA256 and sizes authenticate Packages.xz
and its decompressed index before any package hash is accepted.

`requirements/cloud-qt-dependencies.json` freezes the actual PG image's dpkg
status hash, exact 51-package strong dependency closure, versions, official
source URLs and SHA256. A fully private initial `APT_CONFIG`, lists, cache,
sources and status resolved zero upgrades/removals and omitted recommendations.
GL/EGL's Debian vendor dependencies require Mesa/LLVM in this closure. Total
metadata/package download is48,061,155 bytes, below128 MiB; planned unpack is
172,465,152 bytes, below256 MiB. Disk headroom must remain at least4 GiB.
This file is the frozen pre-download plan; its `actual_package_download_started`
field describes that checkpoint. Actual downloads and failures belong to the
separate preparation receipt. Historical rejected source downloads are unchanged.

For an independently verified preparation, save this exact plan as
`<runtime>/qt-dependencies-<stage>/dependency-plan.json` and each authenticated
package under `cache/archives/<official-basename>.deb`. Preserve the original
InRelease, signed Release, package index, public-signature output, actual image
status, resolver config and download receipt. Verify the trust chain and date
at acquisition time; a saved plan alone does not replace signature verification.
No host package installation is needed. Run the locked Python with `-I -B`:

```text
scripts/cloud_dev.py unpack-qt-dependencies --runtime <runtime> --qt-dependencies <runtime>/qt-dependencies-<stage>
scripts/cloud_dev.py pg9-container --legacy-exec --runtime <runtime> --qt-dependencies <runtime>/qt-dependencies-<stage> --output <runtime>/evidence/<new-stage>
```

Offline unpack has a300-second cap and verifies every original .deb before
reading its filesystem tar. It rejects traversal/special files, preserves
ordinary hardlinks, normalizes absolute package links into the private tree,
and enforces256 MiB of unique regular bytes. It never runs maintainer scripts
or edits dpkg status. Existing/failed unpack state is preserved and refused.
The observed tree has170,538,595 unique regular bytes and19 normalized links.
Before creating the test container, all tree hashes and links are checked again.
Only `extracted` is added as a read-only `/cf/qt-deps` bind. Qt's parent Python
uses the explicitly recorded private LD_LIBRARY_PATH. The actual base-image
status is checked inside the container, and all nine PG tools must work with
only PATH/LANG/LC_ALL. Original PG fixture environments remain unchanged.

The Qt phase checks ldd for the Core/Gui/Widgets extensions, their three bundled
Qt libraries and the offscreen plugin before really importing QtWidgets. It
keeps pytest-qt, conftest, all113 locks and original SQL assertions. Existing
phase/report/container limits and export-before-cleanup remain in force. A
successful retained nine-node result would cover those contracts in this
private compatible userspace only; host prepare/full71/root11, Windows,
production and reusable environment publication remain separate.

## Module output isolation and read-only diagnostics preparation — 2026-10-08

Baseline97bd49ba's single nine-node pytest invocation reused one
COSTFLOW_TEST_SQL_EVIDENCE across two module-scope real_pg fixture instances.
Their original O_EXCL/O_NOFOLLOW writes collided. It also omitted the actual
source dependency `docs/recovery_coverage_manifest.template.json`, read by
native_same_host_components_recovery.py's coverage adapter. The unchanged
template is now in the exact source list, frozen at SHA256
`b0e2cdd9a51f33904120274f2b0ba10dded1c6c7d7ea4afbda0b603004e30250`.
Missing/changed source blocks preparation. The original bytes cross the source
snapshot, SHA manifest and execution-side bind readback; no default coverage
manifest or vendor directory is generated.

The nine stage now starts component8 and then legacy1 in separate Python/pytest
processes. Each gets a fresh `nine/<group>` directory, pytest temporary directory,
original `sql.json` and JUnit. They share the existing180-second stage budget,
including finalization; the270-second container cap is unchanged. A failed group
stops further execution and preserves its original report. Both group frames
export before their processes exit, so an abrupt later exit can retain complete
earlier reports. The fixed host paths are `nine/component8/sql.json` and
`nine/legacy1/sql.json`; each bounded, fsynced export is read back before cleanup.

The parent nine/sql.json is a path/size/SHA index of both full originals, never a
dictionary merge. The original JUnits are retained alongside the aggregate.
Successful aggregation requires exactly the original nine node identities,
with no missing/extra/duplicate cases, failures, errors or skips. Host readback
also checks both original SQL hashes and both module JUnits. Source/test/plugin,
clean PG child environments, SQL assertions and exclusive fixture writes stay
unchanged. The4 MiB stream and1 MiB per-frame limits still apply.

Legacy read-only diagnostics record relevant `/proc/self/mountinfo` lines, each
date adapter's actual device/inode/mode and the shebang interpreter's identity.
Missing adapters are explicitly not_found. The diagnostic neither executes
the adapter nor changes its mode or mount. It exports only the fixed additional
legacy-diagnostics.json report, with8 adapter and64 KiB mountinfo limits.
At that preparation checkpoint `/tmp` remained explicitly noexec, with no exec
subtree enabled. Permission126 was retained as a blocking original result.

This checkpoint has only controlled offline process/flow/integrity verification.
It does not run PostgreSQL, Docker, a legacy adapter or the original native nine
nodes. The separately requested exec permission was pending at that checkpoint. No native
PG9, Windows, Actions, full71/root11, production or reusable environment
qualification follows from these offline checks.

The user subsequently approved only a dedicated legacy tmpfs execution scope.
The opt-in above now binds its exact path and128 MiB capacity into the source
manifest. Before legacy pytest starts, actual mountinfo and statvfs must prove
that this directory is a UID/GID1000 mode0700 tmpfs with `nosuid,nodev` and
without `noexec`, while root/source stay read-only and `/tmp` and the unused
data tmpfs stay `noexec`. Component8 keeps its original noexec temporary
directory. SQL/JUnit remain in distinct original output directories; both
processes still share180 seconds. Diagnostics retain actual mount lines and
date device/inode/mode/shebang target identities before container cleanup.
The approved change does not alter host mounts, permissions or credentials.

## Source closure and private-path preflight — 2026-10-09

The following31-file account records the earlier pre-service-integration
checkpoint. It is retained as historical evidence; the current32-file update
is described separately below.

The retained failed attempt reached four real SQL contracts but another four
stopped at a delayed import of `scripts.server_rebuild_reference.py`. That
unchanged54723-byte helper is now the31st explicit source file. Review of all
phase9 function-local imports, the nine tests, their fixture/helper imports and
repository-relative reads found no other reachable missing source/resource.
The helper imports only the standard library; importing it does not load any
production definition/vendor file. Those inactive CLI resources are not copied.
No package directory, workspace file, credential, .env or dump is added.

**Integration source-closure update — 2026-10-09:** the reviewed service change
adds an eager `scripts/service_build_inputs.py` import to
`server_rebuild_reference.py`. The explicit Git-bound PG9 source package now
includes that helper as its32nd file. Its imports are standard-library only, so
no further repository source or service manifest/config resource is needed to
import the PG9 modules and delayed symbols. Existing per-file Git blob, SHA256,
frozen-resource and readback rules apply unchanged. The no-database preflight
loads `cloud_dev.py` from the isolated copied package, resolves the actual helper
from that package and still collects exactly the original nine nodes without
running fixtures. Removing the helper is an additional refusing negative case.
This repairs package closure; it does not report another native PG9 run.

Each staged file must match its blob in the fixed source commit, in addition to
SHA256 and frozen-resource checks. The source manifest records every Git blob,
commit and tree; execution rechecks both hashes from the actual read-only bind.
The production recovery manifests and private-path validators stay unchanged.

Identity now resolves every repository-local import and symbol in the restore
module, including function-local imports, exercises the original _component_read
and _component_record predicates with an owned0600 marker, reads the two explicit
repository resources, and collects exactly all nine original nodes with fixture
execution prohibited. Its bounded source-preflight.json is exported on success
or failure with actual ancestor device/inode/mode/UID/GID observations. Missing
modules, symbols, resources or Git blob drift block before database fixtures.

`pg9-container --source-preflight-only --legacy-exec` uses the same cached image,
source/runtime/Qt read-only binds and isolation settings, then stops after this
identity preflight. It never qualifies native nodes. The full chain repeats the
preflight before its original Qt/one/nine phases; all phase/container caps remain.

The disposable container's ordinary /tmp tmpfs is owned by namespace UID/GID0
with1777 sticky mode, nosuid/nodev/noexec. This matches the unchanged private-path
validator's root-owner contract. All executing processes remain UID/GID1000;
the dedicated legacy exec tmpfs remains UID/GID1000 and0700. This is only private
test-container directory metadata; host mounts, users, privileges and production
paths are unchanged.

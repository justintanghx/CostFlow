# Isolated Linux test runtime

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

`cloud_dev.py pg9-container --runtime <runtime> --output <runtime>/evidence/<new-stage>`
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
2 CPUs, 2 GiB memory, 128 PIDs and a private 1 GiB `/tmp`; temporary executable
backup adapters require that tmpfs to permit execution. The image's unused data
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
scripts/cloud_dev.py pg9-container --runtime <runtime> --qt-dependencies <runtime>/qt-dependencies-<stage> --output <runtime>/evidence/<new-stage>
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

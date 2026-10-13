# Linux preflight environment

This definition prepares a database-free Linux environment for source, dependency,
pure-domain and packaging prerequisite checks. It keeps the official CI entry,
its GitHub run identity checks and every PostgreSQL assertion unchanged.

The tested source is `e8ad8649c41a47f47b301b1bd46c908801459541`, tree
`ff13eaf8de7622a423242152f72e8a4d8a4a2972`. Its `costflow/`, `business_api/`,
launcher, PyInstaller spec, dependency inputs/locks, CI workflow and the seven
listed domain test modules exactly match product baseline
`e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d`, tree
`8ecb5d37db7643e8ae795536a4a84cde1944d805`. Other preparation scripts and
documents have changed; results are bound to the tested source.

## Preparation and replay

First execute the complete SHA-verified canonical Start protocol required by
`AGENTS.md` and the current cloud handoff. Preserve its as-found state and failure
record. A link or this environment recipe cannot replace that startup protocol.

Use a fresh clean detached clone at the explicit source commit above. Do not
switch an existing dirty checkout, inherit a floating branch, or reuse partial
setup/output directories. With an independently verified Python 3.13.7:

```sh
python -B scripts/cloud_dev.py setup --venv /workspace/costflow-linux-new-venv
/workspace/costflow-linux-new-venv/bin/python -B scripts/cloud_dev.py doctor
/workspace/costflow-linux-new-venv/bin/python -B scripts/cloud_dev.py verify-material-bytes
/workspace/costflow-linux-new-venv/bin/python -B scripts/cloud_dev.py static
/workspace/costflow-linux-new-venv/bin/python -m ruff check tests
/workspace/costflow-linux-new-venv/bin/python -B scripts/verify_service_build_locks.py
```

`setup` installs both hash-locked dependency closures, allowing source builds
only for the retained `crcmod==1.7` dependency with the locked build backend.
Doctor verifies all 113 applicable locked requirements, pip consistency and
optional Tencent SDK separation. Do not regenerate locks during replay.

The tested pure-domain subset is listed in `environment.json`. Run it with
PostgreSQL DSNs, `PYTEST_ADDOPTS` and inherited `PYTHONPATH` absent, and new external
JUnit/temporary paths. The separate environment/build contracts use
`tests/test_service_build_locks.py` and `tests/test_cloud_dev_contract.py`, with
the actual Windows DPAPI test explicitly excluded on Linux. These are subset
checks and cannot produce a retained partition receipt.

## Ubuntu recipe

`Dockerfile` pins the Ubuntu 24.04 and official Python 3.13.7 image digests.
The official interpreter provides memfd/pidfd exports missing from the existing
standalone 3.13.7 runtime. It copies `/usr/local` into Ubuntu, installs required
system libraries and uses the unchanged application locks. Its build context
must contain `source/` as a clean detached clone, including `.git` and only
versioned source, the Dockerfile, and `wheelhouse/`. Keep credentials, private config, caches,
real data and untracked task files outside the context.

Download the original locked distributions on the host using the already
verified application venv and its existing trusted HTTPS route. The sole source
artifact is `crcmod==1.7`; its metadata/build uses the installed locked backend.
Every downloaded artifact must match a hash in the original two locks:

```sh
/workspace/costflow-linux-new-venv/bin/python -m pip download \
  --require-hashes --no-deps --no-build-isolation \
  --only-binary=:all: --no-binary=crcmod \
  -r requirements/cloud-build.lock -r requirements/cloud-dev.lock \
  --dest /workspace/costflow-linux-new-context/wheelhouse
```

The intermediate wheels stage assigns only these public distribution files to
UID/GID 1000. Installation runs as the same owner as the source checkout, with
`RUN --network=none`, a read-only wheelhouse mount, `PIP_NO_INDEX=1` and the
unchanged `setup` hash checks. Wheels are not copied into the final image.
This avoids introducing container CA exceptions or changing package endpoints.

Use the ordinary local Docker socket. Preserve the existing Docker client
configuration, including its platform-provided proxy settings. Set only
`BUILDX_CONFIG` to a task-owned writable state directory; replacing the entire
Docker config with an empty directory loses those existing settings. This
separation follows [Docker's Buildx variables](https://docs.docker.com/build/building/variables/)
and [client proxy configuration](https://docs.docker.com/engine/cli/proxy/).
Never redefine `HOME`, mount the Docker socket into a
test container, use host networking, add privileges, or change network settings
after a failed fetch. Build on an authorized machine with working access to the
image's existing signed Ubuntu repositories:

```sh
BUILDX_CONFIG=/workspace/costflow-linux-new-buildx-cache \
  docker --host unix:///var/run/docker.sock build --platform linux/amd64 \
  --iidfile /workspace/costflow-linux-new-image.id /workspace/costflow-linux-new-context
```

Record the resulting exact image ID and OS package inventory. For runtime checks,
use UID/GID 1000, `--network none`, dropped capabilities, no new privileges,
explicit CPU/memory/PID limits, a new temporary output location, and exact owned
container cleanup/absence readback. This image contains no PostgreSQL service,
production configuration, optional operational SDK, or Windows qualification.
The base images are pinned, but apt repository contents and hosted-runner kernels
are not snapshots; this is not bit-for-bit reproduction of a GitHub runner.

## Verified result and blockers — 2026-10-13

- Fixed canonical Start initialized once and verified the clean detached
  `95fda64d` bootstrap. Task-local preparation does not prove platform automatic
  Install/Start injection or saved-environment publication.
- A fresh Debian-host task venv passed Python 3.13.7, all 113 locks, pip check,
  compile, maintained tool Ruff, all test-file Ruff, generated-doc consistency,
  protected material bytes, service lock checks and packaging/Qt SDK imports.
- Pure-domain tests: **92 passed**. Environment/build contracts: **39 passed,
  1 Windows DPAPI test deselected**. JUnit records zero errors/failures/skips.
- A separate pinned official Python container, ordinary UID 1000, read-only,
  no network/capabilities/host mounts, passed real memfd sealing/readback,
  pidfd self-signal-zero and affinity. Its exact container absence was read back.
- Initial Docker build did not start because the default client cache was
  read-only. Redirecting the entire client config to an empty task directory
  omitted existing platform proxy settings and produced apt DNS failures.
  Host/container/build probes identified this: direct DNS failed, while the
  existing normal proxy route returned official InRelease HTTP 200. Preserving
  the original Docker config and redirecting only Buildx state allowed signed
  apt indices and system packages to install. No DNS, proxy value, repository,
  credential or network permission changed.
- Online container pip then correctly rejected the untrusted platform proxy
  certificate. A host HTTPS download produced 110 original distributions,
  408,370,073 bytes, all matching the existing locks. The container installation
  uses them offline. Ownership failures were preserved and repaired by running
  installation as the source owner and assigning the intermediate public wheel
  files to that owner; Git and dependency assertions were not weakened.
- The final image built successfully as
  `sha256:226edfc666a0119cdeddebe960ab09dd5a64e039b4a8e6f51362dbe2bdc72aef`.
  Ubuntu 24.04, Python 3.13.7, UID 1000, all 113 applicable locked requirements,
  pip consistency and packaging/Qt/SDK imports passed. Under network=none,
  read-only filesystem, dropped capabilities, no new privileges or host mounts,
  the same **92 domain + 39 environment/build tests passed**, zero errors,
  failures or skips, with one Windows DPAPI test explicitly deselected. The
  memfd/pidfd/affinity probe passed in this combined Ubuntu/application image.
  Exact source stayed clean; the owned container was removed and absence read
  back. Image ID, Dockerfile hash, OS package inventory, JUnit and commands are
  retained in the evidence archive.
- Local host lacks `pwsh`, `sudo` and fixed PostgreSQL 16 host paths. Native
  `--host/--prepare` requires authentic GitHub Actions repository/run/attempt
  identity. No identity variables were fabricated and those entries were not run.
- Both retained Linux C partitions require a clean source, unchanged app locks,
  loopback `costflow_shadow` least-privilege role and exact PostgreSQL 15.8.
  They are **blocked** by the current database safety scope. No server632,
  prefix192 or equivalent reproduction was attempted. A/B/C and coverage remain
  unqualified; the original commands are preserved in the external evidence map.
- GitHub read-only CI file bytes/blob matched the frozen local source. Empty
  combined-status and PR-only workflow-run wrapper results establish no green
  CI evidence; the latter does not list all trigger types. Historical diagnostic
  package retention is not the required six-job product gate.

The original 131 tests ran on `e8ad8649`/`ff13eaf8` before environment commit
`dac79383`/`1a7a313c`, rather than on a silently substituted baseline or final
environment tree. The domain suite started at `2026-10-13T07:26:06.086390+00:00`
and took 2.137 seconds; the contract suite started at
`2026-10-13T07:26:06.067558+00:00` and took 0.611 seconds. The executed modules,
`tests/conftest.py` and `pyproject.toml` exactly match the product baseline and
environment tree. External evidence includes full node lists, per-case JUnit
times, source trees, original two-lock digests and test-file byte comparisons.
The Ubuntu rerun used that same clean `e8ad8649`/`ff13eaf8` source and the same
131 node identities: domain timestamp `2026-10-13T07:50:32.780617+00:00`,
3.483 seconds; contract timestamp `2026-10-13T07:50:37.739877+00:00`,
1.057 seconds. Both test bindings record the two original lock digests. These
results qualify the Linux preflight subset and this image, not the full CI.

Only this new directory is added. Product, tests, locks, main and workflows are
unchanged. No Actions, paid resource, budget, credential, production connection,
push, PR or deployment was created. Generated operating docs remain unchanged
because application code did not change.

The coordinating task receives the local commit, patch, JUnit, exact command map
and failure records in a compact evidence archive. Ordinary outputs expire
after seven days; preserve failures until that archival boundary. Retire the task
checkout within 24 hours after archival using a reviewed literal manifest. The
shared canonical bootstrap is retained as its own verified startup resource.
Do not prune other tasks, source images, or the Docker daemon globally.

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
versioned source, plus the Dockerfile. Keep credentials, private config, caches,
real data and untracked task files outside the context.

Use the ordinary local Docker socket and a task-owned writable Docker client
configuration directory. Never redefine `HOME`, mount the Docker socket into a
test container, use host networking, add privileges, or change network settings
after a failed fetch. Build on an authorized machine with working access to the
image's existing signed Ubuntu repositories and package sources:

```sh
docker --config /workspace/costflow-linux-new-docker-client \
  --host unix:///var/run/docker.sock build --platform linux/amd64 \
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
  read-only. That failure was retained; a permitted task cache was then used.
  The image build stopped at official Ubuntu apt DNS resolution failure.
  No DNS, proxy, repository, credential or permission was changed. The final
  fail-fast Dockerfile passed `docker build --check`; no image build is claimed.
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

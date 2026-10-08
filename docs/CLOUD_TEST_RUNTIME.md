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

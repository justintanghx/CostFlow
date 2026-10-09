# Service build lock candidate — 2026-10-09

This preparation starts at commit `55abd62e85d675549648f01aad04a0bc2ac9d93f`,
tree `084ac7ee8ef8eddd4e558c0fbfa6454fe8507334`, on
`prep/service-build-locks-20261009`. It locks future service builds. It does
not reproduce or inventory any current production image. No production
reference, dump, server, credentials, CI runner or desktop lock is changed.

## Candidate inputs

| Service | Preserved Python range | Official base index digest | Universal pins / active Linux pins |
| --- | --- | --- | --- |
| Business | 3.13 | `sha256:bf44cdfcb76cd3b41e879bc058fc37ec5872002ccfde7fcb765e218cde0cd79c` | 35 / 34 |
| Admin | 3.12 | `sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f` | 21 / 20 |
| AI | 3.12 | `sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f` | 26 / 24 |

The official OCI index annotations identify Python **3.13.16-slim-trixie**
and **3.12.15-slim-trixie** on amd64 and arm64. The immutable index retains
the base's architecture selection. Other architectures in that index have
not been checked for dependency wheel availability. This does not bind the
candidate to the task bootstrap's Python 3.13.7.

All three original `requirements.txt` files remain byte-for-byte unchanged.
Business and Admin preserve their exact direct versions. AI preserves its
original wildcard ranges. Its candidate `build-constraints.txt` retains the
repository's existing FastAPI **0.115.6**, Pydantic **2.10.4** and psycopg
**3.2.3** pins; the closure uses Starlette **0.41.3**. Within AI's original
ranges, uv resolves uvicorn **0.32.1**, httpx **0.27.2** and psycopg-pool
**3.2.8**. These are reviewed future selections, with no assertion about
historical production versions or behavior equivalence.

Each service has an independent complete `requirements.lock`,
`build-lock.json` and exact `base-image.manifest.json`. The manifest binds
input and lock bytes, records every PyPI artifact URL/hash, and retains
Requires-Python/Requires-Dist from hash-verified wheel METADATA. Release JSON,
PEP 691 index JSON and METADATA response SHA-256 values support source
readback. Raw responses, resolution logs and startup evidence are preserved
in the task's Library evidence archive; the verifier can consume those raw
snapshots offline. Hashes establish byte identity, not signatures, absence
of vulnerabilities or a guarantee of bit-for-bit image builds.

## Build behavior and contexts

Dockerfiles copy their declared inputs, lock and manifest into the existing
dependency layer. The first command rejects input/lock byte drift. pip then
uses `--isolated`, `--require-hashes` and `--only-binary=:all:` against
`https://pypi.org/simple`. Binary-only installation refuses a missing wheel
instead of silently introducing an unlocked source build/backend. pip itself
comes from the immutable base; no floating pip upgrade is added. Admin
retains its existing public-index build argument and default. There is no
mirror fallback, extra index or TLS bypass. Any separately approved index
must supply the same hash-bound distributions.

Use a clean, exact Git source export with no credentials or `.env` files.
Existing contexts and commands remain:

```sh
# Commands for a future separately authorized build, NOT run in this task.
docker build -f business_api/Dockerfile <repository-root-export>
docker build <repository-root-export>/admin_service
docker build <repository-root-export>/ai_gateway
```

Business's source identity ARG/ENV/LABEL wiring, all service entry commands,
ports, worker count and application sources are preserved. A future builder
must supply the real candidate source commit/tree/archive hash to Business's
existing source arguments and record the resulting image digest. Never build
on a production server.

## Offline checks and regeneration

Reuse the existing **uv 0.12.19** workflow; do not regenerate desktop113 or
claim that `cloud-dev.lock` covers Admin/AI. Each manifest and lock header
records its complete compile command. Run from repository root with a new
task-private cache and only the approved official PyPI index. Ignore uv
configuration and remove additional index/find-links environment settings
for that process. Disable Python downloads and package source builds. AI
additionally passes `-c ai_gateway/build-constraints.txt`. Input changes
require re-resolution, official metadata/hash collection and review before
updating a manifest. Merely refreshing input SHA-256 fields is insufficient.

The offline verifier uses `packaging`, already present in the existing
locked cloud development runtime:

```sh
python -I -B scripts/verify_service_build_locks.py
# Stronger readback using the Library archive's saved source responses:
python -I -B scripts/verify_service_build_locks.py --source-evidence <archive>/pypi
python -I -B -m pytest -q tests/test_service_build_locks.py
```

Verified without network during validation: exact pins/hashes, original
requirements and AI constraints, extras-aware transitive closure, artifact
and METADATA source hash readback, Requires-Python, CPython/GIL wheel tags
on **linux/amd64 and linux/arm64**, base index digest and Python annotations,
Docker COPY sources and hash-install/input guards. Wheel checks conservatively
accept manylinux baselines up to 2.28 or pure Python. They do not inspect
native shared-library loading or execute the base interpreter.

**Not executed:** Docker pull/build, fresh service dependency installation,
pip check inside an image, service startup/API/DB/AI-provider paths, native
library imports, real arm64 execution, full product gate or production
acceptance. Future qualification must build and run each candidate in an
authorized isolated environment, use synthetic configuration, capture pip
check and runtime/API evidence, and preserve rollback/image identities before
any separately authorized release. No Actions run or deployment is part of
this preparation.

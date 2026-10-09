# Service build lock candidate — 2026-10-09

This preparation starts at commit `55abd62e85d675549648f01aad04a0bc2ac9d93f`,
tree `084ac7ee8ef8eddd4e558c0fbfa6454fe8507334`, on
`prep/service-build-locks-20261009`. It locks future service builds. It does
not reproduce or inventory any current production image. Observed production
facts, dumps, servers, credentials and desktop locks remain unchanged.
The disabled source reference receives only the three changed Dockerfile SHA-256
bindings. The existing acquisition adapter receives the build-input integration
described below; no workflow or operational activation is changed.

## Candidate inputs

| Service | Preserved Python range | Official base index digest | Universal pins / active Linux pins |
| --- | --- | --- | --- |
| Business | 3.13 | `sha256:bf44cdfcb76cd3b41e879bc058fc37ec5872002ccfde7fcb765e218cde0cd79c` | 35 / 34 |
| Admin | 3.12 | `sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f` | 21 / 20 |
| AI | 3.12 | `sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f` | 26 / 24 |

The official OCI index annotations identify Python **3.13.16-slim-trixie**
and **3.12.15-slim-trixie** on amd64 and arm64. The immutable index retains
the base's architecture selection. Other architectures in that index have
not been checked for dependency wheel availability. Official small metadata also
binds the amd64 descriptor to its platform manifest and config (image ID):

| Python | amd64 platform manifest digest | config digest / image ID |
| --- | --- | --- |
| 3.13 | `sha256:8fb4cfa1a2616d7b8e0c2175cc6ad68f5729c34ea8488c0b360d2934b7be9024` | `sha256:ce3ff9524414289fc922d9d5dc1de87abc77a39ff2ff5007435839f2af1d7569` |
| 3.12 | `sha256:2b4f19dae3a777dfc3b76730bda1e82e1f66ab2a2686fa93ca78edbfb4f04ffe` | `sha256:df18428df8a0f9189c84e7424d214b4c50092af1f9dca5842a00c41c39bda316` |

Exact `base-image.amd64.manifest.json` and `base-image.amd64.config.json`
bytes are checked against the immutable index/config descriptor SHA-256 and
sizes. Config OS/architecture and declared Python version must agree. Only
these small metadata responses were downloaded; no image layers were fetched.
Registry config requests followed Docker's documented official
`production.cloudfront.docker.com` CDN redirect. The initial local URL guard
rejection remains in the evidence; it was not a registry/platform denial.
[Docker's official allowlist](https://docs.docker.com/desktop/enterprise/allow-list/)
documents that CDN. No alternative registry endpoint was used.

This does not bind the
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

Here, base/dependency provenance means the official manifest and distribution
sources above. `build-lock.json`'s `source_commit`/`source_tree` identify the
dependency-input preparation baseline **55abd62e**, not the source of every
future application image. Application image source identity uses the separate
dynamic build arguments below.

## Build behavior and contexts

Dockerfiles copy their declared inputs, lock and manifest into the existing
dependency layer. The first command rejects input/lock byte drift. pip then
uses `--isolated`, `--require-hashes` and `--only-binary=:all:` against
`https://pypi.org/simple`. Connection retries, socket timeout and pip version
checks use explicit `--retries 0 --timeout 15 --disable-pip-version-check`;
`--isolated` ignores the adapter's equivalent environment configuration
([pip's option contract](https://pip.pypa.io/en/stable/cli/pip/#cmdoption-isolated)).
Binary-only installation refuses a missing wheel
instead of silently introducing an unlocked source build/backend. pip itself
comes from the immutable base; no floating pip upgrade is added. Admin
retains its existing public-index build argument and default. There is no
mirror fallback, extra index or TLS bypass. Any separately approved index
must supply the same hash-bound distributions.

Use a clean, exact Git source export with no credentials or `.env` files.
Admin/AI now reuse Business's three `COSTFLOW_SOURCE_*` arguments, matching
`COSTFLOW_IMAGE_SOURCE_*` ENV fields and `com.costflow.source.*` labels. Defaults
remain empty; an unbound build has no source qualification. All identity
arguments stay after the dependency layer and before application COPY.

A future builder must compare the actual clean checkout's HEAD/tree against
its separately reviewed frozen commit/tree, reject any tracked/untracked
changes, and create/read back a full `git archive --format=tar HEAD` SHA-256.
Export service contexts only from that same verified commit. This reuses the
source contract in `scripts/ten_service_cloud_ci.py::verify_source` and its
`context`/`build` archive/argument vocabulary. The existing adapter's narrow
input integration was tested with external effects faked; the runner was not
operationally executed. Supply the derived values to **every** service:

```sh
# Future builder only: source_commit/source_tree/source_archive_sha256
# must come from the reviewed, clean frozen checkout and archive above.
docker build --build-arg "COSTFLOW_SOURCE_COMMIT=$source_commit" \
  --build-arg "COSTFLOW_SOURCE_TREE=$source_tree" \
  --build-arg "COSTFLOW_SOURCE_ARCHIVE_SHA256=$source_archive_sha256" \
  -f <repository-root-export>/business_api/Dockerfile <repository-root-export>
docker build --build-arg "COSTFLOW_SOURCE_COMMIT=$source_commit" \
  --build-arg "COSTFLOW_SOURCE_TREE=$source_tree" \
  --build-arg "COSTFLOW_SOURCE_ARCHIVE_SHA256=$source_archive_sha256" \
  <repository-root-export>/admin_service
docker build --build-arg "COSTFLOW_SOURCE_COMMIT=$source_commit" \
  --build-arg "COSTFLOW_SOURCE_TREE=$source_tree" \
  --build-arg "COSTFLOW_SOURCE_ARCHIVE_SHA256=$source_archive_sha256" \
  <repository-root-export>/ai_gateway
```

Business's existing source identity ARG/ENV/LABEL wiring, all service entry commands,
ports, worker count and application sources are preserved. A future builder
must read back all three source labels/ENV fields from each actual resulting
image against the approved source binding, record the image digest, and
verify application contents against the frozen archive. Filling labels alone
does not establish content trust or completed provenance. Actual build and
image readback remain unexecuted. Never build on a production server.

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

The 2026-10-09 review follow-up fixes negative-test lock rewrites to emit
explicit UTF-8 bytes, so Windows text newline translation cannot cause an
unrelated input-drift failure. New candidate files have explicit LF Git
attributes; the pre-existing Dockerfile LF rules and all other existing
material rules remain unchanged. With subsequent explicit authority, exact LF
attributes also cover the two existing Admin/AI input files, preserving their
Git blobs and versions. Native Git exports/checkouts with both `autocrlf`
values must match each manifest's input hashes. The earlier true-mode mismatch
remains in the Library evidence; current CI uses `autocrlf=false`, and no
current-CI failure is claimed. No native Windows test was executed in this task.

`scripts/ten_service_cloud_ci.py::recipe` originally refused digest FROM lines
because its header regex only accepted a tag. Its new digest path accepts only
the two reviewed official index digests in the table above. `Acquisition.build`
reads the frozen service's `build-lock.json` and exact raw index bytes before
creating a context. The header repo/tag/digest, approved base argument,
official registry URL, manifest filename, Python minor and manifest SHA-256
must agree. Unknown images, absent/drifted/forged manifests, and retargeting to
another base are refused. Historical tag recipes retain their original checks
and bytes; frontend, single-stage, ownership, source and resource controls
remain intact. The previously recorded runner refusal is preserved as evidence
of the old seam, not a current qualification result. This parser/adapter
integration is tested offline. `Acquisition.execute` now resolves the three
candidate bases before acquisition side effects, verifies the official
index → amd64 manifest → config chain using the shared stdlib-only
`scripts/service_build_inputs.py`, and supplies the derived config image ID
to the existing pull identity guard and the matching index ref to `build`.
`build` repeats the input/identity checks before context creation. Historical
floating source recipes continue using their original metadata; the retained
2026-10-05 `image-metadata.json` is untouched. New candidate digests never reuse
an old image ID. Entry tests exercise this real selection, pull guard and
build checks with Docker, resource samples and context/archive effects faked.
Wrong refs, platform bindings, config IDs/bytes and absent metadata are refused.
Actual acquisition, builds and image readback still need a separately reviewed
future run.

`context()` remains unchanged: its whole-service Git archive includes the
new files without a new packaging list. `recovery_audit().source_files` now
includes all declared dependency/base build inputs and the original source
definition, with input hashes and OCI identity chain checked before reporting
actual hashes. This is not a list of every application file copied into an
image, nor production image verification. Shared Business workers receive the
same declared build-input inventory. Production parameters remain 152 nulls;
readiness, execution, activation and qualification remain false.

The only reference hash changes are `business_api/Dockerfile`,
`admin_service/Dockerfile` and `ai_gateway/Dockerfile`. The audit/adapter and
new helper are not reference-bound artifact paths. Every retained upstream,
numbered migration and project artifact is checked as a complete closure;
single-byte Dockerfile and build-input drift tests reject altered bytes.

**Not executed:** Docker pull/build, fresh service dependency installation,
pip check inside an image, service startup/API/DB/AI-provider paths, native
library imports, real arm64 execution, full product gate or production
acceptance. Future qualification must build and run each candidate in an
authorized isolated environment, use synthetic configuration, capture pip
check and runtime/API evidence, and preserve rollback/image identities before
any separately authorized release. No Actions run or deployment is part of
this preparation.

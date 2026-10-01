# Existing-service cloud performance foundation — 2026-10-01

This is the current foundation handoff. Prior CI/regression receipts remain evidence;
full A/B/C is deferred until a stable candidate and new explicit approval. This work
adds local orchestration, not a fourth/fifth CI authorization or release readiness.
All definitions live in Git; credentials and production data do not.

## Identity and verification

Read `.devcontainer/perf/foundation.json` with each run's `stack.json`. Product
candidate 43 is applied in the development ancestry. The remote development tip
observed was `c2ed68528498d944b0ec04c1b20ed26f04cb70d3`; main remains
`1178b2ccca247d526ae3dd564d209f341b588ab3`. Local previous checkpoints
`67d1823ed276b56dcd7c85e25e30b25692ed0277` and
`8828682c4dae3fe5e969755628ccfd0b459d4369` are retained. The new foundation
checkpoint is local and unpushed; obtain its exact HEAD/tree with `git rev-parse
HEAD HEAD^{tree}`. Do not mistake an environment/orchestration commit for another
product optimization candidate.

`prepare` records actual commit, dirty status, complete source-content hash, lock
hashes, exact image references and resolved Compose configuration. `run` rejects
source/config drift. A prepared manifest is **not verified startup**. A successful
run requires actual resource inspection, locked interpreter/packages, PG150008,
exactly one unskipped successful JUnit case and clean API/worker/driver exits.
`status` reads actual owned resources; teardown records their literal removal IDs.

Verified here: Python3.13.7 locked environment; 23 isolation/DSN/configuration
negative tests; real Docker Compose v2.40.3 configuration rendering; cgroup v2
capability inventory; small native PG17.11 workload at migration077 (15.75s) and
086 (13.73s), each 1,000 sources/1,500 leaves, 100/1,000 changes, four editors,
replay/stale and independent snapshot assertions. Both had one dependency
warning and no skipped case. The first native attempt used a SQL_ASCII database
and failed while serializing identity bytes before workload execution; retained
log records the failure. Recreating only this new, owned empty database as UTF8
resolved its setup. The dedicated native cluster is stopped and retained for
seven-day evidence review.

**Unverified:** Docker build/start/health/stop, runtime quota enforcement, actual
separate-service HTTP/worker smoke and full 30k/45k workload. The daemon currently
has no images; prior pulls hit quota/storage/provider restrictions. This task did
not retry pulls, prune storage, change authentication or use another mirror.
Config-only receipts intentionally used an unavailable zero image ID; they
cannot run or establish image provenance. Native PG17.11 is not PG15.8 proof.

## Actual stack and resource boundary

`.devcontainer/perf/compose.json` runs existing PostgreSQL, `business_api.app`
through its injectable synthetic auth backend, the real
`business_api.compute_projection_jobs --loop`, and the existing
`scripts/cloud_workload.py` driver. Source is mounted read-only. All containers
share the owned PostgreSQL loopback network namespace on one **internal** bridge;
there are no host/public port bindings. PostgreSQL listens on127.0.0.1. The only
host writable bind is the new evidence directory. Only owned database/runtime
volumes are accepted; no external volume, host network, Docker socket, privilege,
production DSN, inherited `.env`, provider credential or credential mount exists.
The shared runtime directory is writable only within this synthetic stack (mode
0777 because driverUID0 and development servicesUID1000 share it); it contains
non-secret synthetic schema routing and coordination markers.

| Container | CPU ceiling | Memory/swap ceiling | PID ceiling |
|---|---:|---:|---:|
| PostgreSQL | 1.50 | 1,536MiB | 128 |
| API | 1.00 | 768MiB | 128 |
| Projection executor | 0.75 | 768MiB | 128 |
| Driver/observers | 0.25 | 512MiB | 128 |
| Sum | **3.50** | **3,584MiB** | separate limits |

Ordinary Compose `cpus`, `mem_limit`, `memswap_limit==mem_limit` and `pids_limit`
are inspected in Docker HostConfig before workload writes. These are summed
container-group ceilings below4CPU/4GiB, **not a physical whole-machine4GiB
qualification**. Host/kernel/Docker daemon, image build/pull, filesystem cache
outside charged cgroups and any Windows Qt desktop are outside the group. The
remaining0.5CPU/512MiB is planned headroom, not an enforceable host overhead cap.
OOM, restart, wrong caps/images/env/mounts or service failure invalidates the run.
No host cgroup or security settings are modified.

Admin and AI are existing services, but their GoTrue/service-role/provider
credentials and external integration are not available in this synthetic scope;
therefore they are not operationally included or counted as qualified.
`diagnostics_retention_scheduler --target prod` is deliberately excluded. No
Redis, Node, domain, public ingress, new credentials or paid server is needed.

## Rebuild and run on another authorized Linux cloud computer

Use a fresh authenticated checkout of the committed task/development branch;
never overwrite a dirty checkout. Use `.python-version` (3.13.7) and
`scripts/cloud_dev.py setup --venv <NEW_OUTSIDE_REPO_VENV>` for the existing hash
locked host tooling; then invoke that venv's Python below. `python -m pip check`
and `python scripts/cloud_dev.py doctor` give the environment/source inventory.
Existing `.devcontainer/Dockerfile` installs those same two hash locks. Its
Python base tag and apt packages still need reviewed digest/OS pinning for
bit-identical image rebuilding; this is development, not release provenance.
An actual built image ID is required, and the runner rechecks Python and every
applicable locked package version in the driver image. All services use that
same inspected image ID.

On an authorized daemon with sufficient storage and registry access, build once:

```sh
docker --host unix:///var/run/docker.sock build -f .devcontainer/Dockerfile -t costflow-cloud-locked .
docker --host unix:///var/run/docker.sock image inspect costflow-cloud-locked --format '{{.Id}}'
# PG image must already exist. Pulling/building is outside this task's execution.
# Previously verified immutable reference (actual runtime must be150008):
# postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809
python -m scripts.cloud_perf prepare --image sha256:<ACTUAL_BUILT_IMAGE_ID> --rows 1000 --output /tmp/costflow-perf-NEW-smoke
python -m scripts.cloud_perf run --output /tmp/costflow-perf-NEW-smoke --timeout 600
python -m scripts.cloud_perf status --output /tmp/costflow-perf-NEW-smoke
python -m scripts.cloud_perf teardown --output /tmp/costflow-perf-NEW-smoke
# After successful isolated smoke, prepare a separate fresh output/owned stack:
python -m scripts.cloud_perf prepare --image sha256:<ACTUAL_BUILT_IMAGE_ID> --rows 30000 --output /tmp/costflow-perf-NEW-30k
python -m scripts.cloud_perf run --output /tmp/costflow-perf-NEW-30k --timeout 5400
python -m scripts.cloud_perf teardown --output /tmp/costflow-perf-NEW-30k
```

Run only via the guarded entry point, not direct Compose. It pins the local Unix
socket and removes context overrides. No image pull/build happens inside `run`;
missing images or unsupported controls fail closed. Configuration is checked
before PostgreSQL initialization writes into its **new owned volume**; full
runtime inspection and the in-container dependency/PG check precede fixture and
business workload writes. Failure/timeout stops captured owned container IDs,
retaining logs/evidence/volumes; `teardown` removes only the ownership-matched
literal container/network/volume list. It never prunes, deletes source/evidence
or follows a guessed resource name. If ownership changed, stop and inspect.

The driver seeds deterministic synthetic records: fixed keys/content, first half
split into two leaves, second half one leaf, then100 and1,000 source changes and
four known synthetic editors. Remote mode uses migrations through086. It retains
existing leaf counts, OCC/replay/stale, manual-note/amount protection, terminal
jobs and two independent client revision/hash/payload checks. Request IDs are
fresh and concurrent scheduling is recorded, not assumed identical. The old
in-process `FIXED_ARRIVAL`/expired-worker monkeypatch controls are rejected in
remote mode rather than pretending they affect the separate API/worker.

## Observation, limits and next decision

`container-resources.jsonl` captures API/worker/PG/driver CPU and charged memory
through Docker stats; driver resources include lock/job status sampling. API
logs record phase/path/status/elapsed response time; workload JSON records HTTP
ACK, waiting for real executor publication and each validated observer snapshot.
Remote SQL tracing is explicitly **driver queries only**, not a claim to API/
worker SQL timing. Worker job status/terminal assertions establish its stage
boundary; detailed worker internal timing remains a possible later diagnostic.
Neither TestClient nor network observers measure Qt entry, first visible frame,
paint, human interaction or Windows GUI latency. Desktop4GB, WindowsDPAPI,
installation, signing and release controls are future distinct gates, not all
prerequisites to this foundation implementation.

90minutes is an operational full-workload timeout, **not an evidence-based30k
runtime prediction**. Native1k13.73s cannot be scaled linearly to a capped stack.
Each publication wait is at most20minutes; service bootstrap waits180s, Compose
PG health is bounded, failure stop may take75s and terminal join10s. Build/pull
cost/time is unestimated and outside runtime bounds. No new CI or paid execution
was started; current incremental paid compute is zero, actual prior bills remain
unknown. Original remaining budget and the conservative$0.50 buffer are unchanged.
Obtain the first actual container smoke timing before proposing a paid batch.

Docker logs rotate at2MiB ×1 per container; resource trace is limited8MiB;
ordinary evidence is limited32MiB during observation and retained7days. A size
breach stops the workload and cannot be reported as a pass. Keep failures and
receipts; do not overwrite a previous output directory or delete by glob.

Minimum next infrastructure decision: reuse an authorized Linux Docker host with
working image storage/registry access, run this isolated1k smoke, then consider
30k. No additional service or paid machine is yet justified. User has confirmed
Tencent **Lighthouse, Shanghai**, but no instance identifier/IP or authenticated
access route is supplied. To perform authorized read-only discovery later,
provide/select the existing Shanghai Lighthouse instance ID (or verified host)
and its existing authorized console/SSH connection route. Do not guess a host,
reuse production DSNs or create keys/users/security rules. Production data stays
outside this synthetic stack and Git.

## Bounded official-route retry and prepared runner route

A subsequent authorized local retry used a180-second bound on the exact plain
PG15.8 digest above. It failed in0.27s with:

```
Error response from daemon: toomanyrequests: You have reached your unauthenticated pull rate limit. https://www.docker.com/increase-rate-limit
```

Docker still contains zero images, containers, volumes and build cache. The
command executor briefly disconnected later, then `pwd`/reads resumed; no pull
outcome was uncertain and no duplicate pull/build was submitted. The visible
Docker-root filesystem had27GiB free, but the `vfs` driver copies layers and
provider backing quotas may be invisible. A10GiB free-space threshold is a
conservative planning guard based on the existing1.3GiB installed dependencies,
base/PG images, apt, pip cache and vfs layer copies, not measured image demand.
No Docker/cache data was deleted, no credentials changed, no mirror was used.

Missing objects are exact PGimage
`postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809`,
Python base `python:3.13.7-slim-bookworm` (its immutable digest is **not resolved**),
and the built locked-development image ID. There is no image archive, layer cache
or approved imageID to import. Python uses the same blocked official registry;
a second request or attempted build would add no useful foundation proof.
The Dockerfile now accepts `COSTFLOW_PYTHON_BASE` so a successful ordinary pull's
recorded `python@sha256:...` can be used for the exact build; apt remains unpinned.

The smallest prepared fallback is one standard GitHub-hosted `ubuntu-24.04`
**Docker stack smoke**, without Windows, fullA/B/C, native-PG substitution,
30k workload, cache, production secrets or image publication. Existing `main`
has no manual foundation workflow, and GitHub requires a manual workflow in the
default branch. Therefore a prepared **single-push, exact-before guarded** workflow
is used on the existing development branch; it needs new explicit approval and
is not launched by local preparation. The new workflow path is separate from
the old Windows follow-up path, so the proposed push need not trigger that job.

Proposed approval scope: one atomic non-force push of the reviewed source plus
its prepared entry commit to `cloud/costflow-foundation-20261001`, only if the
remote beforeSHA is still `c2ed68528498d944b0ec04c1b20ed26f04cb70d3`; one attempt,
one Linux job, fixed sourceSHA,45-minute job limit, ordinary officialPG/Python
pulls then locked build,1k/1.5k/four-editor real-service smoke, caps/health/resource
inspection, owned-resource cleanup and one32MiB artifact retained7days. No retry,
PR/main/merge/release/deploy/account settings or other paid resource. If remote
moved, rebind the plan before requesting approval rather than force-pushing.

Minimal build context is only Dockerfile plus the two hash locks (about188KB).
The tracked source is about31.7MB; checkout and image build remain separate.
No existing local image/tar needs transfer. Runner host orchestration needs only
Python3.13.7 standard library; actual service dependencies are installed and
verified in the built image, avoiding a redundant host1.3GiB installation.
Prepared runner pulls each have90s limits, build has15minutes, smoke has8minutes
plus bounded startup/stop (12-minute outer cap), cleanup has3minutes. Checkout/
Python setup/preflight/package/upload have explicit2/3/1/1/2-minute step caps.
These leave roughly2minutes of scheduling/grace headroom inside the45-minute job;
its hard timeout can still truncate evidence, which cannot count as qualification.
There is no defensible measured Docker-build/service-smoke runtime yet. Prior
native1k13.73s is diagnostic only;45minutes is a cost bound, not a runtime forecast.
The private standard Linux runner has2CPU/8GiB: inspected container ceilings
prove the configured group limits only, not throughput on a physical4CPU/4GB VM.

[GitHub pricing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
checked2026-10-01 is$0.006/min for standard x64 Linux and$0.25/GiB-month artifact
storage. Counting no free allowance:45minutes≤$0.270;32MiB seven days using a
conservative28-day month≤$0.001954; proposed added maximum≤$0.271954 before tax.
Retaining the original$0.50 uncertainty buffer and prior compute estimate
$0.940009418 gives≤$1.711963 of the original$2 envelope. Actual billing remains
unknown; this budget calculation does not authorize execution.

The prepared entry is `.github/workflows/cloud-perf-foundation-smoke.yml`. Its
fixed source is the identical immutable SHA in `SOURCE_SHA` and checkout `ref`,
a descendant of retained `730773aea05d975e23c8375117562f1f321ed5b8`. The workflow
entrySHA and executed sourceSHA are both recorded; source annotations do not
attempt to predict their own commit hash. YAML, embedded Python, shell syntax and upload-bound
negative behavior are locally checked; GitHub execution itself is **not verified**.
Compose2.40.3/Docker28.4.0 are the tested local versions; runner versions are
recorded before any pull, and required cgroup/memory/swap controls fail closed.
This prepared job includes exactly one workload case and no historical gate
manifests. It cannot be called full regression, full restore or release proof.

A final official-image compatibility check found Python's public source-signing
fingerprint in the [official Dockerfile](https://raw.githubusercontent.com/docker-library/python/master/3.13/slim-bookworm/Dockerfile).
The image guard now accepts only `GPG_KEY=7169605F62C751356D054A26A821E680E5FA6305`;
unknown bindings/environment names and other fingerprint values still fail
without printing values.26 guard contracts passed, including independent review.
The current official Dockerfile proves this public metadata convention, not the
still-unresolved Python3.13.7 image digest or runtime startup.

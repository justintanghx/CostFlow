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

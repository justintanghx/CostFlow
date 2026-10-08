# Existing-service cloud performance foundation — 2026-10-01

## Current verified terminal: initialized small container foundation

[Run36858782580](https://github.com/justintanghx/CostFlow/actions/runs/36858782580)
completed successfully on2026-10-01, one standard Linux job, attempt1.
Executed clean source `561b4fd77bff03b4af5170b9f0fdf25304369c18` from published
entry `b8bce176630af1ccb863267065445500d6988cdf`. Fresh checkout, Python3.13.7,
hash-locked install, pip check, actual PyQt6 imports and pinned official image
pulls/build all passed. Image archives were not published or retained; apt
packages remain unpinned, so this is not bit-identical release provenance.

The explicitly initialized fixture uses the shipping empty FLOW builder,
commits a positive revision1 with zero detail/rollup/leaf counts, then releases
the real worker. All four required bootstrap types must succeed. The complete
1k source/1.5k leaf/four-editor scenario passed: 100/1,000-row changes, stale/OCC
and replay assertions, manual notes/amount protection, terminal projections and
two independent HTTP observers each verifying1,500 row identities/amounts and
two manual notes. Final physical projection rows are2,000, including500 parents.
All75 durable compute jobs succeeded, no failed or nonterminal jobs. JUnit has
exactly one passed case, no failure/error/skip; testcase49.811s, suite61.173s.
API readiness returned200, actualPG15.8 and110 applicable locked packages were
verified. API/worker/driver clean exits and no observed OOM/restarts are enforced
by successful orchestration; a separate terminal inspection was not retained.

Actual Docker HostConfig quotas sum3.5CPU/3,584MiB, memory+swap equal memory and
128 PIDs each. Sixteen real Docker stats samples are retained. The hosted runner
reported2CPUs and8,323,969,024 bytes RAM: this verifies configured container
quotas, not dedicated four-core capacity, stress-limit behavior, GUI latency or
whole-machine4GB qualification. The literal removal manifest matches four
containers, one internal network and two owned volumes; removal steps succeeded
and state is `retired-owned-resources`, `verified=true`.

Artifact11161026164 is53,968 bytes (410,017 raw bytes), with21 files independently
hash/size verified, expiry2026-10-08T12:03:02Z. SHA256:
`dd10ad1d96029c14e9428ae14db95e0f8f1f0d30f3733131089601661fb8c1f1`.
[Portable result receipt](qualification/cloud-foundation-initialized-20261001.json)
and [per-run budget ledger](qualification/cloud-foundation-budget-20261001.json)
retain exact identities, verification boundaries and all eight foundation runs.
Seven runs followed the expanded repair/retest authorization; the final one
passed. Necessary startup repairs affected orchestration/dependencies only:
exact digest-bound PG metadata exception, Qt runtime libraries/import check,
preflight-gated driver, private0700 control parent with only synthetic01777
output child mounted writable, and seed-before-worker coordination. Source stays
readonly and driver capabilities remain dropped. Rebuild/run uses the exact
workflow and existing scripts; no optimization or product guard was changed.

Cumulative gross estimate is$1.090025385, including prior estimate$0.940009418,
all eight foundation jobs ($0.150) and their seven-day artifacts. With$0.50
buffer this is$1.590025385/$2. Standard Linux minutes are rounded per job at
[$0.006/minute; storage $0.25/GiB-month](https://docs.github.com/en/billing/concepts/product-billing/github-actions).
Timing API returned zero billable milliseconds, which does not establish free
use; actual bill and account quota remain unknown. No further CI is needed for
this initialized small smoke. A hypothetical further45min job plus maximum
artifact storage and buffer would reserve$1.861978510; this is not a launch.

The supported guarded runner already performs empty FLOW initialization before
worker bootstrap; no manual database step is missing. Raw worker startup on an
uninitialized database is unsupported by this foundation entry. Its retained
run36858035764 failure (`scope status flow identity is unavailable`) is useful
negative evidence, not a failure of the supported initialized start. First
installation remains separately unqualified. Full A/B/C, restore/migration,
30k, Windows/GUI, production authentication and release remain outside this pass.

## Supported clean start on another authorized Linux cloud computer

Use existing GitHub authentication for the private repository. Prerequisites:
Python exactly3.13.7, Git, Bash/GNU timeout, an ordinary local Docker Unix socket
at `/var/run/docker.sock`, Compose v2, cgroup v2 with CPU/memory/swap controls,
registry access and at least10GiB free disk for the2.32GB built image plus layers,
build context and evidence. This disk allowance is a planning reserve, not a
measured peak. The passing hosted machine had2CPUs/7.75GiB RAM; this path does
not qualify a whole4GB machine or Windows GUI. Never overwrite another checkout.

The following setup uses new task-owned paths, both existing hash locks, pinned
official images and a minimal build context containing only the two locks:

```bash
set -euo pipefail
costflow_start_root=$(mktemp -d /tmp/costflow-clean-start.XXXXXX)
git clone --single-branch --branch cloud/costflow-foundation-20261001 \
  https://github.com/justintanghx/CostFlow.git "$costflow_start_root/source"
cd "$costflow_start_root/source"
git rev-parse HEAD
python3.13 scripts/cloud_dev.py setup --venv "$costflow_start_root/venv"
"$costflow_start_root/venv/bin/python" scripts/cloud_dev.py doctor
costflow_build_context="$costflow_start_root/build-context"
mkdir -p "$costflow_build_context/requirements"
cp requirements/cloud-build.lock requirements/cloud-dev.lock "$costflow_build_context/requirements/"
timeout --signal=TERM --kill-after=10s 90s docker --host unix:///var/run/docker.sock pull \
  python@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d
timeout --signal=TERM --kill-after=10s 90s docker --host unix:///var/run/docker.sock pull \
  postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809
timeout --signal=TERM --kill-after=10s 900s docker --host unix:///var/run/docker.sock build \
  --pull=false \
  --build-arg COSTFLOW_PYTHON_BASE=python@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d \
  --iidfile "$costflow_build_context/built-image-id.txt" \
  -f .devcontainer/Dockerfile "$costflow_build_context"
"$costflow_start_root/venv/bin/python" -m scripts.cloud_perf smoke \
  --image "$(cat "$costflow_build_context/built-image-id.txt")" \
  --output "$costflow_start_root/smoke" --timeout 480
```

After setup, the final command is the supported one-command lifecycle. It calls
existing `prepare`, `run` and ownership-checked `teardown` as separate processes,
preserving the existing runner's failure-stop behavior. The real driver performs
migrations through086 and the shipping empty FLOW builder, commits revision1
with zero counts, then releases the real worker. All four bootstrap types must
succeed before the1k/1.5k/four-editor workload proceeds. Initialization happens
automatically in this fixture; it is not a separate manual command. No fake
identity, failed-job waiver or product guard change is involved.

Success means the existing full small workload and teardown both passed. A
prepare/run failure stays nonzero even if teardown succeeds; teardown failure
also returns nonzero. Evidence stays in the output directory. Repeating the
same command with the same output fails closed without modifying existing data;
choose a fresh output for another isolated stack. This is not a persistent
restart or an initializer for an existing business database. Direct Compose or
raw `compute_projection_jobs --loop` bypasses these prerequisites and is not the
supported foundation start. Missing seed coordination fails visibly, and the
raw-empty project failure above remains preserved.

All50 focused local guard cases pass (one existing dependency deprecation
warning). Wrapper checks cover failure propagation, cleanup exceptions and repeat
preservation; the missing-image command failed before resource creation and
retired its empty owned manifest. These checks reuse the successful source's
unchanged initialization/run logic; they are not another successful container
run. No additional CI was launched. Fresh checkout and full locked image build
were verified by run36858782580; local clone verification uses the already locked
host environment, not a second fresh dependency installation. Retain ordinary
local setup/evidence for seven days, then reconcile literal task-owned paths;
never prune Docker or broadly delete other work. Apt packages remain unpinned,
and no built image archive is available for reuse.

## Retained prior preparation and failure snapshots

The following sections preserve earlier evidence. Their prepared/unverified
wording describes those earlier checkpoints; current qualification is above.


Current follow-up finding: run36858035764 reached real locked services, PG15.8,
resource guards and seed commit, but project bootstrap failed with
`scope status flow identity is unavailable`; three other bootstrap types
succeeded. No source/editor/snapshot success is claimed. The pristine worker-only
bootstrap gap is retained. The local next fixture uses the existing shipping
empty-FLOW initializer, as in `test_financial_ledger_desktop_postgres.py`, with
positive real revision and zero-count assertions before releasing the real
worker. This qualifies an explicitly initialized fixture only, not pristine
installation. No product identity/availability guard is changed.

## Local diagnosis of the approved run's precreation failure

Ordinary anonymous read-only Docker Registry requests recovered both exact pinned
indexes, their linux/amd64 manifests and image configs. Each JSON byte stream was
SHA-256 verified against its parent descriptor. No layers were downloaded, no
container ran, and no mirror, credentials or Docker configuration changed.

The PostgreSQL index `8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809`
selects amd64 manifest `68c8f729caca8638396647002948c0ab753fda787cbee9e887f7166169c6b87e`
and config `0b42deb40e1694f2595be402b1c3d9f0ab132aef0912f0904d1f3efc94edc9e1`.
Its only previously unlisted environment name is `DOCKER_PG_LLVM_DEPS`.
The config history declares this upstream ENV and references it as package names
in the PostgreSQL `apk` build step. This is standard build metadata, not a runtime
database binding. The pinned Python config has no unlisted name; the development
Dockerfile adds only the three previously allowed Python/Qt names and replaces
PATH. Its RUN instructions cannot persist a new image Config.Env entry.

The old guard at `bfbd9c09` deterministically rejects the recovered PostgreSQL
config. The local repair accepts this single field only for the postgres family,
the exact verified config ID and its exact value SHA-256. The generic allowlist
is unchanged. All other unknown fields still fail before container creation.
Malformed/duplicate entries, wrong signing fingerprint, family, ID or metadata
value fail with names-only JSON reason and validated image identity. No rejected
value is included. The main command retains `image-environment-rejection.json`
before creation; the local workflow evidence list now includes this file.

The test fixture copies the environment from this verified public image config.
36 focused guard cases pass, including malicious value, identity, family,
credential, duplicate and malformed cases. Independent review confirms the
digest chains, before/after reproduction and fail-closed exception. The failed
CI itself did not retain the rejected names or PostgreSQL image ID, and the
built development image was not retained: this diagnosis establishes the exact
pinned config's reproducible defect, not a newly observed successful CI result.

Minimum useful next verification, **requiring new approval**, is one unchanged
size 1k/four-editor isolated Linux smoke after freezing the repaired source and
a new explicitly guarded entry. Retain existing 45min ceiling, 480s workload
timeout, 32MiB evidence ceiling and seven-day retention. Inspect both image
environments before creation; then require all four actual container caps,
locked Python/PG versions, service health, complete workload assertions,
telemetry and owned cleanup. Maximum compute remains $0.270 (45 standard Linux
minutes at $0.006), plus at most about $0.002 storage for the artifact ceiling.
Prior estimate after the failed run plus this maximum and $0.50 buffer is below
$1.725 of the original $2 budget. Actual billing/account quota remains unknown.
Do not retry the old entry: it is frozen to the old source and one consumed
approval. No additional CI, push, full A/B/C or release qualification occurred.

Historical initial terminal: [run36851948254](https://github.com/justintanghx/CostFlow/actions/runs/36851948254),
attempt1, **failed before container creation**. Official pulls and locked build
passed; an unknown image environment name was rejected. Runtime/service/workload
qualification is still absent. Read the terminal section below before the earlier
prepared-only handoff.

Local read-only diagnosis subsequently recovered the exact official image metadata
and established a narrow false rejection; see the diagnosis below. It does not
change the failed run's result and has not been pushed or executed in CI.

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

## Historical runner mechanics

Use the current supported clean-start section above. Earlier manual lifecycle,
mutable-tag/full-context build and30k examples are superseded;30k execution
requires separate qualification authority.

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

## Approved one-shot Docker run terminal — 2026-10-01

The user subsequently approved exactly the prepared push/run. Remote before was
`c2ed68528498d944b0ec04c1b20ed26f04cb70d3`, executed source
`22abdcded067e354db01070029c0a33a67707ca1`, entry/published development tip
`ba5a5885c76d4f3eabc09463b0d7cf7f71671c30`. Main stayed
`1178b2ccca247d526ae3dd564d209f341b588ab3`. Prepush all five prior branch runs were
completed; after push exactly one new run/one Linux job/attempt1 was confirmed.
Other workflow files remained byte-identical, so no Windows/full gate was triggered.

Run36851948254: job103seconds (10:53:43–10:55:26UTC), run107seconds. Source/Python/
disk preflight passed; both official pulls passed in8seconds; existing locked
image built in74seconds and its build-time pip check passed. Runner recorded
Docker28.0.4, Compose2.38.2, cgroupv2 memory/swap controls,2CPU/8,323,969,024bytes RAM,
13,408,903,168bytes free disk. These are capability/setup observations, not actual
runtime resource-limit proof.

Actual build outputs:

- Python base `python@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d`.
- Built development image `sha256:41245a96d665326e796132c80b9ef7c972993ec6b1931dc3e14d924bb12124dc`, size2,314,057,759bytes.
- PG pull used the planned immutable15.8 digest; its actual imageID was not retained
  and no server was started. Image archives were not published/retained.

The smoke step failed at `checked_image_environment`, before state `starting`
and before Composeup, with `Image embeds unexpected environment; do not expose
it in artifacts`. The log/artifact did **not** retain the unknown name or which
image rejected it; a public build-metadata field is plausible but remains an
inference. Do not expand the allowlist based on that guess. Cleanup succeeded
with an empty containers/networks/volumes removal list, and `stack.verified` stayed
false. There is no JUnit, result-1000, runtime inspection, API health, telemetry,
actual caps or running-service shutdown evidence. Expected workloadcases1,
executed0; this is neither a pass nor a skipped-coverage substitute.

Artifact11156162412 is22,786bytes including outer packaging; inner ZIP22,616bytes,
ten manifest members/raw102,963bytes. All inner SHA256/size entries and the outer
artifact digest verified independently. Retention expires2026-10-08 10:55:24UTC.
Local evidence is `/workspace/costflow-container-ci-20261001/final-receipt.json`;
readable logs/artifact contents are sibling files. No second push/retry/CI or
registry-control bypass was performed.

Observed103seconds implies two rounded standard Linux minutes: estimatedcompute
$0.012. Artifact seven-day storage estimate≤$0.000001327 (no free allowance and
28-day month). Prior estimate$0.940009418 plus this attempt and$0.50buffer gives
approximately$1.452011 of the original$2 envelope. TimingAPI reports billable0
and run107000ms; neither proves free usage or exact account quota. Actual bill,
free-minute debit and remaining account quota remain unknown.

Small safe repair completed **only locally, unpushed**: retain the exact same
allowlist/rejection but report canonical sorted unknown names, a validated image
ID and fixed development/Postgres family. Malformed/overlong names are represented
by count, and values never appear.29 guard contracts passed, including credential
sentinel/log-injection negatives; independent review passed. This improves a
future diagnostic, not the failed run. Identify the exact pinned image's rejected
metadata before changing policy; another paid execution needs new approval.

# Existing CI resource path and one-run ten-service acceptance

This is a preparation plan for the integration owner's next authorized existing
Linux CI job. No workflow, daemon, security policy, storage driver or production
state was changed. The added modes in `scripts/phase9_synthetic_api_rehearsal.py`
observe metadata, check private records, and explicitly execute one admitted
synthetic stack through `--ten-service-run ... --execute`. This preparation has
not executed that ten-service mode or activated CI.
The strict production/staging compiler remains inert and unchanged.

## Evidence establishing the resource path

The existing `postgres-linux` job already pulls
`supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`.
Read-only GitHub job metadata confirms step9 succeeded in
[run37277861168/job111658824844](https://github.com/justintanghx/CostFlow/actions/runs/37277861168/job/111658824844).
That job subsequently finished cancelled. Its ephemeral runner is unavailable;
its successful acquisition is evidence for reusing the retained once-per-job
pull in a future owner-scheduled stage, not a current cache lease or a passing
recovery job. The examined workflow source `496184e3c614a442a3ec4809786f1a1796b07a9d`
uses `ubuntu-latest` and a45minute job timeout. This branch's older workflow
differs; the integration owner must schedule against its reviewed final source.

The frozen index resolves on linux/amd64 to platform manifest
`sha256:caae3d066f437332d593011e3e7ecf78ab005ce9b89378efd53f97f0410563ad`
and config/image ID
`sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d`.
Only manifests and bounded config blobs were read this turn; no layer blobs were
downloaded. [Image metadata](../../docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json)
records all five immutable vendor refs, platform/config bindings, original argv,
default users and declared volumes. Raw config bytes were verified against each
content digest before selecting non-secret metadata. PG declares no volume in
this exact config; do not infer anonymous-volume behavior from ordinary PG.

The private repository's standard Linux runner is documented as2CPU/8GB with
14GB nominal SSD, and the current Ubuntu image documents Docker/Compose/Skopeo.
Neither establishes actual driver, free bytes or unused included minutes.
Sources: [runner limits](https://docs.github.com/en/actions/reference/runners/github-hosted-runners),
[Ubuntu image](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md).
Require a fresh native readback; `overlay2`, or `overlayfs` with the recognized
containerd snapshotter, is admitted. [VFS](https://docs.docker.com/engine/storage/drivers/vfs-driver/)
copies whole parent layers; its prior failed PG pull is not a COW estimate.
The current cloud daemon stays unchanged and is excluded by the observer's
existing-CI-job guard. No VFS re-pull is proposed.

## Admission and proposed bounds

Use this stage serially, after the retained PG pull and before another Docker
recovery/load partition. Preserve the existing workflow service PG and every
baseline resource; the acceptance count is ten canonical owned services, not
ten total containers on the runner. The unrelated workflow support PG can be
an eleventh container. Baseline load is reflected in actual available memory.
Do not run the load partitions concurrently with this stage.

The [budget](../../docs/rehearsal/ten-service-runner-admission-20261005/budget.json)
is a bounded proposal. It does not qualify ten-service capacity:

| Additional acquisition component | Bytes |
| --- | ---: |
| Four vendor images plus pinned Python3.13/3.12 bases, prior virtual-size readback | 1,745,036,892 |
| Three locally built images, each capped at512MiB | 1,610,612,736 |
| Largest serial compressed download scratch | 327,072,637 |
| Build transient ceiling | 536,870,912 |
| Tracked source context ceiling | 134,217,728 |
| Synthetic PGDATA/runtime ceiling | 536,870,912 |
| Private logs/evidence ceiling | 67,108,864 |
| Filesystem metadata ceiling | 134,217,728 |
| Sum | 5,092,008,409 |

The5GiB ceiling includes the two bases conservatively and credits no sharing
between final application images. PG is already in the measured baseline;
this proposal must not pull it again. Image virtual sizes are not physical
filesystem measurements. Build transient/metadata ceilings remain unmeasured
on the selected runner and require active guards. Serial acquisition/builds,
no package caches, bounded context/output and exact owned cleanup are required.
If the observed peak exceeds the ceiling, stop; do not expand it or delete
unrelated caches. The prior successful small builds support feasibility, not a
guaranteed peak. Admin must use its reviewed official-PyPI/public-CA recipe;
[the earlier diagnosis](../../docs/rehearsal/admin-pypi-diagnosis-20261005/AUTHORIZATION_AND_PORTABILITY.md)
does not authorize a new mirror, proxy bypass or TLS exception.

Admission requires actual free disk≥13GiB before acquisition, ≥9GiB after image
preparation, and a continuous8GiB floor. Docker root, runner scratch, root and
owned target paths must use the budgeted filesystem; the observer verifies the
first three, and the owner must verify target bind paths without following
symlinks. Acquisition growth≤5GiB; runtime/cleanup growth≤1GiB from their fresh
baseline. Sample effective memory and actual filesystem free bytes at least
every2seconds, including preparation and cleanup. Stop dependent work on reserve
breach, sampling failure or unbounded builder scratch. The consistency checker
rejects absent end coverage and gaps>2.1seconds; snapshots alone are insufficient.

| Service | Memory MiB | CPU millicores |
| --- | ---: | ---: |
| db | 512 | 500 |
| auth | 256 | 200 |
| kong | 256 | 200 |
| rest | 128 | 100 |
| supavisor | 512 | 250 |
| business_api | 384 | 200 |
| admin_service | 192 | 100 |
| ai_gateway | 384 | 200 |
| projection_job_executor | 512 | 150 |
| diagnostics_retention | 128 | 100 |

The cap sum is3264MiB/2CPU. Initial effective memory must be≥4544MiB: caps plus
1GiB reserve and256MiB native helpers. Every container uses equal memory/swap
limits, PIDs128, a numeric nonroot UID:GID, read-only root, dropped capabilities,
no-new-privileges, restart=no, the owned internal network and no published ports.
These caps need actual validation; they are not Lighthouse4GB qualification.
Visible cgroup memory ancestors are checked by the retained fresh-cluster helper;
hidden/unsupported hierarchies block. CPU capacity is the minimum of actual
process affinity, Docker's reported upper bound and every visible v2 `cpu.max`,
including the mount root. A visible root quota is measured but identifies a
namespace/bind view whose hidden ancestors cannot be verified; admission blocks.
An initial hierarchy root without `cpu.max` must expose the CPU controller.
Missing/unreadable/malformed ancestor controls, v1 CPU and ambiguous mounts block;
host CPU count alone cannot establish container capacity. The construction
wrapper repeats this gate before its first image pull. These are upper bounds,
not CPU reservations. See the [kernel CPU/namespace contract](https://docs.kernel.org/admin-guide/cgroup-v2.html).

The owner must provide fresh private evidence for this private repository's
included minutes and an already authorized standard runner job, bound to its
run/job IDs. Acquisition needs≥900seconds and15included minutes remaining;
runtime rechecks≥690seconds and12minutes. The combined envelope is210seconds
preparation,600seconds runtime and90seconds cleanup. No extra job, larger runner,
paid minute, new storage or Actions activation is authorized by this document.
Expired time/quota/driver/capacity inputs fail before dependent work.

## Private records and commands

Use [the incomplete template](ten-service.admission.template.json), selecting
one `acquisition` or `runtime` section into a private0700 directory outside the
checkout. Unknown fields remain null until read back. `--ten-service-plan`
does not turn a supplied claim into independent evidence. All input records
require their accepted byte SHA-256,0600 regular files and protected ancestor
directories through the retained reference reader. Output filenames must be
unused; writes are exclusive0600. These modes prohibit `--execute`.

The following commands are for the integration owner inside the authorized
existing job, after selecting the exact final source and a private record path:

```bash
umask 077
SOURCE_COMMIT=$(git rev-parse HEAD)
SOURCE_TREE=$(git rev-parse 'HEAD^{tree}')
python -B scripts/phase9_synthetic_api_rehearsal.py \
  --ten-service-observe --expected-commit "$SOURCE_COMMIT" \
  --expected-tree "$SOURCE_TREE" --output "$PRIVATE_DIR/observation.json"
# Fill the acquisition record from that readback and owner cost evidence.
RECORD_SHA=$(sha256sum "$PRIVATE_DIR/acquisition.json" | cut -d ' ' -f 1)
python -B scripts/phase9_synthetic_api_rehearsal.py \
  --ten-service-plan "$PRIVATE_DIR/acquisition.json" \
  --expected-record-sha256 "$RECORD_SHA" --expected-commit "$SOURCE_COMMIT" \
  --expected-tree "$SOURCE_TREE" --output "$PRIVATE_DIR/acquisition-plan.json"
```

After bounded preparation, obtain a new observation and runtime admission.
Its `acquisition` embeds the original acquisition admission, canonical plan
digest (`smoke.digest`, not file-byte SHA), private readback SHA and timed
resource samples. Runtime observation must be within210seconds of preparation
start and bind the same run/job/source. Each of ten image entries carries its
cached ID/platform/volume readback. The three local builds require final-source
commit/tree, source archive, recipe and installed dependency inventory hashes,
and actual size≤512MiB; Business/Projection/Retention entries must be identical.
Pinned bases are the existing readback refs in image metadata/planning evidence.
Track source recipe adaptations without changing the shipping app modules.
AI/Admin do not consume Business's source ARGs. The reviewed build invocation
must set the five `com.costflow.synthetic.*` labels listed below explicitly;
the executor inspects them rather than assuming Dockerfiles supply them.

The runtime runner must remain an adaptation of the existing lifecycle owner
and canonical snippets, not a new backup/restore executor. The frozen image's
default argv and target adaptation are distinct:

- PG payload preserves `docker-entrypoint.sh postgres -D /etc/postgresql`.
  Review the exact empty-init configuration, nonroot permissions, PGDATA and
  owned `/etc/postgresql` writable/config mounts before starting it.
- Kong uses its image payload `/entrypoint.sh kong docker-start`, the retained
  `real_auth_stack.kong_config()` Auth/REST JSON fixture and private runtime
  prefix. This synthetic fixture does not claim full gateway parity.
- Supavisor preserves `/usr/bin/tini -s -g -- /app/limits.sh`, then the archived
  shell sequence `migrate`, tenant eval from owned `/etc/pooler/pooler.exs`, and
  `server`. An isolated metadata DB must exist before this startup sequence.
- Auth/REST and all three application payloads use their shipping commands;
  AI starts two workers. Retention must explicitly select staging and apply/loop.

All ten payloads sit under the same retained musl/BusyBox supervising shell
entrypoint in `TEN_ENTRYPOINT`. The shell remains PID1 while timeout supervises
the actual child; do not `exec timeout` or `exec` the payload out of this parent.
The per-container deadline is600seconds with5second kill grace. Before runtime,
repeat the tiny detached normal-child143 and ignoring-child137 probes for the
exact wrapper/hash and positively verify their absence. Historical probes do
not qualify this run. Freeze helper/image/argv identity in runtime admission.

Use an explicitly fresh synthetic DB, never a production/restored volume.
Supabase's initialized builtin roles differ from ordinary PG. Reuse the guarded
empty-DB, least-privilege role and schema helpers from
`phase9_local_dump_restore.py`, then the retained
`phase9_synthetic_migration_rehearsal.seed_database(..., canonical_sessions=True)`
fixture/real migration path where its exact empty-public-schema guard holds.
Do not blindly repeat `real_auth_stack.database_seed`'s create-only role SQL,
manufacture migration ledgers, drop incompatible UUID columns, or substitute
the fixture for a production baseline. Establish the AI/schema/pooler fixtures
through their existing code paths and independent snapshot oracles.

## Current-run terminal and cleanup

Create the ten owned IDs with label `com.costflow.synthetic.ten-service=<run_id>`
on internal `cf-ten-<run_id>`. Record `{"admission": <runtime admission>,
"container_ids": <exact ten-name/64hex-ID map>}` privately. After all services
are running, collect two complete read-only snapshots at least5seconds apart:

```bash
RECORD_SHA=$(sha256sum "$PRIVATE_DIR/snapshot-input.json" | cut -d ' ' -f 1)
python -B scripts/phase9_synthetic_api_rehearsal.py \
  --ten-service-snapshot "$PRIVATE_DIR/snapshot-input.json" \
  --expected-record-sha256 "$RECORD_SHA" --expected-commit "$SOURCE_COMMIT" \
  --expected-tree "$SOURCE_TREE" --output "$PRIVATE_DIR/snapshot-1.json"
# Same command, with an unused snapshot-2.json output, after ≥5seconds.
```

The inspector uses only git readbacks, Docker info and image/network/container
inspect. It verifies exact cached PG, all ten running image IDs, fixed resource
caps, current per-service IDs/start times, owned mounts, network membership,
argv/deadline wrapper and declared-volume coverage before emitting metadata.
It omits Config.Env, arbitrary labels and proxy configuration. It invokes no
Docker exec, DB query, pull or lifecycle mutation. The final consistency check
also requires IDs/start times to remain unchanged between snapshots. Physical target path/custody
and private effective configuration remain the runtime owner's responsibility.

Use retained real Auth/recovery TLS/session and synthetic API/job oracles on
these same service IDs. Native loopback TLS/HTTP helpers fit the256MiB allowance;
they are not an eleventh canonical container. Verify during this run:

- PG150008;69Auth migrations; one pooler tenant/five metadata tables;74actual
  Business ledger rows; canonical UUID sessions; five AI tables/zero provider keys.
- DB/Kong/REST native health; Auth and Kong-routed Auth, strict Business ready,
  Admin, AI and Supavisor health200. No real provider call or public listener.
- Admin unauth401/docs404/openapi404, plus synthetic authorized create/reset/
  disable and denied-role workflow with durable SQL readback.
- The retained15session cases, at least five actual independent SQL session
  readbacks, one final revoked UUID session, and actual TLS1.2/1.3 probes.
  The historical fresh-cluster count17 denotes recovery proof fields, not rows.
- Four automatic cold-start jobs and five distinct import jobs succeed with
  persisted revisions/finished times/no errors. Independent SQL and API/provider
  project totals both50.00; protected ledger/role/ACL/RLS snapshots do not drift.
- Retention deletes exactly one old staging record with its audit, retaining
  the current record. AI two-worker persistence uses synthetic credentials only.

Use `costflow.ten-service.acceptance.v1`: runtime `admission`, canonical
`plan_sha256`, `run_id`, network metadata, the two snapshot cores, ten `proofs`,
`readback`, complete timed `resource_samples`, `elapsed_seconds`, zero
`production_calls`/`provider_calls` and `cleanup`. The tested model in the existing
test module describes the shape; it is explicitly not native evidence.
Each proof (`image_inventory`, `shipping_argv`, `intrinsic_deadlines`,
`schema_oracle`, `sql_readback`, `auth_tls_protocol`, `http_readback`,
`job_readback`, `retention_readback`, `cleanup_readback`) binds this run/job/source,
canonical plan digest and the corresponding private raw-record SHA. Never
populate these with old eight-service/Admin/fresh-cluster receipts.

Stop/remove only IDs/files/images listed in the reviewed owned manifest, with
identity rechecks and positive absence. Reap native helpers/clients, close
listeners, remove the owned internal network, then verify baseline inventory.
Keep preexisting PG/vendor/base images and workflow resources. Failed cleanup
fails the stage; no broad `prune`, unrelated cache deletion or retry to hide it.
Private evidence is read before its owned disposable removal; the checker can
read its final sanitized summary from a separate private record directory.

```bash
RECORD_SHA=$(sha256sum "$PRIVATE_DIR/acceptance.json" | cut -d ' ' -f 1)
python -B scripts/phase9_synthetic_api_rehearsal.py \
  --ten-service-check "$PRIVATE_DIR/acceptance.json" \
  --expected-record-sha256 "$RECORD_SHA" --expected-commit "$SOURCE_COMMIT" \
  --expected-tree "$SOURCE_TREE" --output "$PRIVATE_DIR/consistency.json"
```

Success means **record consistency**, not independently verified protocol truth.
The checker cannot establish that a supplied SHA was produced by a current
oracle; the integration owner must inspect/hash the actual private probe records
and confirm they used the ten recorded IDs. Its output therefore keeps
`ten_service_qualified=false`, `protocol_evidence_independently_verified=false`
and `production_recovery_qualified=false`. Only owner-reviewed current native
results can qualify this synthetic ten-service run. Raw SQL/env/config/private
evidence must not enter Git or CI artifacts; export only reviewed metadata/JUnit.

## Remaining integration boundary

### Explicit single execution entry

Use this entry only inside the integration owner's existing authorized
`postgres-linux` job, after serial image preparation and fresh private owner
cost/capacity evidence. It performs no pull/build and accepts no supplied
runtime receipts. Private input has exactly two keys: `admission` holding the
runtime admission, and `deadline_helpers` holding the two descriptors. Copy
the [incomplete execution input](ten-service.execution.template.json) privately.
Each descriptor is an existing private0600 regular single-link file with
`path`, `sha256`, and `bytes`, under protected owned parents. The accepted
public musl/BusyBox hashes are in `TEN_HELPERS`; copy already acquired bytes
privately without fetching a replacement. Set admission
`lifetime_proof.wrapper_sha256` to `smoke.digest(TEN_HELPERS)`. Actual detached
probes repeat the claimed lifetime fields during this execution.
The nonproduction runner must already have an owned protected parent
`/srv/costflow-staging`; the entry neither uses sudo nor creates grants.

The reviewed build invocation must explicitly set these labels on every local
application image; their values must match the supplied image metadata:

- `com.costflow.synthetic.source-commit`
- `com.costflow.synthetic.source-tree`
- `com.costflow.synthetic.source-archive-sha256`
- `com.costflow.synthetic.build-recipe-sha256`
- `com.costflow.synthetic.dependency-inventory-sha256`

Business/projection/retention share one ID and provenance. The executor checks
actual cached labels, size, ID, platform and absence of declared volumes.

```bash
INPUT_SHA=$(sha256sum "$PRIVATE_DIR/execution-input.json" | cut -d ' ' -f 1)
python -B scripts/phase9_synthetic_api_rehearsal.py \
  --ten-service-run "$PRIVATE_DIR/execution-input.json" --execute \
  --expected-record-sha256 "$INPUT_SHA" --expected-commit "$SOURCE_COMMIT" \
  --expected-tree "$SOURCE_TREE" --output "$PRIVATE_DIR/new-runtime-evidence"
```

The evidence directory must be new, outside Git and the disposable target,
with its protected private parent already present. Use the retained native
Python3.13.7 dependencies. Default invocation and checker modes stay inert.

The executor binds a separate runtime start within120s of admission and samples
actual root free bytes/effective cgroup memory every0.5s including cleanup.
Sampler failures or reserve breaches stop at the next bounded operation; the
retained600s alarm bounds work and cleanup has90s. It captures pre-mutation
Docker inventory, repeats143/137 expiry probes, starts ten constrained services
and takes two common-running snapshots at least5s apart, requiring unchanged
container IDs and StartedAt. PG uses105:106, hash-verified exact-image defaults
and bounded tmpfs; Supavisor uses1000:1000. Nonroot incompatibility fails rather
than escalating permissions.

Current oracles use those containers:69Auth migrations/74business ledger,
UUID sessions, pooler tenant/tables, AI schema/two worker processes, the retained
15Business/Admin/Auth protocol cases, real TOTP AAL2 admin create/reset/disable,
editor403 before disable, SQL session revocation, real projection worker
bootstrap/import jobs, source/leaf/publication revisions, provider/SQL50.00,
protected metadata equality and retention deletion/audit. TLS terminates at
owned loopback relays forwarding to the same physical Business/Admin IDs;
no duplicate native applications start. Synthetic signing/certificate material
stays private and is removed by the retained cleanup owner.

Every exception enters owned cleanup. Names are registered before Docker
create can ambiguously succeed; cleanup verifies labels/image/ID and removes
only owned resources, verifies process/port absence, individually removes
registered private files and requires exact baseline Docker inventory equality.
No prune or foreign cache/image removal exists. Exclusive private journals
preserve a bounded controller-loss cleanup handoff. Intrinsic expiry bounds
container processes; it does not itself remove stopped resources.

`receipt.json` binds current proof bytes, source, run/job, IDs and plan. Only this
executing entry can set `ten_service_qualified=true`, after protocol/SQL/worker
checks, two snapshots, reserve sampling, actual proof hashes and positive
cleanup. It exits0 only for `status=passed`; failed/uncertain cleanup exits1.
The offline checker still returns qualification false. This branch has focused
contract and owned local TLS relay evidence; its native ten-service run is
pending. The current cloud VFS daemon lacks exact PG and remains excluded.

The actual driver/free-space/cgroup/quota readback, unused included minutes,
final-source local builds, guarded Supabase fixture setup and current-run
oracles remain to execute in the integration owner's single authorized stage.
This delivery implements admission/inspection/consistency and explicit execution
using the retained lifecycle owner. A completed native ten-service acceptance
claim still requires its actual successful current-run receipt.

Production credentials/data, current image parity, consistent complete backup,
owner-selected encrypted offhost destination/retention, real recovery, deployment,
rollback and Lighthouse performance remain unqualified. Use the existing
[owner sequence](OWNER_RECOVERY_SETUP.md), [component recovery](RECOVERY_COMPONENTS.md)
and [staging definition](STAGING_RESOLUTION.md) without weakening their gates.
No new destination, grants, keys or storage were created. Ordinary local output
expires2026-10-12; committed sanitized evidence follows repository retention.

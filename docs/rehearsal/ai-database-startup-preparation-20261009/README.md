# AI + temporary PostgreSQL: accepted isolated component and preparation history

## Accepted results and exact source bindings — 2026-10-09

The final formal isolated Linux AI/PG entry passed at commit
`cda0fff0bbd49599e67908735289e5cf6cf708bf`, tree
`cdffda97b4050d3e28aa190c5d85f7673d4f0c38`, and its independent actual review
was accepted. A normal source-bound build produced the new AI image
`sha256:d589f6fd26257c653debeb68b238cc19b2928e48cea2979b05bee5d42653f5da`.
The exact fixed PG cache below was inspected and reused with zero pulls.
The input/import check retained 0.2CPU; the formal functional profile used
AI1CPU/PG1CPU and the original shipping two-worker command. No old a163 image
or diagnostic adapter substituted for this final source.

| Accepted component | Actual commit / tree | Scope |
| --- | --- | --- |
| Linux Business API, Admin and AI Gateway three-components entry | `190bb42ba0cfc4a46ab95ca20197cbb31746f349` / `6e6c8d6e5c3eb37cd4c8c5bd75cc74dca5a6dfc2` | Three components and cleanup passed; AI pins/pip/import only, no AI lifespan or PG in this run |
| Isolated Linux AI/PG functional entry | `cda0fff0bbd49599e67908735289e5cf6cf708bf` / `cdffda97b4050d3e28aa190c5d85f7673d4f0c38` | Both worker lifecycles, health/stability, original database/OOM and cleanup assertions passed |

One final execution took **65.44s** including the build/input entry (47.47s,
with a 36.35s normal build) and the **17.96s** formal functional entry including
cleanup. The observer saw both startup completions at **4.05/4.11s** relative
to its start. These are monotonic polling observations, not exact server event
timestamps. Both workers and their parent shut down normally and their identities
were gone. Five tables, six valid/ready indexes, ownership/role/schema grants,
zero provider-secret rows and zero sessions passed. There was no forced kill,
timeout, OOM, restart or capture truncation. Independent cleanup readback found
four containers, one internal network, temporary directories and 81 managed
host process groups absent. Original memory/no-swap, PID and time budgets,
shipping command and every lifecycle/database/cleanup assertion remained intact.

The two 0.2CPU failures and same-source 1CPU diagnostic comparison remain
immutable. They support the disposable test-resource correction, not a proven
unique ping-death cause or guaranteed CPU capacity.
The a163 diagnostic's qualification stays false. Only the final exact cda
isolated Linux report has `ai_database_live_acceptance=true`; complete cloud
chain, native, Windows, release and production recovery remain unaccepted.

The remote preparation integration branch `prep/cloud-chain-integration-20261009`
was subsequently fast-forwarded from 190 to cda without a test rerun. **This
documentation-only closeout creates a new commit/tree that was not actually
run.** Accepted reports and image labels remain bound to 190 or cda; this new
documentation commit does not inherit their execution identity.

The same Library file `libfile_a29ab91734448191bdc5411539e45d15`,
`CostFlow-cloud-component-entry-offline-20261009.zip`, version14 contains
`actual-entry-190/execute/components.json`,
`actual-ai-functional-cda0fff0/database/ai-database.json` and
`final-source-integration-cda0fff0/integration-receipt.json`, with all previous
members byte-preserved. No ZIP, credential or private config is copied into Git.
See the [current handoff and next-step boundaries](../../CLOUD_DEVELOPMENT_HANDOFF.md#当前已接受组件与冻结来源).
The new Recovery task reached an independently reviewed limited terminal result.
As found, its default cwd had no valid checkout, default Python was 3.12.14 and
all three dedicated paths were absent. Unmodified explicit Start passed once in
257.843s. The independent clean detached cda0fff0 checkout's nine dependency
files matched its runtime; candidate doctor plus three plan-only checks took
1.461513s in total, all with exit 0. The first candidate clone with no refs kept
its exit128 history; exact fetch succeeded in a new `-2` path. Those source
acquisition records are not a failed Start initialization retry. Migration
evidence Library ID: `libfile_a1c115afd7248191b481515b210949af`.
This limited result does not prove automatic Install/Start injection, saved-file
inheritance, actual service execution in that new environment or complete
migration acceptance, and does not inherit the original environment's actual
component qualification.
Publishing/running the retained full gate requires a scope and budget check;
real Windows, signing and recovery each have independent platform, owner and
input/oracle prerequisites. This document update rebuilds no image and reruns
no accepted component.

## Initial preparation history

This additional component option was initially prepared from commit
`190bb42ba0cfc4a46ab95ca20197cbb31746f349`, tree
`6e6c8d6e5c3eb37cd4c8c5bd75cc74dca5a6dfc2`, on
`prep/ai-database-startup-20261009`. That initial phase had **offline verification
only**. The earlier three-component success retained its original source identity;
it did not qualify a later AI/database source. Review, failures, the diagnostic
comparison and the final source-bound real run followed separately as recorded
above and below. Historical receipts retain their original status.

The fixed Start protocol found all three dedicated paths absent, performed its
one authorized installation, and passed with exit 0, helper `status: passed`,
doctor success, Python 3.13.7 and 113 active locked requirements. The result is
`initialized_in_task`; platform Install/Start injection, filesystem inheritance
and reusable environment publication remain unverified. The bootstrap checkout,
helper and venv were preserved; this work uses an independent source copy.
Neither workspace nor source checkout had `.agents/skills` files. Repository
`AGENTS.md` was read; secrets and session directories were not inspected.

## Entry and boundaries

```text
python scripts/cloud_dev.py verify-components --mode ai-database \
  --expected-commit <reviewed full commit> --expected-tree <reviewed full tree>
```

The default reads local source/locks and prints a plan, with
`source.verified=false`; it creates no output, subprocess, container or network.
Execution additionally requires `--execute --output <fresh external directory>
--ai-image-id sha256:<exact cached AI image ID>`. These flags are execution
controls, not a grant of operational approval. **No execute command was run in
the initial preparation phase.** At that checkpoint no Docker pull/build/run,
network/container creation,
Actions dispatch, production/database access, trust/host/firewall/IAM change or
provider call took place.

The original default `three-components` mode, `network=none` guard and Uvicorn
0.34.0 single-worker TERM `-15` / INT `0` rules stay intact. The ten-service GHA
entry and runner-identity checks are unchanged; this component option supplies
no GitHub identity and confers no native71, Windows, restore or release
qualification. New tests join `LINUX_OWNER_MODULES` before Windows imports;
there is no new Windows skip or change to historical optional/native nodes.

## Runtime contract of the accepted functional profile

- Reuse `ComponentRun`'s bounded command capture, clean Docker clients, tracked
  Git archive and exact private-file cleanup. Reuse `OwnedStack.create_network`,
  PostgreSQL creation, ownership checks and cleanup. This mode disables discovery
  of build remnants: only registered resources can be removed. Known container
  IDs replace names after readback; unknown labels/images are refused. Images
  remain cache, not deployment artifacts.
- PostgreSQL uses exactly
  `registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb`,
  amd64 ID `sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d`,
  server version `150008`. The source's reviewed `full-manifest.json` must match.
  Docker is asked to inspect the full reference; the fixed image ID binds bytes,
  without assuming Docker's optional RepoDigests alias spelling.
- AI cache identity requires exact commit/tree/archive labels, Linux amd64,
  shipping WORKDIR/entrypoint/CMD, exact image environment and explicit image
  ID. The payload verifies every archived application/dependency input byte,
  marker-aware active pins, installed Uvicorn 0.32.1 and `pip check`, then uses
  the verified `/app` import. Existing `__pycache__` cannot be read via the
  separate temporary cache prefix. Missing/mismatched cache fails; no fallback
  pull, rebuild, mutable tag or historical image shortcut exists. A future
  candidate image must match the candidate's own commit/tree/archive identity.
  The complete 16-field environment comes from the pinned public OCI base,
  shipping Dockerfile and maintained builder. The six fixed PIP fields require
  exact values and unique keys; other PIP/proxy/provider fields are refused.
  The new fixture is an offline expansion of those bytes, not an accepted image.
- A random ownership label and `--internal` network connect only this run's
  disposable PostgreSQL and AI observer. No published port, host network or
  relay is used. PostgreSQL keeps the helper's UID 999, read-only root,
  cap-drop/no-new-privileges and tmpfs PGDATA/socket mechanisms. AI uses UID
  1000, read-only root, cap-drop/no-new-privileges, bounded tmpfs and an outer
  timeout around the observer. The observer starts the **unchanged** shipping
  `uvicorn ai_gateway.app:app --host 0.0.0.0 --port 8080 --workers 2` command.
- Passwords are freshly generated only during explicit execution. Owned 0600
  environment files are deleted during cleanup; password values never enter
  command arguments, reports or Library. Public SQL travels through `docker
  exec` and local psql. PG15 psql reads the role password using `\getenv`;
  the admin password enters psql through its environment. The temporary seed
  session disables statement/error-context logging before substitution and
  discards raw client streams, exporting only a fixed failure code. The
  reviewed `admin_service/ai_gateway_role.sql` is reused
  unchanged after creating the temporary login. It retains NOINHERIT,
  schema grants, public revocation and `search_path=ai_gateway`.
- Readiness uses in-container TCP `pg_isready -h 127.0.0.1 -t 1`, then queries
  the actual target database name and exact server version before seeding.
  The entrypoint's temporary socket-only init server cannot admit this sequence.
- All application tables must initially be absent. No application DDL is seeded.
  Two real AI lifespans must run `store.init()` and its advisory-lock DDL.
  `/ai/health` must return HTTP 200 and exact boolean `ok=true`; two workers
  must keep the same PID/start-time/parent/group identities across a stable
  interval. Terminal checks require five `ai_gw`-owned tables, six ready/valid
  owned indexes, no provider-secret rows and zero `ai_gw` sessions, read through
  `docker exec` in PostgreSQL. Provider credentials are empty and no AI endpoint
  that calls providers is used.
- Uvicorn **0.32.1 multiprocess** supervisor TERM must return `0`, with both
  workers' complete startup/shutdown/finished-process logs and identities gone,
  parent startup/stop, complete bounded capture, no additional worker starts,
  error, timeout, forced kill, OOM, restart or residual process group. The
  supervisor return code alone cannot pass. PostgreSQL must still be running
  without OOM/restart; all owned resources must then disappear. Failed lifecycle
  observations are retained even when followed by a coded payload error.
- Conservative test boundaries: PostgreSQL 768MiB/1CPU (matching the helper), AI
  384MiB/1CPU in the accepted cda functional profile; the initial 0.2CPU functional
  attempts failed, and network-none input-only checks still use 0.2CPU. Total
  240 seconds with 60 reserved for cleanup, observed visible
  memory headroom at least 2432MiB and Docker disk reserve 8GiB. The memory
  snapshot takes the minimum of host MemAvailable, Docker MemTotal and all
  visible finite cgroup (memory.max - memory.current) bounds. Missing/malformed
  controls fail; at least one readable finite visible cgroup budget is required.
  An explicit `max` is recorded as declared unlimited, but an all-`max` view
  fails with `ai_database_visible_finite_memory_budget_missing`, regardless of
  host/Docker values. Hidden ancestors remain unknown; this is
  **observed visible headroom**, not full effective or guaranteed capacity.
  These are proposed boundaries, **not measured minimums**. The later read-only
  snapshot below does not qualify cache availability or a real startup.
  CPU quota, cpuset and affinity are diagnostic upper bounds; CPU capacity is
  unknown even with complete ancestry. Hidden ancestors are recorded without
  granting any change to the existing native hierarchy gate. There is no new
  1.2 CPU admission minimum. Both containers must match their Docker limits and
  actual cgroup v2 CPU/memory/swap controls. The same deadline fails on a slow
  run; no delayed retry is added.

## Historical preparation verification and evidence

See [validation.json](validation.json), [final-candidate.xml](final-candidate.xml)
and [startup.txt](startup.txt). Source hashes bind the tested implementation;
the published commit/tree are read back separately to avoid a self-reference.
These original receipts are frozen to preparation commit
`3563a11ca6a3d5880599c337dc5b98b1eec2a9f4`, tree
`b1a4f7e0791db2a39ff78346cc11e6758159a6c0`; they do not bind the later fixes.
That retained gate returned 0: **346 passed, 1 existing Windows
DPAPI skip**, including **58/58 new-mode nodes**. Ruff, compilation/import,
plan-only CLI and the 113 active dependency pins passed. Eighteen JUnit
`record_property`/xunit2 compatibility warnings are retained. The first run's
46 passes and one corrected test-assertion failure are retained in the Library
bundle; no failed evidence is rewritten. Final `/proc` readback confirms all ten
original identities from the six real process regressions are gone.
SQL/HTTP samples and Docker boundary substitutions test actual parsers and
control flow, including original OwnedStack PostgreSQL argv and exact cleanup
after AI failure. They are explicitly **not real PostgreSQL or Docker evidence**.

The six real process regressions comprise four existing Uvicorn 0.34.0
single-worker paths and two ordinary Python synthetic two-worker supervisors
(normal and hanging parent). Synthetic observations have no claimed Uvicorn
version. Normal/forced cleanup, full group disappearance, application byte/pin
refusals, missing cache/memory, role/catalog/health failures, cancellation,
source drift, foreign-object refusal and partial terminal rejection are covered.
At this initial checkpoint, real AI 0.32.1 lifespans, PostgreSQL advisory-lock
DDL, permissions, live schema, connections, container OOM/state and resource
cleanup remained unaccepted. The later accepted real result is separately bound
to exact cda source/image above; these historical offline receipts are not relabeled.

The narrow review correction is recorded in
[review-fixes-validation.json](review-fixes-validation.json) and
[review-fixes.xml](review-fixes.xml): **70 passed, 42 deselected, no skip**.
Those receipts remain frozen to `71937a02f9947869786b63d1d3242fdc640ec786`,
tree `cfa2a698cf63fe0803bfb9951463263ce8f53d36`.
It corrects the complete builder environment, formal TCP readiness and inner
psql argv/failure handling. CPU observations remain diagnostic; actual container
limit parsing is tested with controlled samples. Real managed subprocesses
execute the actual inner shell with controlled pg_isready/psql utilities,
including socket-ready/TCP-not-ready and password-bearing error suppression.
Every managed child was reaped with complete cleanup. These utilities do not
constitute PostgreSQL acceptance. OwnedStack's lazy private directory behavior
was already correct and is unchanged; the review found a potential argv issue,
not an observed production credential disclosure. The 346-item gate was not
rerun or relabeled. The old 190 image identity remains refused for a new source.

The subsequent memory correction removes only this new mode's inappropriate
dependency on the strict production recovery admission. The actual as-found
`71937a02` call rejected the executor's `/..` view before image/network work:
[memory-as-found-71937a02.json](memory-as-found-71937a02.json).
The original recovery/native modules remain unchanged. The CPU diagnostic's
existing visible-path reader is shared with the new memory snapshot, which
records every visible layer's limit and usage and keeps the 2432MiB threshold.
Its controlled-file regressions cover format, missing values, insufficient
headroom and leaf/parent/root bounds; the orchestration tests no longer replace
the whole memory helper. See
[memory-snapshot-validation.json](memory-snapshot-validation.json) and
[memory-fixes.xml](memory-fixes.xml): **52 passed, 89 deselected, no skip**.

[memory-actual-readonly.json](memory-actual-readonly.json) binds the actual new
path to its source hash. One read-only Docker info operation supplied its real
MemTotal; unmodified proc/cgroup reads observed 15187836928 bytes of visible
headroom against 2550136832 required bytes. The hidden ancestry stays unknown,
with hierarchy_complete=false and guaranteed=false. The info process was reaped
and its private client files removed. No Docker resource or database was created.
An earlier probe mistakenly allocated only the cleanup-reserved budget and
started no child; its failure record is retained in the Library bundle. The
corrected probe uses the unchanged 240/60-second entry budget. No functional
test timeout was delayed or retried.

The memory snapshot receipts above remain frozen to
`ebe7724b08e1d974f43bb12ce29bdd4df4e8bfb8`, tree
`35ddc0677fbd1726dc25a3c275fa69fe289d050a`. A subsequent narrow correction
requires at least one finite visible cgroup budget; host/Docker values cannot
admit an all-`max` view. Positive cases cover a finite root, parent or leaf
alongside declared-`max` layers. See
[finite-memory-budget-validation.json](finite-memory-budget-validation.json)
and [finite-memory-budget.xml](finite-memory-budget.xml):
**31 passed, 112 deselected, no skip**. No Docker operation or actual snapshot
was rerun for this correction; the original finite 16GiB sample stays bound to
its original source. Recovery/native gates and runtime limits remain unchanged.

Ruff, compilation/import, plan-only CLI and relevant retained contracts are the
preparation gate. The complete product/real PostgreSQL/native gate was outside
that historical offline task and was not run. No `costflow/` code changed, so
generated symbol/architecture documentation was not regenerated. This operating
document records the new option without rewriting historical receipts. Ordinary
test/private outputs retain the repository's seven-day lifecycle; only selected
non-secret receipts and source are published.

## Historical diagnostic candidate and failed 0.2CPU attempts

The diagnostic candidate based on `ee3960ebe34dc29d718e8438c74f905b2f104378`
adds `costflow.ai_observer_diagnostics.v1` to the existing lifecycle observation.
It records a fixed first-error category and relative observation time, normalized
lifecycle events and numeric PIDs, the relative TERM time, and before/after
integer fields from `cpu.stat`, `memory.events` and `pids.events`. Each counter
file is read at most 4097 bytes; unavailable or oversized data grants no
capacity. The existing container inspection supplies only running, exit code,
OOM and restart fields, saved before the original terminal assertion.

Server text stays inside the existing bounded temporary capture. Diagnostics
scan at most 512 lines and retain at most 64 events, eight fixed exception
classes and 32 frames. Frames contain only an exact known package module and a
numeric line. Messages, source lines, arbitrary paths/classes, environment,
DSNs and passwords are never emitted; unidentified triggers retain `unknown`
and a SHA-256. Truncation is explicit. Event times indicate the observer's first
poll that saw a complete event, not the server's own emission time. Interleaved
startup/shutdown messages without PIDs are not assigned to a worker. Counter
changes are observations, not a causal explanation or admission gate.

At this diagnostic-preparation stage, the original lifecycle parser, shutdown
verdict, HTTP probe ordering, shipping two-worker command, 0.2CPU quota, timeouts
and cleanup gates remained unchanged.
Offline regressions use real controlled subprocesses plus the pinned Uvicorn
0.32.1 logger templates and hostile fake-secret samples. The template sample is
not the unrecoverable 544-byte capture from the failed source-bound attempt.
That original attempt's capture was not recoverable and its cause was not
established: one observed worker
start is not an excess-worker failure, an unissued HTTP probe is not an HTTP
failure, and unformed worker identities do not establish a leak.

This candidate initially performed no image build or container execution.
After review, a normally built a163 image was used in one actual 0.2CPU attempt,
which failed at an observed worker-death trigger. A separate single-variable
1CPU diagnostic on that same a163 cache passed with all qualification fields
false. Both real failures, diagnostic evidence and original unrecoverable
capture classification remain preserved; they do not establish unique ping
causality. The old ee3960eb/a163 images remain bound to their own sources and
cannot be relabeled. The exact pinned PostgreSQL cache can be reused only after
its checks. The subsequent accepted formal cda run used its own newly built
image. Controlled-process regressions themselves provide no Windows or real
PostgreSQL acceptance.

## Functional resource correction and final-source result

The subsequent functional-resource preparation based on
`a1636d66dc40eee52a03b4b4281f9770c29747c8` sets this mode's AI CPU cap to
`AI_CPUS = 1`. Plan reporting, Docker creation, inspected NanoCpus and both
container/host quota readbacks derive their functional target from that one
constant. PostgreSQL stays at 1CPU; the two container caps total 2CPU, with no
capacity guarantee. The existing `ai-inputs` network-none check retains 0.2CPU
through its explicit input-only parser branch. Three-components, original native,
recovery and ten-service resource policies remain unchanged.

The correction follows the separately archived single-variable comparison on
the same exact a163 AI/PG cache: 0.2CPU failed at a child-death trigger, while
1CPU completed both worker lifecycles, health/stability and the original database
terminal checks. That comparison used a hash-bound external diagnostic copy;
every qualification field remained false. Both 0.2CPU failures and the 1CPU
diagnostic are immutable historical evidence with their original source bindings.
The comparison establishes configuration sensitivity, not unique ping-timeout
causality or guaranteed CPU capacity.

Only this disposable functional profile changes. Two workers, shipping command,
memory/swap/PID limits, internal network, time budgets, cleanup ownership and
every success assertion stay intact. The input-only branch cannot admit 1CPU,
and the functional default cannot admit 0.2CPU. The cda resource-preparation phase
ran focused offline checks and the three plan-only modes. Independent review
then authorized the one normal new-image build/input check and formal AI/PG
execution accepted at exact cda commit/tree above. Its subsequent actual review
accepted only that isolated Linux component. The cached a163 image was not
relabeled or used for cda. This documentation closeout only reconciles status
and links, keeps all historical receipts and does not rebuild/retest or change
production, workflow or trust. After remote document readback, the separately
authorized ordinary fast-forward of the preparation integration ref is allowed
only if its remote head is still exact cda0fff0; otherwise it must stop. Such a
ref move does not qualify this new documentation commit or broaden the accepted
190/cda component scope.

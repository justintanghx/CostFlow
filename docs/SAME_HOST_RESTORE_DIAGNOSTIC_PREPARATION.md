# Bounded same-host database diagnostic preparation

The retained `scripts/phase9_local_dump_restore.py` now has an explicitly selected
`--same-host-diagnostic` path. Existing formal application/staging restore flags
and deployment resource floors are unchanged. This candidate is **not qualified
for a real backup or the ten-container production stack**. Current TAT command
`cmd-580w5nc8` is the read-only precheck; it cannot run this restore.

The [deferred owner packet](rehearsal/daily-diagnostic-owner-update-proposal-20261003/README.md)
reuses that command ID with a Content-only update in one future owner window.
It supersedes the archived new-command suggestion and requests no action now.
The consumed old ledger remains terminal; the existing caller will reject the
new body until its exact version/output/ledger binding is reviewed.

[Budget template](same_host_diagnostic_budget.template.json) leaves every
unmeasured size, identity, reserve and acceptance reference unresolved. Plan
mode makes no Docker calls. Apply requires a fresh, SHA-bound successful
precheck, independently verified private decoded PGDMP file and compressed-source
binding, current cached immutable image/ID, an accepted complete peak budget,
isolated image-startup qualification, and controller-loss cleanup qualification.
References are operator attestations, not proof manufactured by this script.
Independent integration review reproduced root-only budget admission despite
a different filesystem for Docker storage or the private decoded output. Apply
now binds `/`, the private state directory and (for DB work) `/var/lib/docker`
to the same measured root filesystem, rejects symlink/unsafe directory targets,
and rechecks directory identities during child execution. A separate filesystem
requires its own measured budget and cannot use this root-only route. The two
synthetic regressions fail before the repair and reject before mutation afterward.
Archived native source-worker receipts remain tied to their original helper;
this integration repair has no new real PostgreSQL or host qualification.
This candidate now implements a separately admitted `--same-host-decode` stage
and an intrinsic image-local expiration wrapper. Their synthetic qualification
does not qualify the vendor PostgreSQL startup or its real archive. The existing vendor image could not be acquired here after its
one public pull failed backing-store capacity; no retry/prune followed.

The candidate reuses the existing image, creation, role, database, pg_restore
and ownership-cleanup helpers. It creates one disposable database/container,
preserves archive ownership/ACL, injects no missing roles and records only
aggregate version/role/schema/table/row/extension counts. Missing roles are a
visible constant failure; these counts are not a source oracle. Complete DB
scope, globals, config/key files, attachments and image coverage still require
the retained recovery coverage manifest and independent source comparisons.

Isolation uses the local literal Docker socket and a newly created private empty
Docker config, `--pull never`, network none, no ports, read-only rootfs, no shared
production mounts/namespaces,1CPU,512–1024MiB memory with swap disabled,256PIDs,
no Docker logs and hard-sized tmpfs for PGDATA,run,tmp and custom config. The
runtime guard checks identities, limits, effective network/mounts/PGDATA and
declared image volumes before any restore. PGDATA/tmpfs usage counts against
the memory cap; exceeding the cap can fail the diagnostic. It does not prove
that a large real archive fits. [Docker tmpfs documentation](https://docs.docker.com/engine/storage/tmpfs/)
describes memory accounting and swap behavior; this mode checks equal memory
and memory-swap limits before DB work.

Fresh disk/memory/swap reserves are checked before mutation and while each real
Docker client runs. The client has a wall timeout and64KiB hard limit per private
temporary stdout/stderr file; no private error text is emitted. A fixed private
flock and fsynced, exclusive per-budget reservation prevent simultaneous/repeated
trials with the same budget. Any unknown creation result is read back only by
this run's exact name/image/run/hash; only verified owned IDs may be removed.
Cleanup runs after deadline/reserve failures and rechecks identity. Unknown or
failed cleanup remains visibly blocked. Loss of the controlling process is
bounded by the image's existing `/usr/bin/timeout`: it sends TERM at the accepted
deadline and KILL after 5 seconds. The original image Entrypoint+Cmd is read from
the pinned cached image, bounded, SHA-bound to the accepted budget and checked
again in effective container config. No operator-supplied startup command is
appended. Native Ubuntu evidence shows the detached container stops after its
creation client exits even when the synthetic child ignores TERM. The exact
vendor image must still qualify that binary, original startup and mounts under
the caps. Stopped metadata and the private decoded file still require exact owned
cleanup after controller loss; its qualification reference remains mandatory.
No label or finally block is treated as sufficient proof.

The retained helper now also offers `--same-host-cleanup` for one unfinished,
root-private reserved attempt. It binds the exact budget hash, run/name/image/dump
labels and CID, rechecks identity, then removes only that container. Optional
decoded-file removal requires its reserved safe basename, private mode, link
count, byte count and full FD/path/hash identity. Completed or changed attempts
remain blocked. This route does not bypass identity when resource admission has
expired and performs no label-wide deletion. Its new flight marker is private,
fsynced and emitted only after actual container resource/isolation verification.

Static inspection of the actual pinned public Supabase image found that its
required custom configs and extension scripts were hidden by the private tmpfs.
The candidate now binds only exact hash-verified public defaults read-only into
that tmpfs and gives its private writable directory to the image's UID105/GID106.
No installed production config or key is copied. The
[disabled standard-runner proposal](rehearsal/same-host-recovery-ci-proposal-20261003/README.md)
is designed to qualify the actual image, bounded decode, restored source oracle
and killed controller cleanup with synthetic data. The first two native attempts
below qualify source startup only; the third qualifies the synthetic target
restore and controller-loss path. The production archive remains open.

The first [native attempt](rehearsal/same-host-native-attempt-20261003/README.md)
subsequently qualified the actual pinned vendor source startup, 37 synthetic
rows and isolation, then stopped before bounded decode confirmation. That attempt
did not qualify target restore or controller loss. The
[disabled diagnostic repair](rehearsal/same-host-native-diagnostics-repair-20261003/README.md)
retains bounded synthetic stage/tool/exit/exception/errno and safe allowlisted
stderr evidence, plus private precheck/helper summaries. Default production
stderr suppression and all resource, identity and restore assertions remain.
No second native run is authorized or executed by that preparation.

The parent then approved one exact-source
[diagnostic attempt](rehearsal/same-host-native-diagnostic-attempt-20261003/README.md).
Its real pg_dump and zstd compression completed, but the retained daily parent
walk rejected the runner's existing `/opt` mode0777 before source selection.
This failure is precisely located; the full parent-chain guard remains intact.
Owned container absence passed. That attempt did not qualify bounded decode,
target restore or controller loss. No permission repair or automatic rerun followed.

The [synthetic path repair](rehearsal/same-host-synthetic-path-repair-20261003/README.md)
measures safe existing `/srv` or `/var/lib` ancestors and binds a new per-run0700
fixture directory only within the test process and its real retained controller.
Production fixed paths and guards remain unchanged. Root path/selection checks
and local real zstd decoding passed separately in its frozen preparation.

The parent-approved [native path attempt](rehearsal/same-host-native-path-attempt-20261003/README.md)
then passed real bounded decode, target PostgreSQL150008 restore with37 rows,
exact source/target content-owner-ACL-RLS-policy-sequence-extension oracle,
controller SIGKILL/intrinsic non-OOM expiry, retained loss cleanup and final
exact-owned absence. Its actual root-owned0755 `/srv` ancestor and new0700
fixture directories were bound to the root filesystem. Production fixed paths,
archive coverage, ten-container recovery and rollout remain unqualified.
The one-attempt activation is consumed; preparation defaults remain disabled.

The [decode budget](same_host_decode_budget.template.json) is independently
admitted before decompression. It requires a fresh SHA-bound successful daily
diagnostic, exact source basename/hash/bytes, measured existing `/usr/bin/zstd`
identity, an accepted maximum decoded size through 4 GiB, timeout through 180 seconds,
and positive production memory/root reserves plus a measured swap floor. New disk
peak includes the full decoded upper bound plus 4 MiB. No compressed-to-decoded
multiplier is guessed. This stage creates no database/container. The child streams
from a held source FD to one new 0600 file in the fixed private state directory,
with 256 MiB address-space,128 MiB decoder-window,CPU/time and hard file-size limits.
Capacity and complete source FD/path/selection identities are checked before,
during and after decode. The shared lock excludes simultaneous decode/restore;
an exclusive fsynced per-budget reservation forbids replay. Errors emit constant
codes, suppress zstd stderr and remove only the verified new partial. A successful
result binds compressed/decoded hashes and bytes, checks the PGDMP prefix and stays
private. It does not prove pg_restore readability or coverage.

Future installation is limited to the reviewed existing helpers and stdlib
dependencies in a root-owned helper package, plus a root-private
`/var/lib/costflow-ops/same-host-recovery` state directory. No installation has
occurred here. UTC aliases in the retained restore/binding modules were made
compatible with existing server Python3.10; saved Python3.13.7 is unchanged.
The exact host wrapper/package must still be qualified and bound after actual
precheck, decoder, image and budget facts are accepted. No generic root runner
or live restore command has been granted.

Focused checks exercise budget rejection/staleness, root-free values below the
deployment floor, network/identity mismatch, creation timeout/malformed ID,
missing-role privacy, cleanup failure, per-budget duplicate submission, unsafe
decision files, and real local subprocess output/time limits. Fake Docker tests
map their synthetic UID namespace to root while preserving real file modes,
links, inodes and timestamps; they do not qualify native root or PostgreSQL.
The original restore, deployment gate and coverage tests also remain applicable.
No production data, migration, deployment, rollback or transfer has taken place
in this workstream. The three explicitly approved synthetic CI attempts are bound
by the immutable evidence above.


## Component receipt delivery preparation (2026-10-04)

The [component attempt](rehearsal/components-template0-native-attempt-20261004/README.md)
returned success from native execution but failed receipt validation on
`source_template0_baseline`; its upload condition also required validator success,
so no receipt artifact was retained. The lost native catalog/TOC/cleanup values
remain unavailable. The [delivery repair](rehearsal/components-delivery-repair-20261004/README.md)
keeps the validator strict and its job failure visible. Preservation and upload
both use `always()`. Preservation copies only the fixed original synthetic
`receipt.json` (at most64KiB) plus a4KiB delivery summary into new0700 staging,
using bound no-link directory/file identities and0600 files. Failed validation
keeps byte-exact diagnostics and `native_components_qualified=false`. Missing
source yields the summary alone; oversized source yields a marked64KiB prefix.
Upload receives two exact paths only after successful preservation, so stale or
unsafe staging supplies no upload target. No SQL dumps or neighboring files are
included. The128KiB/one-day reservation and fixed image/resource gates remain.

Qualification additionally requires accepted raw receipt bytes, matching frozen
source/tree, passed native status and success of both actual workflow steps.
Consumers must recompute captured size/SHA and revalidate raw bytes against
independently supplied source/tree and step outcomes. Local CLI/workflow-shell/ZIP
replays are offline delivery evidence, using retained PG17 surrogate observations
and explicit producer-contract fixtures. They do not recover the lost PG15
receipt or qualify native image/ten-service recovery. `always()` attempts delivery
after step failure; job timeout/VM loss or unsafe staging can still prevent it.
The workflow remains disabled with blank authorization fields. Its current
[preflight correction](rehearsal/components-delivery-fresh-ref-preflight-20261004/README.md)
binds the trigger, job and native guard to the unused delivery ref; the prior
3d10 source still expected the consumed template0 ref and rejects a fresh event.
The correction changed the exact frozen source identity and required parent
rebinding to the published source/tree and fresh single-run authorization;
historical refs, sources and ledgers cannot be reused. The repair itself granted
no CI or production authority.

The parent explicitly rebound the unconsumed reservation to917d4520/tree48df02da
and the fresh delivery ref. The [actual native delivery attempt](rehearsal/components-delivery-native-attempt-20261004/README.md)
then passed qualification, strict validation, preservation and upload in139seconds,
attempt1. Artifact11302037026 was downloaded: the5,742byte ZIP digest matches
both API and upload log, and its55,149byte original receipt plus542byte delivery
summary match recomputed hashes. Independent raw validation and externally bound
source/tree/actual step outcomes accept native synthetic components and passing
artifact delivery. All three cases, eight checks and owned-container cleanup
passed; actual catalog/three TOC summaries and88 SQL events are now available
for this run. Older lost receipt values remain unavailable. Failure-rejection
delivery still has the retained offline evidence; this native validator passed.
VM/private-file teardown was not observed. The consumed activation ref remains
intact and the preparation workflow stays disabled. Production coverage, real
data, host fit, offhost custody, ten-service startup, migrations/deployment and
rollback remain separate owner-bound operations; none occurred here.

### Previous development integration readback

The historical preparation/failure statements above retain their original scope.
The latest passed synthetic run `37146137477` attempt1 used source
`900b738bbbf5b6d82a6e36a118c9b94ca3b59739`, tree
`323d04356f4164050a25a61c1525974a0f913097`. This integration selects archive
`fcffc73a126fc8a9037667760a285b2a46990e25`, tree
`9f26f13f64d553cb65df6dcb2b8710355fd3fd2b`; the retained restore helper,
native harness, synthetic-only path adapter and disabled workflow match the
qualified source byte for byte. That helper includes the earlier integration
root-storage budget repair. Recovery reviewed the activation's workflow-only
diff but excluded its ancestry and performed no native rerun or host call.
Only an offline test's private directory was made workspace-relative.

The [deferred Content-only packet](rehearsal/daily-diagnostic-owner-update-proposal-20261003/README.md)
has not been applied or invoked on the host. `cmd-580w5nc8` remains consumed,
and its old caller rejects the proposed new body. Historical proposal approvals
and activation instructions do not authorize another run. Production fixed paths,
real archive coverage and ten-container acceptance remain open.

## Offline serial batch implementation — 2026-10-06

The existing `phase9_local_dump_restore.py --same-host-batch` now connects the
retained local observer, bounded decoder, component restore and exact cleanup.
See the [owner policy and remaining execution barriers](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#offline-supervised-helper-preparation).
Plan validates definitions only; it opens no capture source, Docker client or
cgroup and does not admit restore. A future fixed private launcher must use
Python `-I -B -S`, an existing independently accepted unused operation and the exact
reviewed source package. Its fixed future layout is private
`state/helper-source/scripts/<five files>` with `state/batch-<sha>` as a sibling
output: private output must stay outside the helper's computed source root.
The unchanged17 public vendor-default files (57,645bytes) are separate read-only
inputs under `state/image-defaults`, private0700 directories and0644 files.
The five helper sources plus those public inputs total418,277bytes before
packaging, below1MiB. No live production configuration is substituted. Native
image checks run before decoding and repeat before target creation; missing or
changed public defaults block. No launcher, TAT update, activation or execution
is published by this implementation.

Its private canonical JSON record has schema `costflow.same_host_recovery_batch.v1`
and exactly these fields:

- `schema`, `instance_id`, `accepted_decision_reference`.
- `decode_budget`: retained decode definition without `precheck_sha256`;
  compressed source identity/bytes, decoder SHA and maximum decoded bytes are
  independently known before execution. No compression multiplier is guessed.
- `restore_budget`: retained component budget without `precheck_sha256`;
  it includes independently expected decoded SHA/bytes, current immutable image
  ID/digest/startup binding, fixed resource profile and qualification references.
- `components` and `oracle_projection`: private `{path,sha256,bytes}` descriptors,
  limited to512KiB and16KiB respectively.
- `capture_artifacts`: exactly globals/files/configuration/attachments/image
  inventory/business oracle descriptors, each <=16MiB, already resident privately.
- `expected_capture_sha256`, `expected_database_names`: independently supplied
  capture digest and exact discovered database set (2..16, including `postgres`
  and `_supabase`). These cannot come from the restored target.
- `docker_metadata_peak_bytes` and `docker_metadata_qualification_reference`:
  independent evidence of a measured existing-daemon peak<=128MiB; a declaration
  is checked for bounds, not independently authenticated by the batch.

Canonical bytes are sorted compact JSON followed by one newline. The accepted
packet SHA binds the new private `batch-<sha>` directory and helper cgroup; an
existing directory/reservation is never adopted or reset. The fresh daily report
SHA derives both phase budgets. The original component plan may change only the
primary `postgres.dump.path` to this newly decoded private file. All derived SHA
values are checked privately; cleanup reconciles them against the original
packet before selecting any target. Inputs, SQL, expected output and raw client
streams stay private. The batch result is a closed <=8KiB safe projection of
phase/status, bounded policy, oracle counts/hashes and owned cleanup. It never
contains database rows, raw globals, SQL, target output, credentials or DSNs.

Before decode, the existing component-plan validator checks schema, reviewed
SQL, archives/file inventory, image identity, combined PGDATA/file tmpfs bounds,
coverage and every resident non-primary database dump. Only the primary file is
deferred until the retained decoder binds its actual PGDMP bytes/hash. The new
`validate_recovery_oracle_bindings` interface then binds all six component and
all database SHA/bytes plus each planned SQL/expected-output/source triple to a
bounded independently captured source projection. `recovery_capture_sha256`
hashes the existing capture object for either capture mode. The projection has
`origin=source`, `independently_captured=true`, source fingerprint/capture SHA,
globals `{source_globals_sha256,sql_sha256,expected_stdout_sha256,source_sha256}`,
and exact database mappings `{dump_sha256,sql_sha256,expected_stdout_sha256,source_sha256}`.
Neither matching declarations nor hash equalities prove capture authenticity,
complete discovery, true writer fences, destination custody or the provenance
of the supplied expected projection. Missing/mismatched evidence blocks; a
maintenance window declaration alone cannot substitute for independent oracles.

One absolute deadline starts at batch-function entry: work<=810seconds, final
cleanup<=90seconds, total<=900seconds. The detached watcher owns the same deadline
and host-wide flock after controller loss. Source preflight, daily observation,
decode and restore share this lifetime; the watcher kills only its owned worker
subtree and reconciles the literal attempt. Final waiting uses only the remaining
absolute cleanup window. This does not implement the external TAT carrier,
startup/polling/settings restoration or delivery; they need their own reviewed
900second lifetime and native proof. Uninterruptible kernel I/O/receiver loss can
leave cleanup unconfirmed. A kill between decoded creation and durable inode
binding preserves the uncertain file and blocks; no name-only deletion is allowed.

The implementation has native per-file ceilings and a closed monitored private
write set, including directory allocations and at most three anonymous spools.
It rejects changed inode/link/mode, extra entries, wrong phase digest and lost
container reservation. It does not enforce an aggregate root filesystem quota
or the external Docker daemon's metadata peak. Physical helper/PG limits, Linux
pre-entry page accounting, actual Go CLI startup, combined PGDATA and daemon
peaks, fresh resource recovery and carrier output remain unmeasured on the host.

The final Python3.13.7 scoped run passed **780 tests**, with **6 native Compose
checks skipped**. It includes retained local/application restore, daily/resource
observation, recovery coverage and rebuild-reference contracts. Batch tests use
real local zstd, Python exec/RLIMITs and owned fork/EOF/SIGKILL, with injected
Docker/host facts and simulated cgroup/AS controls. They verify source-oracle
mismatch stops before decode/target, exact resource boundaries, canonical and
derived-budget rejection, bounded disk paths, foreign-file preservation,
deadline/control-drift loss cleanup and watchdog flock continuity. An isolated
five-file `-I -B -S` package plan verifies stdlib namespace import/no bytecode output;
real vendor-default readback verifies the private parent layout. The launcher
ignores an injected foreign `scripts` package on PYTHONPATH with `-I` and avoids
site-package/.pth loading with `-S`; these flags are separately required future
carrier provenance, not inferred from the mutable in-process bytecode setting. Independent
final review passed59 selected batch/client/package cases. Ruff, Python3.10 AST/compile
and diff checks pass. This is offline implementation evidence, not native PG15,
real backup, cgroup/OOM, ten-container or production recovery acceptance.

The five reviewed helper dependencies total **360,632bytes** before packaging:

| Source | SHA-256 |
| --- | --- |
| `ops_backup_daily_diagnostics.py` | `309b3420c3e4fd013ae8c15f97eccc62be038aecef2a03b7973c516a3bfb816d` |
| `ops_same_host_restore_preflight.py` | `aa7130aa09365e28568077f8dbfc4e22c9eaf4b7dacf4b681584af2d55c307ae` |
| `phase9_local_dump_restore.py` | `8ddd4644946102bf39f4a9a27bd161cd2e1ad34523a1589f57eaf701cd1a9bb9` |
| `staging_restore_binding.py` | `17c4727a2ac5e5514dd13f0227a94fb39106402b6cd6c6e66427b31c0b9bb09e` |
| `server_rebuild_reference.py` | `2672320b5e2ca7323e6a7919bc8025eaac161937f4554483f8691da551ab0173` |

Only the two changed helper-source pins in the inert runtime reference were
refreshed. Published activation/connection/backup templates, archived receipts,
report ledgers, the saved e7a82530 checkout and Python3.13.7 remain unchanged.

## Native Compose follow-up and current executor — 2026-10-06

The six skips in the780-pass scoped suite were exactly the opt-in checks in
`test_server_rebuild_reference.py`: three pooler shell/failure cases and three
health dependency cases. Each required `COSTFLOW_TEST_COMPOSE_IMAGE`; the Compose
parser case already passed. This cloud executor has Docker28.4.0/Compose2.40.3
and cached Ubuntu22.04. Selecting only that existing immutable public image
closed all six skips: **6 passed,124 deselected in17.59seconds**. The selector was
`native_compose_preserves_pooler_shell or native_compose_waits_for_health`; no
other matrix or PG source/ten-service fixture was rerun.

Image `ubuntu@sha256:b1066385161d28ddf6bc7e7b28a9170eec11484c821d1a5150d176cbde41d7f7`
and image ID `sha256:e8df6c74f650ad385efe2e20103eca9b0ad50690fb3c63d49fa00762412bbf55`
were present before execution. Per shell/health container retained64MiB memory
and equal swap limit,0.25CPU,32PIDs, network-none, readonly root, dropped caps,
no-new-privileges, no production bind or published port,20second intrinsic
lifetime. At most two containers were used concurrently. Readback proves shell
argv/escaping, failed-stage stop, health-before-dependent ordering and positive
owned cleanup. Docker HostConfig limits were checked; this is not a kernel
helper-OOM/CPU/PID stress test, real Supavisor migration, PG15 restore or900second
expiry. All six observations have `owned_container_absent=true`; final daemon
counts were containers0/running0/images6, unchanged from initial0/0/6. No pull,
build, cloud allocation, production access or workflow activation occurred.

The original safe six-row observations are4,283bytes, SHA-256
`5c38920026b8ee83530498657be87a1d78659790928d420e7806437ade49d268`;
JUnit is1,189bytes, SHA-256
`a5dedc879b4759be2b12f5e05e2b9ea5d84d6ccdf947eede8d090f59d71f1a1a`.
They remain in the task's temporary evidence directory; this document records
scope/hash/results without a second report/archive framework. Original tested
source is504f7cc0; the retained helper/oracle hashes above remain unchanged.

Read-only capability checks at about13:28UTC observed current UID/EUID1000,
cgroup2 mount-root `/..` with readonly mount options, membership `0::/`, outer
`cpu.max=400000 100000`, `memory.max=17179869184`. The retained helper prerequisite
returns `helper_initial_cgroup_unverified`, without creating/writing a cgroup.
The local cached image list does not include the pinned Supabase PG15 image.
These facts block the **full native batch here**, even though Docker's declared
container-limit support is available. They are cloud-executor facts and supply
no fresh Tencent memory/disk/swap measurement. No privileged container, ancestor
controller change or alternate PG image was used to manufacture eligibility.

The [one-job hosted plan and precise on-site batch](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#native-follow-up-and-one-on-site-batch--2026-10-06)
are preparation only. The10minute proposal preserves resource gates and can
measure native controls/Go/short-deadline cleanup, but cannot wait a literal
900seconds. The selectors are now implemented; hosted authority/fresh allowance
and the Tencent carrier remain unaccepted/unimplemented. Existing disabled and
accepted ten-service workflows and consumed refs remain unchanged. Keep accepted
ten-service synthetic evidence and do not repeat its unrelated matrix.

### Implemented manual native controls — preparation only

**Accepted native helper controls — 2026-10-07:**
[run37587491964, attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37587491964)
and job112680920941 succeeded. Entry is
`de355eb5fcdb044c061cfd4bf4588464f49eec2e`; implementation source/tree remain
`61713a2d477a2c6e813b3bc3114fc4c0e851537f` /
`917a1803bab53c2a1744493efb409d35e8f0a812`. The normal CostFlow connector read
the run, sole job/all successful steps and artifact metadata, then downloaded
the original safe ZIP; the retained strict reader accepted its sole receipt.
Registered workflow ID is now independently read back as `375069873`.

The existing [carrier evidence directory](rehearsal/same-host-tat-carrier-20261006/validation.json)
now also references the [acceptance](rehearsal/same-host-tat-carrier-20261006/native-controls-37587491964.acceptance.json)
and [byte-preserved safe receipt](rehearsal/same-host-tat-carrier-20261006/native-controls-37587491964.receipt.json).
No additional directory, binary Git archive, rerun or execution was needed.
Artifact11467216711 is1816bytes, SHA-256
`f665921f22eec425eb86a187f6030dbca61747941fc99feac050ab768d81ce25`;
receipt8516bytes, SHA-256
`c3603faf35303b280ec005f4335785f12830f5e8d53ac5dfee6c202771566fe3`.
The run lasted30seconds, job24seconds (07:28:10–07:28:34UTC); controls step16seconds.
The one-day artifact expires2026-10-08T07:28:31Z; the archived safe JSON preserves
the evidence beyond temporary Actions delivery.

All12 checks are true: native control readback, Go startup, CPU throttling, PID
exhaustion, sparse-file bound, controller SIGKILL/held lock, shorter native expiry,
worker-group OOM, watcher survival and positive owned group/process/fixture absence.
All four cases completed; worker OOM peak is335544320bytes, watchdog OOM kills0;
every reported group was unpopulated before positive removal. This closes the
hosted native synthetic helper-controls qualification gap for this frozen source.
It does not qualify PG/decoded-file cleanup, complete real-data batch composition,
Tencent installed-agent behavior, actual900second elapsed expiry or server fit.
The three receipt flags for actual900, production acceptance and production data
remain false. Do not repeat the accepted controls/Compose/086/ten-service lanes.

Initial/final hosted MemAvailable were7209488384/7025946624bytes, root available
14334025728/14334038016bytes and SwapFree3221221376bytes. These are GitHub-runner
measurements, **not fresh Tencent4C4G readings**. The704MiB helper reserve and
existing same-host admission floors are unchanged. The
[next real-component scope](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#smallest-next-real-recovery-operation-after-native-controls-acceptance)
separates an existing report refresh, private capture handoff/creation and isolated
restore writes; no host/DB/TAT authority is obtained from this accepted run.

The UI preparation/contract below is historical and its one attempt is consumed;
it is not a request to submit again.

**Current fixed-source UI preparation — 2026-10-07:** the normal CostFlow GitHub
read-only connection re-read main
`916c85b88e7fe1d364d134a846fb624272cb1c58` and its
[native-minimum definition](https://github.com/justintanghx/CostFlow/blob/916c85b88e7fe1d364d134a846fb624272cb1c58/.github/workflows/native-minimum-diagnostic.yml).
That exact file declares `workflow_dispatch: {}`; Git blob
`81ed601b732538ea721be92e49cae39a84f8d5be`, file SHA-256
`0d5ac9fe710d76972336e7c9d9c1d3062408610d31b9b2591765af337dbf80e4`.
The existing default-branch path is therefore available for the Linux branch
variant; no new broker or main registration is needed. A direct workflow-ID/state
GET was unavailable on the read route. This is file/trigger proof, not a claim
that the current UI button or Actions enabled state was observed.

The only implementation selection is source
`61713a2d477a2c6e813b3bc3114fc4c0e851537f`, tree
`917a1803bab53c2a1744493efb409d35e8f0a812`. Both input defaults, the job condition,
the pre-check gate, environment and checkout bind these literals. The existing
native runner, four cases, helper/watchdog/cleanup implementation and admission
floors are unchanged. Only branch
`prep/native-helper-controls-ui-20261007` can run this Linux job; its reviewed
workflow commit must equal `GITHUB_SHA`, `GITHUB_WORKFLOW_SHA` and the entry input.
No branch/source substitution, first-run authority for production or budget
inference is introduced.

**Manual UI contract for the parent, not a dispatch instruction now:** after one
fresh budget review, open the existing native-minimum workflow, select this exact
preparation branch and require the eight Linux inputs below. The default-branch
sidebar may retain its Windows name; confirm the filename, selected branch and
input schema before submission. GitHub documents
[selecting a branch for a registered manual workflow](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).
If the button or exact schema is unavailable, stop; do not select main, try a
different workflow or dispatch through an API fallback.

| Input | Exact value or remaining fresh owner fact |
| --- | --- |
| `source_commit` | `61713a2d477a2c6e813b3bc3114fc4c0e851537f` |
| `source_tree` | `917a1803bab53c2a1744493efb409d35e8f0a812` |
| `approved_entry_sha` | The parent's independently reviewed full published HEAD of `prep/native-helper-controls-ui-20261007`; re-read branch HEAD immediately before the single submission. |
| `zero_spend_evidence_sha256` | SHA-256 of the parent's fresh private included-allowance and zero-dollar Stop-Usage review; no raw account/billing evidence is uploaded. |
| `budget_reviewed_at` | That review's timezone-aware UTC timestamp, age0–3600seconds. |
| `included_minutes_remaining` | Existing included standard Linux minutes, at least10. |
| `included_artifact_bytes_remaining` | Existing included artifact allowance, at least1048576bytes for one day. |
| `confirm_zero_incremental_spend` | Defaultsfalse; parent sets true only when all fresh facts support the one attempt. |

The job uses ubuntu-24.04 and existing stdlib/system Docker CLI under temporary
runner sudo only. One job has `timeout-minutes: 10`, no matrix, production route,
Secrets reference, install, image pull, cache or binary upload. Only the fixed
safe `receipt.json` (<=16KiB) is uploaded; reserve<=1MiB for one day. The consumed
production ledgers, backup paths and credentials are not inputs. The report keeps
`real_900second_elapsed_verified=false` and `production_restore_accepted=false`.
All four cases and12 checks, final resource floors and positive owned cleanup
must pass; a skipped/missing/failed job or absent report is not accepted. Do not
rerun an attempt or queue a second run after failure; retain that first result.

Preparation is publishable without an Actions run: the workflow has only
`workflow_dispatch`, all16 existing push workflows exclude this `prep/` branch,
and the commit uses `[skip ci]`. Fresh budget and the parent's single UI action
remain pending. Local cgroup eligibility is not the reason to block the hosted
entry. The retained accepted six-Compose/086/ten-service lanes are not rerun.

Directed preparation validation: **27 passed,0 skipped in0.43seconds**; source/
tree drift and expired allowance fail before report/fixture creation. Report
failures, root/nofollow readback, foreign-link rejection and the retained actor/
attempt/allowance gates remain covered. Ruff, Python3.12 AST, four Bash step syntax
checks and literal source/checkout/receipt-only upload checks passed. The normal
repository read also confirms source61713a's exact tree; eight retained runner/
helper files and the389120byte carrier package remain byte-identical. JUnit is
temporary task evidence, SHA-256
`514ca05f3734a18e2ba63e40f43fa841649a2a450eaca288daa84a6a85fb5590`.
These are offline checks, not hosted native results or fresh billing evidence.

Earlier implementation evidence follows; it retains its original source/counts.

The ordinary preparation branch contains a Linux variant of the already
registered `.github/workflows/native-minimum-diagnostic.yml` filename. Default
branch main916c85b8 has the manual Windows diagnostic at that path; it was read
without changing its ref or bytes. `cloud-foundation.yml` is absent on that
default-branch snapshot, so it is not used as a guessed manual broker. The
accepted ten-service and same-host workflow bytes remain unchanged. No dispatch,
push trigger, new cloud resource, dependency install or image acquisition occurs.

`native_same_host_supabase_recovery.py --batch-controls` reuses its path binding,
private IO, subprocess launcher and the unchanged production helper envelope.
One focused process/file fixture module supplies four serial scenes: native
CPU/PID/Go/sparse-file limits, controller SIGKILL with watcher-held flock,
8second native expiry, and real worker-group OOM with watcher survival. A release
observer only reads/persists kernel counters; it always invokes the retained
exact release even if measurement fails. No production/default path, database,
PG image, capture, SQL or container is supplied. This cannot qualify PG cleanup,
full batch composition, decoder, source/oracle truth, external daemon load,
Tencent carrier or900second elapsed expiry. Both acceptance flags remain false.

The [owner page's implemented entry and budgets](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#native-follow-up-and-one-on-site-batch--2026-10-06)
give immutable-input names, registration route, exact assertions and resource
ceilings. Independent review must bind full implementation commit/tree and
workflow commit before any future manual operation. Native cgroup work remains
blocked locally by the previously recorded current-executor prerequisite.
Only offline contract/guard/readback checks and a real sparse file RLIMIT probe
ran here; six accepted native Compose cases were not repeated.
Final focused gate: **142 passed in2.11seconds**, zero skips; changed Python Ruff,
Python3.12 AST/compile, workflow YAML/Bash syntax and95 local links/30 anchors
passed. The original23,173byte JUnit is in task temporary evidence, SHA-256
`29301a00685de0da3b683681322ebb53ed2c46e9ab1e529616a5cb17dd5574ea`.
The saved e7a82530 checkout and Python3.13.7 remain unchanged. This is a preparation
result, not a native hosted run or new production qualification.

### Independent-review corrections — preparation only

The six new D regressions independently reproduced the C findings on9c33244e:
numeric watcher signals after identity checks, resume skipped by controller-wait
failure or an exception just after STOP, overwritten native failure, unprivileged
root-report read, and a linked report directory receiving an unwanted fallback
file. All six failed before the fix; all54 focused controls tests now pass.
The code checkpoint776b0ed8 is published on the same ordinary preparation branch.
The final three related modules passed148 tests with0 skips in2.21seconds;
JUnit SHA-256 is
`b4a33feb9f8e944d3cbc95cdfd5fce3b155b67503d51e7034fea2d27a662f42d`.
Ruff, Python3.12 syntax/compile, workflow YAML/embedded Python/Bash checks and
96 local links/31 heading anchors passed. The18 existing workflows and production
helper/oracle files remain byte-identical to9c33244e;16 push workflows exclude
this preparation branch. No full or native Compose rerun was performed.

Watcher STOP/CONT now use one retained pidfd with birth validation; the resume
guard is set before STOP and finally runs independently of kill/wait. Missing
pidfd APIs block before fixture/cgroup work, without a numeric-PID fallback.
The workflow gate creates the empty caller-owned source-report directory and
exports its exact device/inode/UID/GID. The producer retains its directory FD.
The fixed privileged reader reads only that bound report through nofollow FDs,
checks ordinary/single-link/owner/size/stable identities, and writes a new public
copy. It preserves the source and primary failure, recording workflow outcome
separately. No report-directory chmod/chown repair or general root read is added.

The selected environment is operational. Saved Python3.13.7 lacks the pidfd
exports and remains unchanged; existing system Python3.13.5 exposed them and
verified binding, STOP/CONT and exited-handle rejection on one owned real child,
without any cgroup creation. The attempted real root0600/hard-kill report fixture
could not start because this environment has no `sudo`; its two exact empty
directories were removed. No privilege installation, account/grant change,
alternate environment, API-spend fallback or CI dispatch occurred. Modelled
report regressions passed, but this is not actual root-report or full native
cgroup/900second/Tencent qualification.

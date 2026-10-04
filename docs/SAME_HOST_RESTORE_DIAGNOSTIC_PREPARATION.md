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

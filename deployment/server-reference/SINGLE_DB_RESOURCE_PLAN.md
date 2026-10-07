# Existing object and minimal single-DB restore preparation

This is an offline plan around the retained bounded decode and single-DB
diagnostic in `scripts/phase9_local_dump_restore.py`. No object was downloaded,
no credential/business data was read, no server or TAT command was invoked,
and no transfer or restore is authorized by this worksheet.

The [owner-forwarded metadata](../../docs/rehearsal/onedrive-metadata-owner-result-20261003/owner-forwarded-result.json)
reports `onedrive:CostFlowBackups/daily/costflow-20261003.dump.zst`,
174,699,150 bytes (166.606MiB), mtime2026-10-02T16:01:07Z. This is object
metadata, not an independently acquired dump or measured compression ratio.
Private access, token persistence, codec/encryption, SQL scope, consistency,
globals, config and attachment coverage are unresolved. Its one prior owner
metadata approval was consumed and grants no future download or server action.

On2026-10-05 the retained daily decoder's current/previous-date allowlist does
not include the reported20261003 name. Do not change the allowlist, rename an
old backup or fabricate a new timestamp to admit it. The next owner observation
must identify an eligible current local daily object, or separately review an
exact historical-source route using the existing restoration code.

## Separate peaks and existing bounds

The worksheet accepts measured/explicitly selected ceilings; it never computes
decoded/PGDATA size from174,699,150 bytes. A source already resident in the
observed filesystem is already reflected in available bytes. A separately
authorized retrieval adds one source object, plus the existing4MiB private
spool allowance. Atomic streaming into one partial file followed by rename is
assumed; any extra ciphertext/copy/file stage requires its own measured budget.
Retrieval is never performed by this entry.

| Serial phase | Additional root peak | Additional memory peak |
| --- | --- | --- |
| Separately authorized missing-source retrieval | Missing source +4MiB | Selected helper reserve |
| Existing bounded zstd decode | Missing source +selected decoded ceiling +4MiB | 256MiB decoder AS +helper reserve |
| One isolated PG aggregate diagnostic | Missing source +measured decoded length (ceiling when unknown) +4MiB | Selected PG cgroup cap +helper reserve |

Bare `--same-host-diagnostic` verifies aggregate counts, not independent BUSINESS
state. Its historical worksheet phase key `restore_one_db_and_read_only_oracles`
is retained for compatibility; `diagnostic_verification_scope` now makes that
boundary explicit. Independent source-bound SQL/sequence/global/file readback
uses the existing `--restore-components` mode. Its root lower bound is missing
source +decoded primary +20MiB, covering the16MiB stdin spool and4MiB overhead;
additional newly staged component artifacts require their own peak. File tmpfs
and PGDATA are inside the PG cap: PGDATA+file tmpfs+48MiB<=PG cap−256MiB.
The worksheet does not invent those extra artifact/file sizes or admit that mode.

Production root/memory reserves are added to each phase, independently.
Resident inputs are counted once. PGDATA is tmpfs inside the PostgreSQL memory
cap, not extra root disk or a second memory allocation. Its measured peak must
separately cover heap/catalog files, WAL, indexes and temporary restore/index
work. The maximum of concurrent component peaks must fit the admitted tmpfs;
sum of independently observed component maxima is deliberately conservative.
Do not double-count index/WAL bytes inside a total database-size measurement.

Retained decode bounds are source<=256MiB, decoded ceiling<=4GiB, decoder
address space256MiB/window128MiB and duration<=180s. The diagnostic has one CPU,
pids256, PG memory512–1024MiB with no added swap, PGDATA tmpfs128–512MiB and
at least256MiB of the PG cap outside tmpfs, and duration<=300s. Helpers require
at least128MiB. No image pull, deployment or ten-service stack is included.
The exact approved PG image must already be cached and independently qualified
for these UID/defaults/limits. Current resource prechecks are fresh<=5minutes;
the15GiB deployment floor is not a one-DB restore gate.

The owner report at05:38UTC had MemAvailable1,774,362,624B, root available
13,866,549,248B and SwapFree204,800B of2GiB. These are historical observations,
not admission or a promise of current resources. For arithmetic only, choosing
1GiB production memory reserve +128MiB helper reserve +512MiB PG requires
1,744,830,464B, leaving29,532,160B (28.164MiB) against that historical report.
768MiB PG would require2,013,265,920B and fail. These reserve choices are
illustrative and need the owner's explicit current decision; no swap floor of
zero is implicitly approved. The almost full existing swap reinforces serial
operation and fresh admission; do not run parallel production load or staging.
Unknown decoded/heap/WAL/index/temp peaks remain blockers even when arithmetic
against a selected ceiling fits.

## Offline worksheet entry

Copy [the incomplete request template](single-db.resource.template.json) to
an existing private directory outside Git. Bind the exact metadata evidence
SHA, source custody/residency, current resource observation, selected reserves
and measured peaks. Null inputs now produce a blocked partial worksheet with
`missing_inputs`; dependent byte requirements and fit results remain null.
No reserve, source residency, timestamp, decoded size or PG cap is selected by
default. Invalid nonnull values still fail closed. The caller can prepare and
run this intake directly in the development workspace without a server call or
asking the owner to copy commands. Treat the output as a worksheet even if every
resource number fits:

```bash
python -B scripts/phase9_local_dump_restore.py --single-db-resource-plan \
  --request-json "$PRIVATE_DIR/single-db-resource.json" \
  --expected-request-sha256 "$REQUEST_SHA"
```

This entry reads only the bounded private JSON and performs arithmetic. It opens
no backup/DSN/Docker/network connection and always returns
`restore_admitted=false`, `transfer_performed=false`. It does not mint the
accepted decision references, startup/controller-loss evidence or fresh
precheck required by the actual retained decode/diagnostic modes.

The October6 offline run used the real historical174,699,150-byte metadata and
October5 resource report, leaving13 unresolved choices/measurements null. It
returned exit0 with `resource_plan_status:blocked`, stale-resource and unmeasured
decode/PGDATA blockers, all three root/memory requirements null and
`restore_admitted:false`. This is a usable intake result, not a fitted budget.
The exact existing interfaces and the next executable private step are in the
[single owner page](OWNER_RECOVERY_SETUP.md#next-supported-isolated-recovery-step--2026-10-06).
Its [single conditional approval proposal](OWNER_RECOVERY_SETUP.md#one-conditional-approval-for-same-host-recovery--2026-10-06)
selects explicit conservative reserves and three bounded profiles for the whole
local batch. They are proposed policy, not measured restored sizes or permission.
The existing worksheet and decode/component budget validators passed36 offline
boundary checks under that policy; no runtime guard or schema was changed.
Complete component fit also requires its file/PGDATA/coverage/oracle checks and
the receiver's whole-helper, write-manifest and controller-loss limits.

## Minimal exact future owner sequence

1. Select the exact existing local/OneDrive object and private custody path,
   destination and executor identity. Establish current read/download authority
   separately; UID/GID998 host-report access does not grant backup/DB/OS access.
   Never replay a consumed one-shot approval or earlier metadata invocation.
   The existing hourly host-report command can be refreshed only under a new
   bounded report instruction; this offline review performs no such refresh.
2. Obtain fresh fixed resource and allowlisted source-size/hash/magic metadata
   through the owner's authorized route. Bind codec/encryption and decoded
   source identity privately. No business-row preview or credentials may leave
   private custody. Review the source's age and current daily eligibility.
3. Choose serial per-phase memory/root/swap reserves and maximum decoded/PGDATA
   bounds. Use this worksheet, then the retained owner decision/precheck budget.
   A peak above512MiB tmpfs or insufficient reserves blocks this route; widening
   caps, changing isolation or creating resources needs a separate reviewed path.
4. Only with exact additional authority, retrieve to the selected existing
   private target using the already operated destination and approved private
   encrypted transport/custody. Verify actual byte hash before any decode.
   Existing OneDrive metadata alone does not approve download, upload or
   retention deletion. No production dump, encrypted copy, decoded rows, env,
   globals containing credentials or attachments enter Git or CI artifacts.
5. Run the retained bounded local decoder, positively check source/decoded
   binding, then one cached-image, network-none, read-only-root diagnostic with
   bounded tmpfs and no ports. Use the retained migration baseline/apply and
   role/ownership/ACL/RLS safeguards; never manufacture a ledger or force an
   incompatible schema. Run independent source-bound restore oracles within
   the same authorized private executor. SQL coverage and consistency must be
   established before labeling success. Decoder/oracle outputs are private.
6. Verify exact owned container/process/config/port absence and baseline
   resources after success or failure, using the retained literal cleanup entry.
   Keep the original recoverable source; remove decoded/private temporary files
   only through the exact reviewed cleanup list. Export sanitized counts,
   identities, coverage gaps and current reserve/cleanup evidence.

A single database restore does not establish complete ten-container recovery.
Complete backup acceptance still follows [component recovery](RECOVERY_COMPONENTS.md)
and [owner setup](OWNER_RECOVERY_SETUP.md): consistent DB/globals and necessary
roles/settings/extensions, files/config/attachments, pinned image/source
identity, coverage and independent oracles. Define one snapshot/quiescence
boundary for changing DB/file inputs and bind each component hash and custody.
The owner must select encrypted private offhost retention using existing
no-added-cost capacity, with exact retention/verification policy. No grant, key,
storage, paid resource, deployment or rollback mutation was created here.

## Lower-resource streaming review — 2026-10-07

**No same-server restore is admitted.** The latest approved report is the
[08:41:50Z observation](../../docs/rehearsal/same-host-tat-carrier-20261006/host-report-20261007.observation.json):
MemAvailable1724407808B=1644.5234375MiB, SwapFree1097728B=1.046875MiB and
root available13925289984B=12.9689369202GiB. These are historical inputs to this
calculation, not a current admission check. This review makes no host/backup/DB
call, capture, Actions run, administrator operation or production change.

### Which bounds belong to the retained implementation

| Bound | Reason; whether it can be reduced in the existing qualified route |
| --- | --- |
| PGDATA192MiB in profile A | A tmpfs ceiling, not a database-size observation. Heap/catalogs, indexes, WAL and temporary files must all fit, including already restored databases. The512MiB PG cap allocates192MiB PGDATA +16MiB component files +48MiB other tmpfs +256MiB non-file allowance. No actual production PGDATA fit has been measured. |
| PG512MiB minimum | Selected and validated profile for the pinned image/defaults and current tmpfs layout; not a universal PostgreSQL minimum. Smaller disk-backed PG needs a separate measured image/startup/restore/oracle qualification. Current validators reject it. |
| Helper704MiB reserve |320MiB pre-entry address-space ceiling +384MiB new cgroup ceiling; the latter is worker320/watchdog64. Existing resident page charges do not move when tasks migrate. Observed RSS cannot replace this retained conservative bound. |
| MemAvailable2304MiB |512 PG +704 helper +1088 production reserve. This is a derived admission parameter, not an intrinsic PostgreSQL requirement. Changing its components changes the safety contract. |
| SwapFree32MiB | A retained host pressure/admission guard. Both PG and helper already prohibit their own added swap; they do not technically need to consume32MiB. Swap prohibition alone cannot justify removing this host guard or consuming the production reserve. |

These definitions remain unchanged in `_create_container`, `_component_plan`,
`_supervised_budget`, `_batch_definition` and `_batch_capacity` in
`scripts/phase9_local_dump_restore.py`. The192MiB ceiling is neither an archive
size limit nor a property of the approximately174MB reported business dump.
Serial databases inside one cluster accumulate storage; serial processing does
not make the final combined PGDATA equal to the largest individual database.

Moving PGDATA from tmpfs to a bounded private disk removes its compulsory RAM
residency, but the PG cgroup cap and Linux file-cache/kernel charges still count.
True `zstd -> pg_restore` streaming saves the decoded file and permits a single
restore job; it makes decoder, client and PG peaks concurrent. The current code
decodes to one hashed file, then mounts that file read-only. It does not implement
this alternative. PostgreSQL's parallel restore requires a regular file or
directory, so a pipe must use the default single job.
[PG15 restore](https://www.postgresql.org/docs/15/app-pgrestore.html),
[cgroup memory ownership and limits](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html).

### Calculation before any redesigned experiment

Keep the existing1088MiB business and8GiB root reserves. Reducing either is not
part of this review. At the observed snapshot:

| Calculation | Result |
| --- | --- |
|512+704+1088MiB |2304MiB; short659.4765625MiB |
|704 helper +1088 business, before PG |1792MiB; short147.4765625MiB |
| Available after512 PG +1088 business |44.5234375MiB for every helper/watchdog/outside charge; even the retained64MiB watchdog alone exceeds it |
| Illustrative redesigned parent384 +outside128 +business1088MiB |1600MiB; only44.5234375MiB left, without a measurement guard |
| Same illustration +128MiB sampling/uncertainty guard |1728MiB; short83.4765625MiB |
| Root after8GiB business reserve |4.9689369202GiB; this must cover all new physical allocations |
| Hypothetical4GiB aggregate filesystem +256MiB outside metadata |12.25GiB including business reserve; leaves0.7189369202GiB at the snapshot |

The384MiB illustration would place PG256 +decoder/client64 inside a320MiB
work group, with a separate64MiB watchdog. It also requires starting/execing
inside the new hierarchy and proving actual page ownership, replacing the old
pre-entry accounting. Neither256MiB PG nor64MiB combined decoder/client has
been qualified; the retained decoder permits a128MiB frame window and256MiB
address space.128MiB outside/guard values above are deliberately visible
experiment assumptions, not measured peaks or proposed production admission.
This illustration fails when that guard is included. There is no supported
smaller profile just because a less conservative arithmetic sum fits.

A measured future candidate must establish, **before execution**, both:

```text
fresh MemAvailable >= 1088MiB + recovery_parent_hard_cap
                     + measured/bounded outside_increment + uncertainty_guard
fresh root available >= 8GiB + hard aggregate new-filesystem allocation
                        + bounded outside-filesystem allocation
```

The parent cap includes PG, decoder/clients, helpers, watchdog, page cache and
charged kernel memory. Its effective ancestry must include the Docker PG group,
not merely its CLI. Any remaining pre-entry pages, Docker daemon growth, kernel
charges and source-capture work outside that hierarchy need an explicit separate
bound. A resource sample alone is not that bound. `memory.max` can overshoot
temporarily; host-wide source growth/global OOM and I/O contention remain risks.
Do not modify production `memory.min`, OOM policy, swap, DB settings or workloads
to make a candidate pass. The almost exhausted swap requires fresh pressure/load
observations and demonstrated no-swap, early-stop behavior.

Disk protection needs an **aggregate** existing project quota or a fully
allocated fixed-size filesystem covering PGDATA/WAL/temp and all restored files.
A private directory, per-file RLIMIT_FSIZE, sparse file or free-space polling is
not an aggregate hard bound. A private loop filesystem would require separately
authorized administrator execution and device/writeback verification; none is
performed now. Keep source files/read mounts disjoint, root read-only, network
none, no ports, no anonymous volume, no restart/log growth and no image pull.
All component data and filesystem metadata must fit the selected ceiling;
the hypothetical4GiB is not a measurement of the actual backup.

CPU/PID and I/O controls must be read back on the effective PG/helper hierarchy.
An initial synthetic trial can select total CPU0.5 core,64 PIDs (work56/watch8),
swap0 and8MiB/s reads/4MiB/s writes with500/250 read/write IOPS. These are trial
settings, not a production profile. Device-specific `io.max` limits rates,
allows short bursts and depends on filesystem writeback accounting; it does
not limit disk occupancy or guarantee source latency. Unsupported accounting
blocks the trial. At4MiB/s, writing4GiB needs at least1024seconds, already beyond
the retained810s work window; even2GiB needs at least512seconds before extra
WAL/index/temp writes, startup and oracles. A900s carrier cannot be assumed to
fit this mode. No timeout extension or automatic retry is authorized.
[Kernel I/O and memory controls](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html).

### Measured offline synthetic scope

The [safe codec receipt](../../docs/rehearsal/same-host-tat-carrier-20261006/low-resource-codec-review.json)
binds this review's retained source325a7913/treeb931d4e8 and exact decoder/module
hashes. Existing Python3.13.7 and zstd1.5.7 were used without installation.
Deterministic seed20261007 generates30,000 flow and45,000 expanded JSONL records:
each contains sequential `ordinal`, `kind`, and base64 of4096/1024 random bytes,
respectively (`random.Random.randbytes`, compact JSON, LF). Compression is one
`zstd -q -T1 -3 --compress --stdout` stream; no uncompressed input file is staged.
These are synthetic codec bytes, not SQL, PGDMP or a representative business
compression ratio. The temporary probe reused `_bounded_decode` unchanged.

| Serial codec case | Actual result |
| --- | --- |
| Complete source |170362618B compressed ->229012780B decoded; generator hash/length match;0.903719s |
| Last16 compressed bytes removed | Reject exit1 after228982784B output;1.004197s; no ready |
| Output ceiling64MiB | Reject SIGXFSZ(-25) at67108864B;0.101590s; no ready |

Each fresh worker recorded kernel child `ru_maxrss`:10522624B=10.03515625MiB
over that child's fork/pre-exec/decoder lifetime. This is a process RSS peak,
not aggregate physical cgroup usage, page-cache accounting or a smaller approved
decoder cap. All decoder cases retained256MiB AS/128MiB window,60s deadline,
CPU/output/core limits and private bounded output. Planned local fixture-file
envelope was1GiB; observed exact owned-file sum peak569708004B. This envelope
was not enforced by an aggregate quota and provides no production disk proof.
All fixture/partial files and their owned directory were positively absent after
literal inode-bound cleanup; only the3593-byte safe receipt was saved,
SHA256`48d9364398b268665ae5037282d7a191da435c4386af4963879779568067e76f`.
The actual synthetic frame window was not recorded; its small RSS cannot bound
another archive's frame window. No binaries or caches are retained/uploaded.

The truncated case demonstrates that a decoder can emit almost all content
before returning failure. A future pipe must accept only if the producer **and**
PG exit0, compressed and decoded identities match the independent source binding,
all DB/global/file oracles and schema checks match, and owned cleanup succeeds.
SIGPIPE, checksum failure, output limit, OOM, source change or lost controller
must discard the isolated target; consumer success alone is insufficient.

### Exact missing observations and next free-cloud experiment

No new complete PG experiment could run in the current workspace: the known
PG15/PG16/native binary paths contain no `postgres`, `pg_restore`, `initdb` or
`psql`; the current read-only Docker image query fails at socket connect with
EPERM. The visible cgroup2 mount is read-only with mount root`/..`, so the retained
initial-hierarchy guard also cannot pass. This is an executor capability gap for
PG plus native quota/I/O measurement, not a Windows requirement. No administrator
operation, pull/install, new Actions entry or dispatch was attempted.

The accepted12 helper checks remain accepted. The original native component
fixture uses2 DBs/37 BUSINESS rows per DB, an8MiB dump guard and a PG768/PGDATA256
profile; the [accepted fresh-cluster run](../../docs/qualification/archive/2026-10-03-fresh-cluster-qualified/README.md)
used443137B/160 rows. Neither measured the proposed low profile at the requested
scale. Their success cannot replace peak/time/failure evidence for this design.
The registered native-minimum entry still pins source61713a/tree917a1803 and
only executes `--batch-controls`; do not redirect its old single intent to new code.

The minimal remaining sequence is:

1. **Separately authorized read-only metadata, no new capture:** current DB
   inventory/version, per-DB `pg_database_size`, largest heap+TOAST/index sizes,
   tablespaces and physical PGDATA/WAL/retained-slot storage; sum partition leaves
   once and do not add indexes again to `pg_database_size`. Establish current
   source/container resource limits, workload/pressure and device/free-space
   observations. These quantities guide scale; they still do not measure restore
   WAL/index/temp peaks. Existing UID998 report access supplies none of them.
   [PG size functions](https://www.postgresql.org/docs/15/functions-admin.html).
2. **Read-only backup completeness/custody:** current eligible local path identity,
   actual bytes/hash/age/codec/frame-window, decoded-length bound and custom-archive
   TOC/PG version; all source DBs, globals/roles/ownership/ACL, settings/extensions,
   files/config/attachments and cached image digest+ID/platform/defaults. Prove a
   common capture epoch/quiescence fence and independent all-component oracle.
   Approximately174MB and BUSINESS counts prove neither space nor completeness.
   Keep2.4.7-rc.1 product commit/tree and full86-SQL catalog hash7beea7fa…c90077;
   verify current schema before restore/migration.2.4.6 evidence remains separate.
3. **An existing free eligible Linux executor, synthetic inputs only:** review an
   exact test source extending the retained native component/fixture/oracle/owned
   cleanup harness, not a new recovery framework. Use the same canonical001–086
   catalog and119 BUSINESS-table identities, globals, `_supabase`, files and
   independent pre-target expected hashes. Generate30k/45k rows with TOAST,
   indexes, constraints, sequences and bounded large payloads; archive/hash once.
   Source/target are serial, only one PG alive. Establish a baseline at the
   retained profile before any lower-cap trial; freeze every trial's archive hash.
   Confirm exact cached image, complete writable delegated CPU/memory/PID/I/O
   hierarchy and an already available quota-capable backing filesystem first.
4. **Measure the proposed hard bounds:** PG/decoder/helper effective ancestry;
   parent `memory.peak`, `memory.stat`, OOM/swap events, pre-entry/daemon/outside
   deltas, CPU/PID peaks, mapped-device `io.stat`, aggregate physical filesystem
   usage and PGDATA/WAL/index/temp phase peaks, full oracle elapsed and cleanup.
   Fail-fast trials must cover full storage, worker OOM, truncated archive,
   timeout and controller loss with watchdog survival and literal owned process/
   container/cgroup/file/mount absence. Source fixture identity survives; no
   partial result is accepted. Keep the original810s work/90s cleanup semantics;
   if a separately approved <=10min runner cannot prove them, report that exact
   limit instead of relabeling a shorter run as real900 proof. Fresh included
   budget, one manual intent, no retries, <=1MiB text-only report/1day and no
   binary/cache upload remain prerequisites for any future runner use. None is
   created, budgeted or run here; old reservations/ledgers remain untouched.
5. **Only after results and current host admission:** bind a separately reviewed
   smaller implementation/profile to the measured caps, outside bounds and
   authentic source completeness. Current source still rejects it. Refresh host
   facts through an explicitly authorized route, then reassess permission and
   source protection; do not use this snapshot or Linux-runner RAM as Tencent
   admission. A failed inequality/measurement/authority stops that phase.

No production code defect was found that justifies a threshold or permission
change. No lower-resource runtime/profile is implemented or qualified by this
documentation/codec experiment. With the present retained safeguards, same-host
restore remains unsafe to attempt. Free options are to wait for naturally lower
production load and separately authorized fresh admission, or to use existing
owner capacity for a private offhost restore. Actual business data leaving the
server requires new explicit approval, selected encrypted private custody and
capacity/retention verification; it must never become a Git/CI artifact.

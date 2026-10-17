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

### Cloud disk capacity domains (offline contract v2)

The explicit `cloud_disk_v1` worksheet now requires the nested
`cloud_disk.capacity` contract `costflow.cloud_disk_capacity.v2`. The outer
request/profile names remain unchanged. Old requests containing only
`volume_available_bytes` return **blocked**; that legacy number and
`root_available_bytes` cannot establish any of the new domains. This does not
open private execution: `ACCEPTED_ADMISSION_SHA256` remains `None`.

`placements` binds the four literal roles `source_input`, `controller_scratch`,
`docker_data` and `docker_images` to keys in `filesystems`. Keys must identify
actual filesystems, not role aliases. Each filesystem supplies
`binding_reference`, `observed_at`, `available_bytes`, `reserve_bytes`,
`windows_host_id` and `backing_reference`. The last two identify and bind its
Windows VHDX backing filesystem; they cannot be inferred from Linux `df`.
`windows_hosts` is keyed by actual Windows filesystem identity and supplies
`binding_reference`, `observed_at`, `available_bytes` and `reserve_bytes`.
Different VHDX files on the same host filesystem must reference the same key.
Repeated physical observation references under different keys are rejected.
Every capacity and backing relation needs its own current evidence, no older
than 300 seconds or more than 60 seconds in the future. Unknown values produce
blocked partial arithmetic; invalid nonnull values are rejected.

The serial allocations are:

| Phase | Source input filesystem | Controller scratch | Docker data | Docker images |
| --- | --- | --- | --- | --- |
| Separately authorized retrieval | Missing source only | 4MiB spool allowance | Log envelope | Additional image envelope |
| Bounded decode, PG unstarted | Missing source only | Decoded ceiling +4MiB | Log envelope | Additional image envelope |
| Startup/restore/readback | Missing source only | Measured decoded bytes +4MiB | Whole PGDATA envelope +log envelope | Additional image envelope |

Roles on one filesystem are summed before one capacity comparison. Additional
logical bytes from all filesystems on one Windows host are summed again for
one backing-capacity comparison, conservatively assuming every additional byte
can grow the VHDX. Host free bytes are never multiplied by VHDX count. Logical
and physical checks are separate constraints, not capacities to add together.
Each filesystem retains at least the selected `production_root_reserve_bytes`;
each host comparison retains the maximum of its own and its child filesystem
reserves. No selected reserve is reduced. Resident source bytes are already
reflected in observed free space. WAL and temporary allowances remain subsets
of the whole PGDATA envelope. Every sum/product is bounded to `2**60`; an
overflow blocks rather than wrapping or saturating into a fitted plan.

`budget_basis` must bind each of `maximum_decoded_bytes`, `pgdata_budget_bytes`,
`image_peak_budget_bytes`, `log_budget_bytes`, `helper_memory_reserve_bytes`,
`production_memory_reserve_bytes` and `production_root_reserve_bytes` to
`selected_bytes`, `reference`, `evidence_sha256`, `source_metadata_sha256` and
`method`. The source metadata hash must match the request, and selected bytes
must match the corresponding allowance. Methods respectively are
`bounded_decode_cap`, `restore_peak_envelope`,
`additional_image_storage_envelope`, `bounded_log_envelope`,
`concurrent_process_envelope` and `owner_selected_reserve` for both reserves.
The evidence must substantiate the selected bounds, including heap/TOAST,
indexes, WAL, temporary files and bootstrap in the restore envelope. A reference
string or hash does not independently verify that evidence: the worksheet
reports `budget_evidence_independently_verified=false` and never grants admission.

`phase_memory` has the same three phase keys as the output. Each supplies
`controller_bytes`, `client_bytes`, `concurrent_clients`, `probe_bytes`,
`other_helper_bytes`, `postgres_bytes`, `reference` and `evidence_sha256`.
`postgres_bytes` must be zero before startup and exactly the selected PG cap
in startup/restore/readback. The retained private
ceilings require at least 256MiB controller, two concurrent 2GiB clients and
256MiB other helper allowance; the running probe adds 64MiB separately. The
whole selected helper reserve must cover that process envelope. A decoder is
one of those clients, not another full helper allocation. PG is unstarted in
decode; its selected cgroup cap is added only in startup/restore/readback.
Each phase then adds the selected production memory reserve and compares with
the smaller of host MemAvailable and cgroup headroom. These are conservative
process envelopes, not measured resident-memory peaks or changed runtime limits.

The historical 5,114,422,667-byte expanded dump and approximately 3.77GiB live
database describe different observations. Neither is a target restore peak,
memory requirement, compression-derived estimate or a substitute for the
source-bound restore envelope. Source-size observations remain explicitly
separate from dump-snapshot identity and recovery oracles.

Current reported `/var/tmp`, Docker PGDATA and Windows C: free capacities are
distinct observations. The Ubuntu VHDX Windows backing location remains unknown;
its prior registry lookup was denied. This change performs no replacement
lookup, and that missing relationship keeps an actual worksheet blocked.
Controller `statvfs` reserve-watch and Docker PGDATA `df`/`du` do not observe
Windows host free capacity or replace this offline binding.

The frozen shared-backend test packet still uses the old single-volume input.
Its minimal follow-up is migration of that packet to these evidence fields;
the adapter implementation itself consumes the retained plan outputs unchanged.
This planner-only commit does not edit the four shared-backend files, migrate
that packet, run its runtime simulations, or qualify any real restore.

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
   Never reuse consumed `cmd-im4yg8hw` or any earlier metadata TAT command.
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

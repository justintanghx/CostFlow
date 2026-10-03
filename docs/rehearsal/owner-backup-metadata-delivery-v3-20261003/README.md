# CostFlow V3 partial-observation proposal — 2026-10-03

V2's owner-forwarded receipt at 13:07:03 UTC stopped on a backup artifact with
UID/GID 1000:1000, mode 0664, one link and ordinary-file type. Its filename and
directory were not reported. The dump body had not been read. The owner reported
root-private staging cleanup and preserved upload; no independent host cleanup
inspection was performed. V2's approval is consumed. No chmod, production retry,
TAT invocation or new grant was performed or authorized by this workstream.

V3 proposes a bounded **partial observation**, with coverage always unknown.
It changes the interpretation of backup leaf stats; it does not grant content
access through unsafe code/config paths. Parent review of this proposal comes
before Library delivery and a fresh owner execution prompt.

## Revised policy across categories

| Category | V3 policy | Failure/uncertainty |
| --- | --- | --- |
| Runtime, binary pins, isolated/root console, namespace, memory, temporary staging and Ubuntu home identity | Existing mandatory checks | Block execution; no permission workaround or fallback. |
| Three fixed observed script files | Strict ordinary ancestors/owner/mode/single link, bounded no-follow read, repeated identity checks, static allowlisted declarations only | Return one explicit record per script: absent, unsafe unread or unavailable. No declarations/aliases are guessed from failed scripts. |
| One fixed private rclone config | Strict ancestor trust and private 0077 access rejection; bounded no-follow read with content identity binding; redacted selected alias/type only | Unsafe config is not read. Missing, unsafe, encoding, per-file oversize or parser failures get explicit records; other observations remain available. No account authentication or credential-validity inference. |
| Three observed backup directories | Strict ordinary ancestor/directory trust remains; no descent under unsafe or symlink ancestors | Visible absent/unsafe/unavailable/incomplete record for each directory, with coverage unknown. |
| Matching backup artifact leaves | Two no-follow stats, never open body or execute; observe numeric UID/GID/mode/link/type/size/time | Group/world write, foreign owner, nonregular type, multiple links, replacement/disappearance/unavailable comparison and timestamp failure are flags. Every leaf also carries untrusted-stat-only and non-atomic-snapshot flags. |
| Selected checksum sidecar leaves | Stat only; do not read content or extract hash assertion in V3 | Observe their own unsafe/race/unavailable state. Recorded hash assertion remains null and hash verification false. |
| Known user cron spool | Existing narrow root:112/1730 parent and two fixed leaf identity checks, stat only | Optional absence/drift remains explicit; cron content and routing stay unverified. No broad writable-parent exception. |
| System cron, owner completion, declared extra paths and nested home/project discovery | Unread | Empty/null fields are declared unread, not proof of absence. |

`observed_stat_only` means an observation exists, not a trusted backup. It does
not authorize a content read. Both the inner and delivery schemas are V3 and
return `partial_observation`; coverage is `unknown`, production restore/transfer
flags remain false. Delivery exit zero means a bounded partial receipt was
returned, not that any optional item passed or recovery was accepted.

An empty selected-remote list does not prove no configured remote: selection
uses only declarations from readable trusted scripts, and unrelated remote
names remain private. Effective routing is unverified.

A repeated stat comparison records only a matching/mismatching pair. All leaves
retain `not_atomic_snapshot`; a file can change after the last observation.
Directory identity is compared again, including path reopening through strict
ancestors. Nonregular sizes are excluded from `observed_regular_bytes`, and
observed regular sizes are untrusted stat totals, not physical disk usage or
verified recoverable bytes. Aggregate issue counts preserve problems on older
matching files whose detail rows are not among the latest two.

## Bounds and output behavior

The original limits are unchanged: 65,536-byte package/staging cap, 8,192-byte
probe stdout, 12,288-byte delivery stdout, 128 MiB address space per process,
5/8 CPU seconds, 32/48 file descriptors and original wall timeouts. Entry,
deadline, global text/entry/output caps remain mandatory. A local directory
observation cap returns an incomplete section; a per-file content-size cap
returns unavailable without reading oversized content. Neither increases a cap.

If optional file details exceed stdout space, remove only detail rows and count
those omissions explicitly. Preserve every fixed section and aggregate warning
count; coverage remains unknown. If that cannot fit, the original output cap
still blocks. No optional errors are silently omitted or converted to a pass.

## Tests and byte bindings

`focused-tests.xml`: project Python 3.13.7, **59 passed, 1 skipped, 11 successful
subtests**, zero failures/errors. The skipped foreign-UID mutation is exercised
by actual Ubuntu root below.

`native-ubuntu310-tests.log`: **60 methods passed, no skips**, Ubuntu 22.04
Python 3.10.12, actual synthetic UID 0/1000 and cron GID 112. The exact prior
synthetic image was reused: network none, read-only image/repository, private
16 MiB tmpfs, 256 MiB memory, one CPU and 64 PIDs. Its identity/package hashes
are in `ubuntu-test-environment.json`; host binary pins/preflight remain live
unqualified. No Tencent server or extra production stack is involved.

Coverage includes the exact 0664 V2 failure, strict content-reader rejection
of the same mode, dump/sidecar/cron leaf opens forbidden, foreign UID,
symlink/directory/FIFO/hardlink leaves, replacement and disappearance between
stats, second-stat OS error status/aggregate warnings, unsafe directories and
symlink ancestors, explicit missing optional records, unsafe config/script
content and alias guards, content identity replacement, invalid encoding and
per-file size caps, stat-only malformed/unsafe/symlink sidecars, timestamp
errors, local/global budgets, output-detail omission, partial delivery schema,
actual sealed launcher/capture/staging/cleanup and preserved-upload races.

[Scope](../../ops_backup_metadata_owner_v3.scope.json) binds exact source,
inert template, uploaded program, launcher and Chinese proposal/instructions.
Chunks remain 750/820 bytes, below the observed 900-byte paste limit. Original
V1 and consumed V2 artifacts remain immutable. The upload remains preserved;
there is no technical one-shot lock. One approved launch and no retry are
explicit owner workflow constraints. No existing chmod/chown, credential use,
backup body read, transfer, migration, deployment, production load or CI is
introduced.

## Proposal and next gates

1. Parent/integration owner reviews this revised observation policy and exact
   frozen bytes. This is preparation, not a request to execute immediately.
2. After accepting the proposal, save the exact V3 program and instructions
   through the parent's existing working ordered Library workflow. No V3
   Library upload was attempted from the workspace's failed route.
3. Obtain fresh V3 owner approval. V1/V2 approvals and earlier stat/report access
   do not authorize this operation. Then the owner may use the existing private
   OrcaTerm connection for one fixed upload/launch, no overwrite/retry and
   bounded private receipt. UID/GID 998 and saved `cmd-im4yg8hw` stay report-only.
4. Evaluate the returned observations without treating any mode/hash assertion
   as backup acceptance. Existing private offhost destination, encryption
   custody/retention, authorized provider readback and real ten-container/data
   restore remain separate, unqualified work. No new keys/storage or paid
   resources may be created. The historical root-space deployment gate remains.

Normal prep publication is for integration-owner review, with no main/integration
ref mutation or CI activation. Preserve e7a82530 and Python 3.13.7. Test outputs
expire after seven days; retire the task worktree within 24 hours after archival.
No broad cleanup, Docker prune or production upload disposal is automated here.

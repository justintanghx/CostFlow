# Actual binding and one-time custody initialization review

This is the retained pre-initialization review. Its authorized sequence has now
completed once; see [actual cloud acceptance and recovery](TLS_DIAGNOSTIC_V1_CLOUD_ACCEPTANCE_20261012.md).
The real epoch/anchor/ref now exist. Do not replay this initialization sequence.

Owner receipts establish new TAT CommandId `cmd-r4ypm4jm`, exact165-byte body
SHA256 `2f7a2faddaa445748d6a110d865f53f687fa7c562cdc2d7ef31d8b8857cf89bb`,
and independent policy `CostFlowDotOpsTlsDiagnosticV1`, policyId289428860,
version1, associated with existing `costflow-dot-ops`. The full canonical policy
is preserved under `rehearsal/tls-fixed-diagnostics-20261012/owner-binding-20261012/`.
Its actual canonical SHA256 is
`b66f72feec11c291833a46f7849c6365e22654efc22f7a8adeb67ab736a95e5a`.
The bound source operation SHA256 is
`794292dd8b49611163956d03c8d0f8a419270f4d8ab36ed094c10bd8d2e9d85d`.
This confirms the supplied readback, not exclusive effective account permissions
or closure of all CAM invocation override fields.

The coordinator forwarded exact official CloudAudit confirmation for the
06:55:49–06:55:50UTC read-only `DescribeCommands` request
`9baa6db8-6703-4616-b822-dd01d87ad94d`: CAMUser `costflow-dot-ops`,
principalId `100053394717`, accountId `100049796149`, region `ap-shanghai`.
This binds the actual injected-credential request to the intended principal;
it is owner-console audit evidence, not an additional identity API probe.
That request returned HTTP200 and exact settings acceptance with zero Invoke.

The coordinator confirms the new command's sole console writer created it today,
without a schedule or Invoke; the sole server installer performed only local SSH
acceptance; all arranged tasks have made no new-command submission. This cloud
task is the sole authorized new-command submitter. These are new-command scope
coordination facts; old v2 command/permissions remain and are not globally fenced.

The owner-installed helper/library match the5b source hashes. The supplied
local report is exactly1196bytes, one ASCII JSON line plus LF, SHA256
`5df7f2035a77abf5a0294284b813badf546a5af59fd51500f0a978778056ae1b`;
strict report validation passed at its actual06:36:02UTC acceptance time. That
is historical owner-channel acceptance, not a fresh TAT result or invocation.
Timer success/active/waiting does not hide service failed/exit2. Neither the
report nor its receipt identifies the failed check or proves alert delivery.

## Origin of values that did not exist at preparation

The server receipt does **not** contain `installation_epoch` or `anchor_sha`.
Approval SHA256
`1b65dbbe34762e44675409ffdbac89add6680cfe8b8aac5e22568e7a04b6070c`
identifies a host approval file; it is neither a32-hex epoch nor a40-hex Git
commit. Do not truncate/convert it, infer an anchor from installation/source
commit, backdate a seed or claim an existing remote custody ref.

`installation_epoch` is a new cryptographically random32-hex ID generated **once
at the authorized initialization event**. Record it in a nonsecret bootstrap
receipt together with the actual installation/grant/command references, exact
source commit/tree, operation hash and actual synchronized UTC initialization
time. This establishes provenance; it does not pretend the ID came from the
server installer. No live epoch was generated during preparation; the later
authorized initialization generated the actual value recorded in the acceptance.

`anchor_sha` must be the actual returned Git commit SHA of an independently
created **parentless** seed commit. Its tree must contain exactly one100644
blob `tls-diagnostic-state.json`; the blob is canonical closed seed data from
the existing `seed_record(..., scope=TLS_SCOPE)` implementation. The record
binds the new epoch, final operation hash, schema
`costflow.tls_diagnostic_custody.v1`, phase ready/sequence0, no request/executor/
invocation/task/report and `history_continuity=broken`. It does not inherit or
rewrite v2 continuity. An arbitrary source/receipt commit is not this anchor.

## Reviewed one-time sequence, now completed

1. Finish freezing the cloud source with the real CommandId and verified grant
   hash. Recompute operation SHA from that exact source; helper/library bytes
   remain the installed ones. Independent review must use the resulting commit
   and tree, not the old unregistered descriptor hash.
2. The coordinating owner confirms the new command's exact saved settings/body,
   actual grant association/route, instance identity and trusted TAT launcher,
   and records known submitter coordination plus resolved-unknown references for
   this new command. The supplied coordinator facts above establish no known
   new-command submission so far; preserve their references. Preserve
   old v2 files/grants/custody; do not expand API scope to inspect account-wide
   history. Stop if any new-command submission has an uncertain outcome.
3. Under that explicit initialization authority, read the exact new ref
   `refs/heads/ops/tls-diagnostic-custody-v1`. If it exists, stop **creation** and
   validate its real immutable history/epoch/anchor; never replace/reseed it.
   If absent, one executor generates the new epoch and obtains a real
   `KernelClock.sample()` value. A caller-provided trust boolean or old receipt
   timestamp is not a live clock attestation.
4. Prepare and inspect the canonical seed/blob/tree, then create the parentless
   anchor commit using real Git object creation. Publish only that exact new ref
   through a create-only/expected-absent operation; do not force an existing ref.
   Read back exact commit/tree/blob, parents=[], filename/mode and closed record.
   Record the actual returned SHA as `anchor_sha` in the bootstrap receipt.
   An ambiguous create response permits read-only confirmation, never a retry
   or a second epoch/anchor. Review-stage preparation did not publish the ref;
   the later explicitly authorized execution did so once.
5. Create the independent0600 activation record only after that readback,
   binding exact final source commit/tree, final operation SHA, actual epoch/
   anchor and the existing five owner/continuity/fencing/unknown/grant references.
   It is `/workspace/.costflow-tls-diagnostic-v1.activation.json`; no old JSON is
   edited. Until this explicit step, activation remains false and no Invoke.
6. Use the existing fixed `--prepare-cache` route to fetch/verify the known
   immutable ref; it does not create state, read SDK credentials or Invoke.
   Preserve failed partial state; do not repair/reset. Then let the coordinator
   authorize exactly the fixed acceptance request under the initial rule below.

## TLS initial request rule, before any anchor exists

Following independent review, the coordinator authorized the minimal TLS-only
initial-rule correction before any live anchor exists. The operation explicitly
binds `initial_ready_delay_seconds=0`. Only a newly created TLS `ready` seed with
sequence0 and every request/executor/reservation/submission/invocation/task/report
field empty is immediately eligible: `updated_at=T`, `next_request_after=T`.
`T` remains the real `KernelClock.sample()` initialization time. Never use06:30
approval,06:36 host acceptance, source/Git author dates or a synthetic past time.

The old v2 ready seed still requires `T+3600`. Every completed report, including
TLS, still requires3600 seconds after its actual successful terminal time before
the next request. Unknown submission blocking, sole-parent/CAS, original PID and
one-use permit, irreversible state transitions and real clock checks are unchanged.
This rule cannot turn an existing submitted/completed history back into a seed;
the new operation hash also rejects an anchor bound to the earlier descriptor.

After a known invocation, only its bound IDs may be queried. Unknown submissions
never expire or gain retry authority. Initial epoch/anchor creation is outside
the diagnostic CLI; no automatic bootstrap/lease/reset or new approval
framework has been added.

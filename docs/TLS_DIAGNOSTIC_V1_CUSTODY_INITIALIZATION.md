# Actual binding and one-time custody initialization review

Owner receipts establish new TAT CommandId `cmd-r4ypm4jm`, exact165-byte body
SHA256 `2f7a2faddaa445748d6a110d865f53f687fa7c562cdc2d7ef31d8b8857cf89bb`,
and independent policy `CostFlowDotOpsTlsDiagnosticV1`, policyId289428860,
version1, associated with existing `costflow-dot-ops`. The full canonical policy
is preserved under `rehearsal/tls-fixed-diagnostics-20261012/owner-binding-20261012/`.
Its actual canonical SHA256 is
`b66f72feec11c291833a46f7849c6365e22654efc22f7a8adeb67ab736a95e5a`.
The bound source operation SHA256 is
`7211be023d537f33afa730253f4041ce3c81f80f86f9bef176c89c486dc142aa`.
This confirms the supplied readback, not exclusive effective account permissions
or closure of all CAM invocation override fields.

The owner-installed helper/library match the5b source hashes. The supplied
local report is exactly1196bytes, one ASCII JSON line plus LF, SHA256
`5df7f2035a77abf5a0294284b813badf546a5af59fd51500f0a978778056ae1b`;
strict report validation passed at its actual06:36:02UTC acceptance time. That
is historical owner-channel acceptance, not a fresh TAT result or invocation.
Timer success/active/waiting does not hide service failed/exit2. Neither the
report nor its receipt identifies the failed check or proves alert delivery.

## Values that do not yet exist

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
server installer. No live epoch is generated in this preparation.

`anchor_sha` must be the actual returned Git commit SHA of an independently
created **parentless** seed commit. Its tree must contain exactly one100644
blob `tls-diagnostic-state.json`; the blob is canonical closed seed data from
the existing `seed_record(..., scope=TLS_SCOPE)` implementation. The record
binds the new epoch, final operation hash, schema
`costflow.tls_diagnostic_custody.v1`, phase ready/sequence0, no request/executor/
invocation/task/report and `history_continuity=broken`. It does not inherit or
rewrite v2 continuity. An arbitrary source/receipt commit is not this anchor.

## Remaining steps in order, with one executor

1. Finish freezing the cloud source with the real CommandId and verified grant
   hash. Recompute operation SHA from that exact source; helper/library bytes
   remain the installed ones. Independent review must use the resulting commit
   and tree, not the old unregistered descriptor hash.
2. The coordinating owner confirms the new command's exact saved settings/body,
   actual grant association/route, instance identity and trusted TAT launcher,
   and records old-submitters fencing plus resolved-unknown references. Preserve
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
   or a second epoch/anchor. This source preparation does not publish the ref.
5. Create the independent0600 activation record only after that readback,
   binding exact final source commit/tree, final operation SHA, actual epoch/
   anchor and the existing five owner/continuity/fencing/unknown/grant references.
   It is `/workspace/.costflow-tls-diagnostic-v1.activation.json`; no old JSON is
   edited. Until this explicit step, activation remains false and no Invoke.
6. Use the existing fixed `--prepare-cache` route to fetch/verify the known
   immutable ref; it does not create state, read SDK credentials or Invoke.
   Preserve failed partial state; do not repair/reset. Then let the coordinator
   authorize exactly the fixed acceptance request after the time gate below.

## Important first-request timing in the current design

The unchanged seed contract sets `updated_at=T` and
`next_request_after=T+3600`. Thus the first live request cannot occur until
**one real hour after the real initialization event**. Do not use06:30 approval,
06:36 host acceptance, source/Git author dates or a synthetic `now-3600` fixture
as initialization time to bypass it. If immediate first acceptance is desired,
that requires an explicitly reviewed TLS-only initial-request rule change;
this preparation leaves the existing safety/time contract unchanged.

After a known invocation, only its bound IDs may be queried. Unknown submissions
never expire or gain retry authority. Initial epoch/anchor creation is outside
the disabled diagnostic CLI; no automatic bootstrap/lease/reset or new approval
framework has been added.

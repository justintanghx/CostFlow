# Disabled live wrapper owner preparation

Base: `4a0de91c9a716a8fbb27c0698cf9794deed32545`, tree
`a57db80991fd090b402a942ad95cbf23d9de713d`. This adds the concrete in-process
`PreparedNativeOwner` selector for the existing packer callable. It does not wire
or change `cloud_windows_acceptance.py`, activate a workflow, create approval,
claim authenticated CI, or execute signing in this task.

## Current disabled state

Both supplied templates have all execution/approval/promotion gates false and
pending source, version and host paths. The checked-in native wrapper policy and
compiler/extractor admission flags remain false, byte-for-byte unchanged. Existing
static checkpoint templates only refresh their current code pins; historical
patches, receipts and fixed signing policy remain unchanged. Construction rejects
the existing native policy before reading Full Setup inputs or calling selection.

`owner_policy` opts into the closed live route and pins the existing native policy
at its fixed repository path. Live wrapper unsigned/signed/result fields and the
Full Setup unsigned/signed fields must be null, since these bytes do not yet exist.
A static receipt cannot satisfy the live route. Native policy and exact per-role
approval still require their existing separately granted signing/key-handoff
flags; import/assembly approval never substitutes for native authority.

## Concrete entry and finite bindings

The existing packer's `full_setup_completion` slot accepts the exact
`PreparedNativeOwner` class. Before output it binds the live Invocation, verified
first-stage source/handoff, immutable wrapper and Full Setup policies, all code
pins, full tool distributions and verifier identities. It then invokes the
existing approved native owner for stub, Setup and Full Setup at their existing
closed checkpoints. Ordinary static completion callables retain their old path.

```python
owner = PreparedNativeOwner(owner_policy_descriptor, full_policy_descriptor,
                            approved_preparation_selector)
# Existing pack_verified_payload arguments include both checkpoint paths/hashes.
# Supply full_setup_completion=owner. No CLI/workflow activation is added.
```

`approved_preparation_selector(request_descriptor)` returns precisely:

- `intake`: absolute ordinary directory with existing unsigned.json, source.zip,
  one closed payload target, dependency, and five original metadata files.
- `approval`: exact path/bytes/SHA-256 descriptor for a separately approved native
  wrapper approval, including the original transport and durable replay root.
- `context`: exact path/bytes/SHA-256 descriptor for its public owner context.
- `artifact`: the already authenticated original artifact metadata record; it
  must equal the approval-pinned original record, not a substitute artifact ID.

Each exclusive request contains the new Invocation, original deadline, closed
role, full first-stage source, wrapper/native-policy hashes, actual unsigned bytes,
actual dependency and current predecessor event or sealed pack. The approval's
original transport must contain these exact request bytes as its dependency.
Existing latest/same-source/attempt1/six-job/CI/actor/transport/size/replay checks
remain compulsory. Selection supplies preparation data, never a fake completion
or automatic approval. The consistency checker does not independently
authenticate snapshots: the trusted provider/API selection boundary is still
required and is not implemented or fabricated by this module.

The parent verifies the real callback PID/birth/command/Job membership before
selecting stub/Setup inputs; the child remains at its existing barrier. Full Setup
selection follows one actual ISCC compile and unsigned nested-payload readback.
The fixed native output slot remains `RUNNER_TEMP/costflow-prepared-signing`.
A pinned PowerShell wait script enters the unchanged native owner in the same
pwsh process only after Job assignment. No Python launcher inherits that owner
environment. Python never reads/copies private credential values, and the native
owner's existing public-child environment whitelist and key lifecycle are retained.

Observed native context, readback, cleanup/native codes, terminal export claim,
PE byte preservation and pinned native signature verification must pass. Original
native output is archived unchanged for each role; only the consumer audience is
adapted to the verified first-stage source (including Python/lock fields) and stage
dependency. The exact five native files/payload directory are removed only after
successful verification and archival. Unknown files, failed checks, timeout,
unknown cleanup or replay preserve failure state/claims and cancel this invocation.

Full Setup's staged completion is internal. The callable returns a fresh final
descriptor only after the real assembly controller verifies signed/final nested
payloads and completes literal temporary cleanup. The packer consumes that result
without a second compile. Future successful live readback reports actual signing
performed/private-key use; qualification, installation and promotion remain false.
Offline doubles produce no usable approval or native qualification evidence.

## Pending before any separately authorized execution

1. Reviewed immutable implementation/tag/workflow, native producer identity and
   exact source/version/CI bindings; no formal tag is assumed to exist.
2. Explicit approval of the current code and live orchestration, native policy
   and every per-role current approval; all checked-in gates remain false.
3. An authenticated fresh preparation supplier for original artifacts and API
   evidence after each request, plus durable latest/replay state. No credentials,
   upload or signing authority are created by the selector.
4. Accepted Windows consumer/tool admission and original native results for this
   exact implementation, including retained Job, cleanup, native signature and
   timestamp checks. Existing tool-byte evidence alone is not consumer acceptance.
5. The existing separately approved native custody environment and bounded deadline
   suitable for all three roles, one pack and one Full Setup compile/readback.
6. Coordinator-owned outer QA CLI integration and later FullSetup/UAC/install/
   restore/update/production acceptance. This patch does not claim that complete
   signing or delivery chain is enabled or accepted.

## Validation scope

Retained offline contract suites plus explicit synthetic native/compiler/process
fixtures test fresh request selection, the actual public packer/live controller
sequence, one compile, replay/stale pack, source/role/artifact/old-CI/extra-target
rejection, input drift, unknown output, failed owner/native cleanup, deadline and
withheld final completion. Official Linux PS7 executes the public wait script only
with a dummy owner to prove same-process entry and rejection of a wrong start
message. Windows Job/private signing/installer/production proof remains pending.

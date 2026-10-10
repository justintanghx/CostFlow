# Fixed owner bridge: concrete contract block

Audited base: CostFlow `5704a60cfd72b464b52ce6638eb4e640a6208bc7`, tree
`1cc84ff0d79021ff67efeceaafe717c30dab02aa`. **No remote owner bridge is implemented
or authenticated by this change.** 5704 remains disabled local-owner preparation.
This follow-up adds an exact source audit and six existing-framework regression
cases, not a second placeholder selection callback or signing service.

Canonical Start passed with `verified_existing`, exit 0, helper `status: passed`
and doctor success. The selected executor remained reachable after the reported
04:27 UTC disconnection; actual read-only commands and a CostFlow-only pinned
intake fetch succeeded. Existing work and environment were preserved.

## The authentication implementation that exists

The verified nonsecret Signing V7 text reference is commit
`4c39068ff2e5691da20cebba5f959406b87b088d`, reconstructed tree
`d0fefbe9fdc7e544ed0f506cb06a5b475e2f1f72`. It came from the previously received
710990-byte text reference, SHA-256
`68b42a2c7aaf5257b0b830bce76b01fc1381a59c19f72d698ef607ddcfe9c780`.
All 39 transferable text files were rehashed against its manifest. This does not
claim possession of the original ZIP, official tar or two DER files. No actual
Signing repository/connector was accessed and no reference code was executed.

The existing authenticated acquisition is
`Get-CostFlowFixedSigningMetadata.ps1`, called by the fixed
`cloud-signing-fixed.yml` before private exposure and again before publication.
It reads actual CostFlow run/artifact metadata, Git source and workflow bytes,
current same-source CI/jobs and complete retained Signing workflow history through
bounded authenticated GitHub APIs. Its actual host, fixed tag, exact standing
authority hash and existing source/history custody are compulsory.

`fixed_signing_runtime/source_contract.py` validates that source/producer/CI
proof; `cloud_fixed_signing_runtime.py` binds the actual owner context and
standing authority, reconstructs original input and derives approval.
`qualified_intake()` pins CostFlow intake commit
`d32fc2f3047186a798e19dd55917cd991d84b211`, tree
`5fab76fd24a9e5c7946c7515a20f1f27735dfb8a`, and
`scripts/cloud_signing_input_inspection.py` SHA-256
`5b7e4ce002d54bdad4615476dfa62b39ce5fdeb99382b5211f90bdb08afd5547`.
Those exact CostFlow Git bytes were independently fetched/read and matched. The
intake parser verifies original product archive layout, unsigned CostFlow.exe and
SDK proof; it is not itself the authenticated API acquisition implementation.

The current wrapper selector calls only consistency validators over supplied
files. It neither acquires this authenticated proof nor authenticates an approval
issuer. It cannot be labelled an authenticated intake or complete chain.

## Why this fixed route cannot connect at the invocation boundary

1. **Target and message mismatch.** `cloud_fixed_signing.check_request()` accepts
   exactly six fields: build_run_id, artifact_id, source_commit, artifact_sha256,
   manifest_sha256, inventory_sha256. `verify_bytes()` requires the fixed inventory
   schema and exactly `sign_targets == ["CostFlow.exe"]`. Its intake/transport
   parsers read payload/CostFlow.exe from unsigned-product.zip. The live wrapper
   contract instead has a closed role, exact fresh request dependency bytes and
   one of ExecutionStub/Setup/FullSetup. Renaming a wrapper or adding role/dependency
   fields would violate the existing original-byte/scope contract. The earlier
   disabled producer/CI rebind explicitly retains the same EXE-only scope.
2. **Actual host mismatch.** Functional QA requires the actual
   justintanghx/CostFlow-Signing host and rejects PFX/SIGNING_* configuration;
   source-download credentials are removed before packing. Wrapper
   `verify_approval()` requires an actual CostFlow tagged owner context.
   The existing fixed owner/metadata reader instead requires Signing at fixed V7.
   Running local pwsh inherits the incompatible QA context and lacks native
   custody. Copying environment fields or matching approval JSON cannot change
   an actual host. The fixed owner is not an authorized three-role owner.
3. **Original producer and lifecycle mismatch.** Fixed intake requires a completed,
   successful original CostFlow producer run. Its V7 policy pins producer V6 and
   old CI; the future producer/CI rebind is disabled and still EXE-only.
   Newly generated wrappers occur inside the paused current Signing QA pack.
   They are not an already completed CostFlow producer's original product artifact.
   Existing Actions upload/download steps run around completed commands; simply
   inserting a result-file reader cannot publish and authenticate a fresh request
   while that same command is paused. Separate request transport and an accepted
   role-specific producer/owner route would be needed.
4. **Cross-run result/replay mismatch.** The existing fixed output publishes a
   product payload plus its fixed success receipts. The wrapper adapter requires
   its actual native context, wrapper export, exact per-role cleanup and durable
   claim/export markers at the owner's replay_root. Those remote state checks
   cannot be replaced by locally manufactured/copied marker files. A remote
   response must have an accepted authenticated envelope proving the new role,
   fresh request, native owner context and retained consumption state; the existing
   fixed message/result contract provides no such three-role envelope.

Consequently replacing only `_invoke`, or adding another supplied callback, would
leave authentication/host/lifecycle failures or falsely accept asserted cleanup.
The smallest genuine continuation needs an independently reviewed, still-disabled
fixed role-specific request/response and authenticated intake contract, including
its exact owner host/workflow/tag, original transport and remote consumption proof.
That is a change to the fixed target/authority/message boundary, not a reuse of V7
EXE authority. Per instruction this audit reports the contradiction before making
that scope change. No workflow, target, standing permission or credential access
was expanded, and no environment identity was fabricated.

## Exact inventory and validation

5704 changed six runtime source files: `cloud_wrapper_live_owner.py`, the public
PS launch barrier, wrapper checkpoint, Full Setup, packer, and
`cloud_wrapper_signing.py`. The last file gained **five lines** for non-consuming
`claim=None` preflight; claiming only the new owner module changed would be wrong.
Its existing consuming/observed claim behavior and current disabled native policy
were retained. Current runtime source is unchanged by this audit follow-up.

The two added tests reuse `test_cloud_wrapper_signing.py`'s three closed-role inert
fixtures. A matching forged Signing-host context still fails WRAPPER_CONTEXT
before a claim. Public preflight creates no claim and fails WRAPPER_REPLAY after
real fixture admission; the existing claim bytes remain unchanged. Related retained
live-owner/wiring tests cover request/source/role/artifact/old-CI mismatches, replay,
owner/native/Job cleanup failure and withheld final completion. Final focused gate:
**182 passed, 0 failures/errors/skips**, including the six new cases; Ruff passed.
These are consistency/rejection tests and explicit inert doubles, not live GitHub
intake, Windows/private signing, actual cleanup, installation or chain acceptance.

The supporting sourcehash audit records the actual reference and CostFlow source
pins. Existing executable sources, workflows, QA guard, native engine/policies,
Signing V7 reference and historical approvals remain byte-for-byte unchanged.
All current wrapper/native/tool execution authorizations remain false. No PR,
formal tag, Actions, actual signing, Secrets/PFX/token access or production action
was performed. Runtime/reference work is preserved; ordinary test output retains
its existing seven-day lifecycle.

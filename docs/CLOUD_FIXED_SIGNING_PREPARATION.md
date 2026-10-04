# PC-independent fixed internal signing entry — disabled source preparation

The independent branch now contains the complete fixed workflow path: read the
approved producer/artifact and retained signing history, download original bytes,
reconstruct and validate data, derive the request-bound approval, invoke the
namespaced bounded Root/prepared signer, require native byte/cleanup readback,
and upload only the internal signed payload/results. It creates no credentials,
changes no permissions/settings, accesses no Signing repository and dispatches
nothing during preparation. The workflow's literal gate is false, the standing
policy is false with empty producer/source allowlists, and the public authority
template is false with empty owner/code/native qualification pins.

The execution path can run after separately approved installation, standing
custody/authority and native qualification. There is no permanent preparation-only
throw. This is reviewed source preparation, not completed cloud signing or native
qualification. Existing one-batch code, its refs/receipts and canonical integration
documents remain unchanged. No broker, database, server, release or deployment is
introduced.

## Reviewed source and exact authority delta

Review source: CostFlow `f8b065f3fc413e1258d5f7f082dec8e764a409f0`, tree
`d2534dc8002251c23862a2188dfc2e6d5ca9348c`. Its v5 packet selects signer code
`86160a25186174b0e674ec81e7a42b0748412e72`, tree
`391e83323b69f2777ca1567345c9e163fa2509cf`, and intake code
`d32fc2f3047186a798e19dd55917cd991d84b211`, tree
`5fab76fd24a9e5c7946c7515a20f1f27735dfb8a`. Product source
`550d14fbfb4d90867b66c639fff75237c456020d` and producer workflow head
`09d0102fc618858f22056721b1a2ae3ac2055b41` have separate meanings.

`Publish-CostFlowSigningLaunch.ps1` also creates Git blobs/trees/commits, updates
Signing main and creates an activation ref. An Actions-only controller cannot
replace that installer. Installation/security changes remain a separate owner
operation; steady-state control needs no Git writes.

The new `scripts/fixed_signing_runtime/` namespace preserves the prepared signer,
bounded supervisor and targeted confirmation implementation from the pinned
signer. Its observer only changes the location of unchanged shared C# adapters.
The Root wrapper changes the signing ref to the fixed tag, checks request-bound
approval through the new CLI, queries complete fixed-workflow history immediately
before mutation, and delegates directly to the preserved prepared signer. Shared
Root/observer/confirmation C# files remain byte-identical to the pinned source.
The projected PE/SDK predicate function bodies remain identical to pinned intake;
only public diagnostic decoration is replaced by sanitized propagation. The
copied preflight adds the fixed tag to its explicit authority routes; its native
readback, timestamp, unchanged-file and exact-handle cleanup predicates stay
unchanged. `source-map.json` records this comparison for review.

## Fixed dispatch and data boundary

Only these six canonical strings are accepted. IDs are positive decimal signed
64-bit values, commits lower-case 40-hex, hashes lower-case 64-hex.

| Field | Bound value |
| --- | --- |
| build_run_id | Successful first-attempt approved CostFlow push producer |
| artifact_id | Original unsigned artifact and retained-history consumption key |
| source_commit | Approved product source, source ZIP comment and recipe/lock profile |
| artifact_sha256 | Raw provider artifact ZIP SHA-256 |
| manifest_sha256 | Canonical normalized inventory reconstructed from that artifact |
| inventory_sha256 | Canonical complete payload inventory SHA-256 |

Repository, workflow filename, API paths, fixed tag, code versions and sole target
`CostFlow.exe` are fixed. Inputs cannot choose commands, code, workflow/ref, URLs,
signing mode or executable paths. Values enter env/closed JSON, never shell text.
The two source code checkouts use literal reviewed commits, never source_commit.
Candidate archives are data: no product Python, app, installer or script is run.

`cloud_fixed_signing.py dispatch-plan` prints the unsent constant POST request.
It always reports execution/signing/release/deploy false; the plan grants no
native authority. Its preflight remains usable offline. The installed fixed
workflow uses `cloud_fixed_signing_runtime.py` for the actual adapter contract.

Normalized JSON uses UTF-8, sorted object keys, compact separators, no newline,
no NaN and sorted file/metadata rows. Its schema is
`costflow.fixed_signing_inventory.v1`, fields source/files/sign_targets/
transport_metadata; source has only commit/tree. The outer archive has exactly
unsigned-product.zip. Its complete inner payload/metadata inventory is checked
for paths, aliases, types, collisions, count/size/CRC/SHA limits before extraction.
One exact root CostFlow.exe is allowed, with no case variant/nested duplicate;
zero-byte non-native markers remain valid. Public source data must match the
approved version/Python/recipe/lock hashes; unsigned PE32+ x64 and absence of an
existing certificate table use the pinned parser. Original build identity,
main-byte hash and self-test receipts are read and verified as data.

The adapter derives internal-input.json and approval.json into fresh, literal
runner-temp children. The approval binds all six inputs, their fingerprint,
Signing run ID, standing authority hash, native adapter qualification hash,
complete inventory and derived manifest bytes. It keeps the native internal-test
schema solely as a compatibility format; the additional exact fixed_request and
fixed-artifact-request-v1 checks reject old one-time packets. It checks the live
SDK observation and the preserved native signing/readback/cleanup predicates.
No input or artifact can supply approval, signing code or source-read credentials.

## Standing authority and owner decisions

Code pins cannot be embedded in the same Git commit they identify. The public
standing packet is therefore provided by owner-managed
COSTFLOW_FIXED_AUTHORITY_JSON, with separate COSTFLOW_FIXED_AUTHORITY_SHA256 and
COSTFLOW_FIXED_WORKFLOW_SHA variables. The fixed workflow writes the packet using
CreateNew and verifies its SHA; the adapter rechecks its owner scope, workflow
and clean implementation commit/tree. These variables are not dispatch inputs.
The checked-in authority JSON is only a disabled template, not authorization.
This preparation does not create or populate variables.

The enabled standing policy requires all eight explicit authorizations together:
installation, controller PAT custody, source-read PAT custody, persistent PFX
custody, standing signing scope, native adapter qualification, acceptance of the
retained-history boundary, and resource budget. Blank attestations or unapproved
custody/signing/targeted confirmation fail. Prior batch approvals and historical
normal Root success never supply standing authorization.

| Credential | Custodian and narrow proposed permissions | Pending owner decision |
| --- | --- | --- |
| Dedicated controller PAT | Recovery Network secret, api.github.com; Signing only, Actions:write | Creation/custody, 90-day duration/rotation, all repository-level Actions powers |
| Separate source reader PAT | Signing Actions secret; CostFlow only, Actions:read + Contents:read | Persistent custody and fixed checkout/provenance/download paths |
| Existing leaf PFX/password | Dedicated Signing Actions secrets only | Ongoing retention and standing internal use; never copied into Recovery |
| Job GITHUB_TOKEN | Automatic Signing job token, Contents:read + Actions:read | Read-only fixed workflow history; no source PAT in native children |

Actions:write covers dispatch plus workflow enable/disable, reruns, cancellation
and deletion; it cannot be scoped to this one workflow. Host restriction is not a
GitHub endpoint permission boundary. Owner must review other Signing workflows,
writers/token access and cancellation/history risks. This task does not inspect
the excluded repository. [Workflow permissions](https://docs.github.com/en/rest/actions/workflows),
[run operations](https://docs.github.com/en/rest/actions/workflow-runs).
Actions:read downloads artifacts; Contents:read supports the two fixed private
source checkouts. [Artifacts](https://docs.github.com/en/rest/actions/artifacts#download-an-artifact),
[contents](https://docs.github.com/en/rest/repos/contents#get-repository-content).
The planner pins API version 2026-03-10, whose dispatch response supplies run ID.
A future controller validates/polls fixed endpoints and reads back on an uncertain
response; it does not automatically repeat POST.
[Dispatch response](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event).

## Consumption, cleanup and resource limits

The fixed ref may have many requests. Every retained earlier run for the same
artifact, including failure/cancellation, consumes that artifact. Changing hashes
or the fingerprint does not escape its consumption key. Different artifacts may
have independent first requests. Attempt must be 1; complete bounded history,
unique run IDs and exact current workflow/ref/code/actor identity are required.
History is read at intake, immediately before Root mutation, and before upload;
producer/artifact metadata is also read again before upload.

This is retained-history duplicate prevention. An Actions:write principal can
delete the records; no durable guarantee against deletion/loss is claimed. The
1000-run complete-history cap fails closed rather than truncating results. No new
ledger, database, broker or permission is added to resist malicious deletion.
One global concurrency group serializes signing, cancel-in-progress:false and no
automatic retry. Pending-run replacement/order and external cancellation remain
provider behavior. Cancellation/timeout never provides positive key/Root cleanup
or a replay allowance. [Concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

Owned Root/key/certificate context deletion, absence/baseline/store close and
buffer clearing remain unchanged. Before upload the adapter also requires the
Root receipt and successful stopped importer/observer supervisor. Failed readback,
unknown mutation or cleanup blocks every upload. The internal publisher chain
retains its explicit not-checked revocation status; TSA revocation stays online.
Public release/SmartScreen, abrupt termination cleanup, installation/upgrade and
product acceptance remain unqualified.

Limits: one standard windows-2025 job/attempt, 30 minutes (60 weighted minutes),
raw transport 249,561,088 bytes, unpacked 1 GiB/10,007 members, signed payload below
240 MiB with receipt headroom, one-day artifact retention and incremental $0
budget. Owner must approve current billing/free capacity, aggregate frequency and
provider $0/Stop controls; constants do not prove account-wide spending capacity.

## Validation and native pending

Offline tests exercise real small archives, approved future policy/context,
request-bound derivation and CLI, producer/SDK/PE checks, same-artifact failures,
byte/metadata tampering, unchanged non-target resources, truthful native-result
contracts and failure of key/certificate cleanup. Synthetic public signature
records test consistency only; they are not cryptographic/native qualification.
Source function/byte comparison and PowerShell AST parsing cover the adapter
wiring. Existing ownership/Root/observer/supervisor regressions remain applicable.

Next review is limited to the new namespace and fixed input/authority/history
adapter. Owner then installs/protects the fixed code and tag, approves the public
standing packet and credential/resource boundaries, and authorizes a hosted
Windows standing-route rehearsal including a second distinct artifact and repeat
rejection. Current one-time batch tests must finish independently. This source
preparation does not perform native signing, Signing reads, credential setup,
permission writes, dispatch, release or deploy, and does not claim the full chain
is complete.

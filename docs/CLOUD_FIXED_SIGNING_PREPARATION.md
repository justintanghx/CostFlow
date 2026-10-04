# PC-independent cloud signing entry — disabled preparation

This preparation separates cloud control from the existing one-batch owner
launcher. It creates no credentials, changes no permissions/security settings,
does not access CostFlow-Signing, and does not dispatch a run. The new workflow
is literal-disabled, has no Secrets references or signing step, and terminates
with an explicit blocked state if its preparation job is ever manually enabled.
The byte checker and dispatch planner are usable offline; an operational standing
native signer is still required before actual cloud signing.

The intended terminal is Recovery cloud → GitHub API → the already-operated
Signing repository's hosted Windows runner → bounded signing/readback/owned
cleanup → private signed artifact and public result. Once owner-approved setup
and native qualification are complete, PC files/processes are unnecessary for
dispatch or result polling. No broker, server, public release or deployment is
introduced. Repository writers and owners remain a trust boundary.

## Source review and why Actions-only cannot replace the batch helper

Reviewed CostFlow source `f8b065f3fc413e1258d5f7f082dec8e764a409f0`, tree
`d2534dc8002251c23862a2188dfc2e6d5ca9348c`. Its approved v5 launch actually pins
signer code `86160a25186174b0e674ec81e7a42b0748412e72`, tree
`391e83323b69f2777ca1567345c9e163fa2509cf`, and intake code
`d32fc2f3047186a798e19dd55917cd991d84b211`, tree
`5fab76fd24a9e5c7946c7515a20f1f27735dfb8a`. These differ from the product
source550d14fb and producer activation09d0102f. Build source, producer workflow,
signer implementation and entry workflow identities must never be conflated.

`Publish-CostFlowSigningLaunch.ps1` creates Git blobs, trees and commits, updates
Signing main, creates an activation ref, then dispatches. A PAT with only Actions
write cannot perform those Git writes. Those operations belong to a separately
approved initial installation; the future controller performs no Git write.

Two existing guards also prevent simply replacing literals with inputs:

- `cloud_internal_signing.py` binds the native inspection receipt, producer,
  complete inventory and CostFlow.exe hash to the single observed v5 batch.
- `Invoke-CostFlowCurrentUserRoot.ps1` fixes the v5 ref/workflow and requires the
  entire ref history to contain exactly one run. Its ownership/native cleanup
  controls must remain intact when a separately qualified standing authority
  adapter is added.

No existing workflow, Root/signing adapter, Windows guard, policy, approval,
receipt, consumed ref or canonical chain document is changed here. The new
preflight does not route a plan through the old one-time native approval and
does not imply that the current code can sign a second batch.

## Exact fixed input and code boundary

Only these six strings are accepted. Decimal IDs are canonical positive signed
64-bit values; commits are lower-case40hex and hashes lower-case64hex.

| Field | Meaning |
| --- | --- |
| build_run_id | Original approved CostFlow producer run |
| artifact_id | Original unsigned artifact; also the retained-history consumption key |
| source_commit | Approved product source in the manifest/Git source archive |
| artifact_sha256 | SHA-256 of the original provider artifact ZIP |
| manifest_sha256 | Exact bytes of the normalized inventory produced by the fixed trusted intake |
| inventory_sha256 | Canonical complete payload inventory |

The target repository, API host/path, workflow filename, protected entry tag,
signer/intake versions and sole signing target `CostFlow.exe` are fixed. No
command, source script, implementation commit, branch, workflow, URL, target
path or signing mode can be supplied. Inputs enter the workflow through env
values and JSON, never executable text. An input source archive is read as data;
its Python/app/installer/scripts are never imported or executed. The two fixed
CostFlow code checkouts from the reviewed source are trusted implementation
closures, never checkouts of the input product commit.

The Signing installation must include the reviewed helper, policy and its fixed
pure dependencies: `release_signing_preflight.py`, `package_content.py`, their
package initializers and byte attributes. These are part of the reviewed fixed
entry code. After installation, changing code/producer/source allowlists requires
another owner-reviewed version; the controller PAT cannot make that change.
The current allowlists are empty. Tests fill only synthetic, disabled copies.

`cloud_fixed_signing.py dispatch-plan` prints a single unsent POST description
for the constant workflow/tag. `preflight` additionally checks independent
producer/artifact observations, complete retained history, complete ZIP byte
coverage, source archive commitment and final hashes. It reuses retained ZIP
path/type/collision/CRC and inventory checks. The outer archive has exactly one
original unsigned-product.zip; every inner payload and metadata member matches
the hash-bound normalized manifest. There must be one exact root CostFlow.exe
and no second case variant/nested main. Zero-byte non-native resource markers
remain supported; native targets cannot be empty.

This is a consistency check, not authentication of locally supplied API JSON or
full source-tree/recipe/PE native qualification. The future fixed intake must
independently fetch provenance, validate its producer/source/recipe/lock/SDK/PE
contracts and create the normalized manifest from those same original bytes.
The present native intake remains valid only for its frozen v5 batch. The new
checker never sets execution/signing/release/deploy/durable-idempotency true.

## Credential and permission proposal — owner decision pending

| Credential | Proposed custodian | Selected repo/permissions | Required approval |
| --- | --- | --- | --- |
| Dedicated controller PAT | Recovery Network secret restricted to api.github.com | CostFlow-Signing only; Actions:write; no Contents/Secrets/Admin write | Cloud custody, 90-day duration/rotation/revocation and repository-wide Actions powers |
| Separate source reader PAT | Signing Actions secret; used by fixed checkout/API/artifact steps | CostFlow only; Actions:read + Contents:read | Persistent read-token custody/duration and exact usage paths |
| Existing leaf PFX/password | Dedicated Signing Secrets only | Existing owner-approved key and named signer | Separate ongoing retention/use approval; never copied into Recovery |

GitHub documents repository-level Actions write for dispatch, workflow
enable/disable, reruns, cancellation and run deletion. It is not permission for
only this workflow. Host restriction does not create a GitHub path restriction.
The proposed controller must use only the constant dispatch and readback paths,
but the PAT itself can affect other accessible Actions workflows and records.
Owner must review all Signing workflows/writers/token paths and accept or reduce
that exposure. Nothing here inventories the excluded repository.
[Dispatch/enable/disable permissions](https://docs.github.com/en/rest/actions/workflows),
[rerun/cancel/delete permissions](https://docs.github.com/en/rest/actions/workflow-runs).

Actions read is required for original artifact download, and Contents read for
the two fixed CostFlow checkouts. The source reader is not a controller/write
credential. No permission upgrade to the existing one-time reader or PFX use is
implicit. [Artifact download](https://docs.github.com/en/rest/actions/artifacts#download-an-artifact),
[repository content](https://docs.github.com/en/rest/repos/contents#get-repository-content).

The planner pins API version2026-03-10; the current official dispatch response
includes a run ID. A future controller must validate that response and poll only
fixed read endpoints. On response uncertainty it reads back before any decision;
it never repeats POST automatically. No real call is implemented or sent here.
[Dispatch response contract](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event).

## Once-per-artifact and resource boundaries

One global fixed-entry concurrency group, one job, attempt1 and no automatic
retry bound the proposed lane. Every retained earlier same-artifact run,
including failure/cancellation, consumes the artifact. Changing supplied hashes
does not change the consumption key. Incomplete/truncated/over1000 history,
duplicates, reruns and uncertain observations block. These are retained-history
semantics; Actions write can delete their evidence. They provide no durable
guarantee against history deletion or loss. The policy explicitly leaves this
boundary unaccepted. If that threat must be covered, owner must approve an
existing durable ledger or an additional protected GitHub persistence permission;
neither a new ledger service nor a new permission is implemented here.

`cancel-in-progress:false` does not prevent external cancellation, pending-run
replacement or guarantee dispatch order. The default concurrency queue retains
one pending run; another can replace it. Cancelled/uncertain work cannot authorize
replay or claim positive key/Root cleanup. The current preparation has no signing
or private material, so no cleanup qualification is inferred.
[GitHub concurrency semantics](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

The proposed lane caps one standard windows-2025 job at30min (60 weighted
minutes), original transport249,561,088 bytes, unpacked1GiB and10,007 members,
one-day artifacts and incremental budget$0. Owner must separately accept standing
run-frequency/aggregate limits, current billing readback and provider$0/Stop
controls. Per-run constants do not prove account-wide free capacity or constrain
other workflows accessible to the PAT. No larger runner or paid continuation is
authorized. Existing one-batch consumption and resources are unchanged.

## Concrete remaining work and missing approvals

1. Review/install an immutable version of this independent entry in Signing's
   default branch and create/protect its fixed tag; record its exact workflow
   commit and fixed dependency bytes. This requires a separate owner write and
   security-settings approval, not the proposed Actions-only controller.
2. Qualify a standing intake/authority adapter for the new contract. Keep the
   frozen signer ownership, exact-target byte readback, timestamp/native checks
   and positive Root/key cleanup. Replace the single-batch authority only after
   focused offline and separately authorized native qualification; do not spoof
   the old ref or relax its total-count guard. The new workflow has no such
   adapter/signing step, so its terminal remains blocked even if false is removed.
3. Owner approves all eight disabled authorization fields as one explicit batch:
   installation, controller/source-reader custody, PFX retention, standing
   signing scope, native adapter, history-integrity boundary and resources.
   Creating90-day PATs, storing values, granting Network secret access, changing
   settings or dispatching belongs to that later authorized task.

Offline evidence proves the new request/provenance/byte/duplicate contracts and
disabled boundary, not PC-independent end-to-end signing. No native run, key,
Signing read, upload, main/activation change, automatic release or deploy occurs.

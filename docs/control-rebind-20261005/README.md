# Producer v2 and Signing v4 owner update

The exact product candidate is `496184e3c614a442a3ec4809786f1a1796b07a9d`,
tree `56ca922373ab5cd1bfb504f86f1d367ca4e03a17`. Its CI workflow SHA256 is
`429451f3d3050a08fc5dd5793b267d2b987ee804e7ddd4e769930ed8c7c2ab68`.
PR#3 was advanced normally after product review and Linux A756/B1 verification;
CI run `37277861168`, attempt1, is the new qualification run. Producer and Signing
remain gated on the newest exact-source CI success, including all three jobs.

The frozen producer proposal is commit
`2cf21f064ffcd764b745c9b3d688182520bcbbd0`, tree
`10f9ba8514116380429fc3789b9e4e896d2cf001`, with the new immutable tag
`costflow-unsigned-generic-v2`. Workflow SHA256 is
`620cca3103386c8616e56185ef5f9a1be5d9ef901cde24989890cce6d494d747`;
policy canonical/raw SHA256 values are respectively
`9e991b613b4f6e172549fa14b94cb59e316487c29f7fdcd0b4da9701b3bd984c` and
`949d0b36344313f1e860c3e56019cf7f8326ec6c17a6b05babbeab9295e20cee`.
All fifteen control-file pins are in the manifest. The five frozen overlays
include the actual producer REF and its shared producer-branch validator.

The complete receiver proposal uses `costflow-signing-fixed-v4`, preserving the
already reported v3 and historical v1/v2. Its 37 exact files are in
`signing-complete37.zip`. Workflow SHA256 is
`036b8943a75f46cb929e72114f8ae2928cac55b0ed5537d6d5e1d5df1436f817`;
policy SHA256 is
`ee58350f0d61979c5901bfd721462c5ff5cc140230bb6655a6b52161c865fd16`.
Core REF, metadata reader, Root wrapper, shared authority preflight, source-map
hashes, producer code commit/workflow/ref, and required CI hash agree. Native
signer/private-profile code and safety predicates remain preserved; shared
preflight adds exact historical v3/new v4 routes and retains its exact
`expected_ref` comparison. This is an offline enabled-byte installation proposal:
the preparation checkout's workflows/policies remain disabled, no new tag has
been published by Recovery, and these bytes provide no execution authority.

## Owner preparation using the existing environment

Use the published preparation branch in a clean, separate owner checkout and
the existing Python/Git/owner tools. No Secret creation, access expansion, token
transfer, main update, activation-ref merge, or production operation is needed.
Both existing workflow registrations must already be active manual entries;
registration and default-branch contents remain unchanged. New tag names must
be absent. Preserve the approved, unconsumed batch and all existing histories.

The parent owner tool reads the current Signing registration with the existing
`registration` helper, then reads the v1/v2/v3 tags and confirms v4 is absent.
Save that registration JSON with `preserved_tags` containing the three exact
`{type: commit, sha: ...}` objects and `new_tag: null`. Fetch all 37 controlled
Git blobs into an ordinary ZIP using their entry object IDs, with exact names
and regular `100644` modes. No Secret values enter either input. The planner
checks the complete tree, all37 byte/blob identities, known qualified code after
reference-only v3 normalization, existing registration, import closure, and
unchanged unrelated entries. Unknown code changes stop before any write.

From the clean public preparation checkout, the archived packet can be used
directly. Its manifest SHA256 is
`86d05778aefdb486d247affe71ed1e8f9765c094bb10b4637ce6bd213cc06db4`.
For an independent reconstruction first fetch the preserved public producer v1
tag, then use the existing installer in its new offline mode:

```bash
git fetch origin refs/tags/costflow-unsigned-generic-v1
python -I -B scripts/install_fixed_signing_entry.py --mode RebindPackage \
  --repo /absolute/clean/owner-preparation \
  --output /absolute/fresh/reconstructed-packet
```

The deterministic identity/pins must equal the manifest. The object pack contains
only new producer objects relative to preserved v1. After verifying its SHA256,
the owner can import it without creating any ref:

```bash
git unpack-objects -r < docs/control-rebind-20261005/producer.objects.pack
git show --no-patch --format='%H %T %P' 2cf21f064ffcd764b745c9b3d688182520bcbbd0
```

Generate a concrete owner plan before any remote mutation. Substitute literal
owner-local paths and the current approved public batch/billing hashes; capacity
must be the current remaining free allowance and at least 320 conservative
units for the full CI/producer/Signing reservations. No old 350-unit phase cap
applies. Choose new output directories and do not overwrite evidence.

```bash
python -I -B scripts/install_fixed_signing_entry.py --mode RebindPlan \
  --package /absolute/owner-preparation/docs/control-rebind-20261005 \
  --manifest-sha256 86d05778aefdb486d247affe71ed1e8f9765c094bb10b4637ce6bd213cc06db4 \
  --baseline /absolute/fresh-owner-registration.json \
  --baseline-sha256 CURRENT_REGISTRATION_SHA256 \
  --baseline-archive /absolute/fresh-owner-controlled37.zip \
  --authorization-batch APPROVED_UNCONSUMED_BATCH_SHA256 \
  --billing-evidence-sha256 CURRENT_ZERO_SPEND_BILLING_SHA256 \
  --owner-available-weighted-minutes CURRENT_FREE_UNITS \
  --output /absolute/fresh/owner-rebind-plan
```

The resulting plan gives the exact Signing commit/tree, parent, complete tree
body, absent-tag creation body, unchanged default-branch identity, and producer
authority. Use the parent's already-authorized owner tools to create/read back
the exact blobs/tree/commit and new immutable tags, and patch the existing
`COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON` variable. Use POST for absent tags and
PATCH for existing variables; never force or move old tags/default branches.
Immediately before each write, recheck the saved baseline and tag absence.
After writes, read exact producer identity, all15 code hashes, workflow/policy,
tag and authority variable bytes; read exact Signing v4 identity/all37 files,
workflow/policy, new tag and preserved histories. This preparation does not
perform those private owner reads or writes.

## Bind the real artifact without changing the frozen commit

After CI37277861168 qualifies the exact source, dispatch producer v2 once with
only `source_commit` and the approved `authorization_batch`. Read its original
artifact plus all six fixed inputs and the bounded handoff; reject expired,
rerun, substituted, mismatched or failed/skipped evidence.

Use the saved owner plan, including its exact SHA256, to bind the actual artifact.
This second mode retains the already-frozen Signing commit/tree and approved
custody/confirmation; it never regenerates a different timestamped commit.

```bash
python -I -B scripts/install_fixed_signing_entry.py --mode RebindAuthority \
  --package /absolute/owner-preparation/docs/control-rebind-20261005 \
  --plan /absolute/owner-rebind-plan/owner-rebind-plan.json \
  --plan-sha256 FROZEN_OWNER_PLAN_SHA256 \
  --artifact-id ACTUAL_ORIGINAL_PRODUCER_ARTIFACT_ID \
  --output /absolute/fresh/artifact-authority
```

Patch/read back the existing four `COSTFLOW_FIXED_*` variables from `variables.json`,
using the original approved batch. Verify the emitted native-permission and
zero-spend hashes, full authority SHA256, exact implementation, and real artifact
scope together. The existing controller's `validate_authority`, actual runtime's
`check_authority`, and shared `verify_owner_authority(expected_ref=refs/tags/costflow-signing-fixed-v4)`
must all run against the same complete v4 checkout/documents before dispatch.
The controller companion must import that checkout's v4 modules; an old
preparation checkout's v1 core is not a substitute. Dispatch v4 once only after
every source, CI, authority, history, bytes and resource check succeeds.

## Verification and limits

The complete focused combo passed **203 tests, zero failures/errors/skips**.
Seven new-v4 serial cases execute the actual YAML command bodies with real
PowerShell/Python CLIs, policy reconstruction, shared preflight, private adapter
authorization, archives, publication gates and controller positive readback.
The positive path handles 3,106 files / 421,692,477 unsigned bytes. Six injected
cleanup/handoff failures block result upload and retain bounded diagnostics.
CI/API/SDK/PFX/native signing/TSA/Root observations are explicit offline models;
this evidence provides no native signing, hosted CI or release qualification.
The later real-artifact planner also passed a fresh Git identity/runtime check.

Limits remain CI110 raw job-minutes/170 units, producer40 minutes/80 units and
Signing30 minutes plus5 duplicate-control minutes/70 units. Aggregate artifact
reservation remains 464 MiB, one-day retention, no cache, $0 hard stop. The new
CI reservation is separate from its eventual measured billing. No producer or
Signing run has been dispatched by Recovery.

# Producer v2 and Signing v5 owner update

The exact product candidate is `496184e3c614a442a3ec4809786f1a1796b07a9d`,
tree `56ca922373ab5cd1bfb504f86f1d367ca4e03a17`. Its CI workflow SHA256 is
`429451f3d3050a08fc5dd5793b267d2b987ee804e7ddd4e769930ed8c7c2ab68`.
PR#3 was advanced normally after product review and Linux A756/B1 verification;
CI run `37277861168`, attempt1, is being monitored to its terminal state.
Its Linux A and Windows A steps have failed; original logs are pending job completion.
Producer and Signing remain gated on the newest exact-source CI success, including all three jobs.
The local Linux A747 plus independently verified Nginx9 union and native B1
are auxiliary evidence and do not replace the formal run.

The frozen producer proposal is commit
`859230873644f553745bf83efc204dd605796d66`, tree
`b3616d1ed48a4a31eec1f6c507b0b6813dca1299`, with the new immutable tag
`costflow-unsigned-generic-v2`. Workflow SHA256 is
`620cca3103386c8616e56185ef5f9a1be5d9ef901cde24989890cce6d494d747`;
policy canonical/raw SHA256 values are respectively
`857e1152d6c16945d06745e950a1a25cf3f4e3cc557854d2a256c234be1b9154` and
`529e6c8f534fd11c4aa314c454b242b0f3b466405608aa8139d31733e160079c`.
All fifteen control-file pins are in the manifest. The five frozen overlays
include the actual producer REF and its shared producer-branch validator.

The complete receiver proposal uses `costflow-signing-fixed-v5`, preserving the
installed v4 and historical v1/v2/v3. Its 37 exact files are in
`signing-complete37.zip`. Workflow SHA256 is
`d2739f884873f3a7b7a5e271f174b5c632dae7b0666dd3f65fe35bc2a8fb0db6`;
policy SHA256 is
`87e10df63c7eecedc94f5a0c5abd12c6cb001af226b8de047525bc620aa44c18`.
Core REF, metadata reader, Root wrapper, shared authority preflight, source-map
hashes, producer code commit/workflow/ref, and required CI hash agree. Native
signer/private-profile code and safety predicates remain preserved; shared
preflight adds exact historical v3/v4 and new v5 routes and retains its exact
`expected_ref` comparison. This is an offline enabled-byte installation proposal:
the preparation checkout's workflows/policies remain disabled, no new tag has
been published by Recovery, and these bytes provide no execution authority.

The historical v4 proposal at `docs/control-rebind-20261005` and preparation
head `12d316826e2a919a17d837dbefee1dc0acfd1ae1` remains unexecuted and
superseded. The actual installed v4 is a different owner-confirmed implementation;
its tag must never be moved or occupied by the old proposal. Recovery has not
obtained the complete private owner baseline; final Signing v5 commit/tree remains pending
fresh registration and all37 original bytes. Offline v4 fixtures test the
planner but do not establish the actual private repository state.

## Owner preparation using the existing environment

Use the published preparation branch in a clean, separate owner checkout and
the existing Python/Git/owner tools. No Secret creation, access expansion, token
transfer, main update, activation-ref merge, or production operation is needed.
Both existing workflow registrations must already be active manual entries;
registration and default-branch contents remain unchanged. New tag names must
be absent. Use the new reserved batch
`d7a3afb348bc13a969d52fc81bb55073db87538d0c84e4a49a7d58d09d558053`
and preserve all historical batches and receipts. The old batch
`316ecbe0fb56c7bfb89b7d62426400053f3738ca04b25324181cb83cc9a05e81`
is consumed and artifact `11285802911` is expired; neither may be reused.

The parent authenticated native owner browser freshly confirmed main/tag v4
commit `181cc0703fece4a6dbe187c068a3945497b437bc` and the absence of v5
at07:54UTC. The four preserved tags were v1=`5d2967db2e70b2f89f5381554409a691b757a5e5`,
v2=`a7086a9305e18471a106773bd97844c955284cee`,
v3=`e0d180838acc7c4504d7a6c2e9ceb22ddc271290`, and v4 as above.
At07:57UTC, the existing authority variable reported implementation tree
`7e41ee01d2d6cf33d8513e2038b8bdfe5fd8d9ae`; this is not yet independent
Git-object verification. No active Signing runs were observed. The parent
owner tool must now obtain the complete current Signing registration with the existing
`registration` helper, then reads the v1/v2/v3/v4 tags and confirms v5 is absent.
Save that registration JSON with `preserved_tags` containing the four exact
`{type: commit, sha: ...}` objects and `new_tag: null`. Fetch all 37 controlled
Git blobs into an ordinary ZIP using their entry object IDs, with exact names
and regular `100644` modes. No Secret values enter either input. The planner
checks the complete tree, all37 byte/blob identities, known qualified code after
reference-only v4 normalization, with the closed historical preflight routes, existing registration, import closure, and
unchanged unrelated entries. Unknown code changes stop before any write.

From the clean public preparation checkout, the archived packet can be used
directly. Its manifest SHA256 is
`e786270de8cc2478ebdfa97c0fbd71c6ccd44a970455dab30d76c0aceb1f6e0a`.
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
git unpack-objects -r < docs/control-rebind-v5-20261005/producer.objects.pack
git show --no-patch --format='%H %T %P' 859230873644f553745bf83efc204dd605796d66
```

Generate a concrete owner plan before any remote mutation. Substitute literal
owner-local paths and the current approved public batch/billing hashes; capacity
must be the current remaining free allowance and at least 320 conservative
units for the full CI/producer/Signing reservations. No old 350-unit phase cap
applies. Choose new output directories and do not overwrite evidence.

```bash
python -I -B scripts/install_fixed_signing_entry.py --mode RebindPlan \
  --package /absolute/owner-preparation/docs/control-rebind-v5-20261005 \
  --manifest-sha256 e786270de8cc2478ebdfa97c0fbd71c6ccd44a970455dab30d76c0aceb1f6e0a \
  --baseline /absolute/fresh-owner-registration.json \
  --baseline-sha256 CURRENT_REGISTRATION_SHA256 \
  --baseline-archive /absolute/fresh-owner-controlled37.zip \
  --authorization-batch d7a3afb348bc13a969d52fc81bb55073db87538d0c84e4a49a7d58d09d558053 \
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
tag and authority variable bytes; read exact Signing v5 identity/all37 files,
workflow/policy, new tag and preserved histories. This preparation does not
perform those private owner reads or writes.

## Bind the real artifact without changing the frozen commit

After the newest exact-source full CI qualifies the source, dispatch producer v2 once with
only `source_commit` and the approved `authorization_batch`. Read its original
artifact plus all six fixed inputs and the bounded handoff; reject expired,
rerun, substituted, mismatched or failed/skipped evidence.

Use the saved owner plan, including its exact SHA256, to bind the actual artifact.
This second mode retains the already-frozen Signing commit/tree and approved
custody/confirmation; it never regenerates a different timestamped commit.

```bash
python -I -B scripts/install_fixed_signing_entry.py --mode RebindAuthority \
  --package /absolute/owner-preparation/docs/control-rebind-v5-20261005 \
  --plan /absolute/owner-rebind-plan/owner-rebind-plan.json \
  --plan-sha256 FROZEN_OWNER_PLAN_SHA256 \
  --artifact-id ACTUAL_ORIGINAL_PRODUCER_ARTIFACT_ID \
  --output /absolute/fresh/artifact-authority
```

Patch/read back the existing four `COSTFLOW_FIXED_*` variables from `variables.json`,
using the new reserved batch above. Binding waits for the new original build artifact. Verify the emitted native-permission and
zero-spend hashes, full authority SHA256, exact implementation, and real artifact
scope together. The existing controller's `validate_authority`, actual runtime's
`check_authority`, and shared `verify_owner_authority(expected_ref=refs/tags/costflow-signing-fixed-v5)`
must all run against the same complete v5 checkout/documents before dispatch.
The controller companion must import that checkout's v5 modules; an old
preparation checkout's v1 core is not a substitute. Dispatch v5 once only after
every source, CI, authority, history, bytes and resource check succeeds.

## Verification and limits

The complete focused combo passed **204 tests, zero failures/errors/skips**.
Seven new-v5 serial cases execute the actual YAML command bodies with real
PowerShell/Python CLIs, policy reconstruction, shared preflight, private adapter
authorization, archives, publication gates and controller positive readback.
The positive path handles 3,106 files / 421,692,477 unsigned bytes. Six injected
cleanup/handoff failures block result upload and retain bounded diagnostics.
CI/API/SDK/PFX/native signing/TSA/Root observations are explicit offline models;
this evidence provides no native signing, hosted CI or release qualification.
The later real-artifact planner also passed a fresh Git identity/runtime check.
A final two-case owner-planner check passed after adding the source-map baseline
hash guard; it covers actual v4 route shapes, occupied v5 rejection, stale map
rejection, unchanged unrelated bytes and later artifact identity binding.

Limits remain CI110 raw job-minutes/170 units, producer40 minutes/80 units and
Signing30 minutes plus5 duplicate-control minutes/70 units. Aggregate artifact
reservation remains 464 MiB, one-day retention, no cache, $0 hard stop. The new
CI reservation is separate from its eventual measured billing. No producer or
Signing run has been dispatched by Recovery.

# Owner installation and bounded acceptance

The owner approved the fixed Signing workflow, the two repository-scoped,
revocable fine-grained PATs with **No expiration**, persistent PFX/password
custody, and the bounded acceptance. Secret values belong in the owner's secure
GitHub/Recovery UI; this helper neither reads values nor creates credentials.
PAT A is `COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN`, Signing-only Actions write and
Metadata read, held by Recovery. PAT B is `COSTFLOW_FIXED_SOURCE_READ_TOKEN`,
CostFlow-only Actions/Contents read and Metadata read, held in Signing secrets.
The owner's existing `gh` login installs code and public variables. Its existing
permissions are separate from A/B; the helper creates no grant or app connection.

CostFlow's checked-in workflow and policy remain DISABLED. The enabled template
under `scripts/fixed_signing_installation/` is a data file, never an Actions
workflow in CostFlow. Its 37-file candidate installs only into
`justintanghx/CostFlow-Signing`. All native readiness and promotion flags remain
false. Preparing or installing this candidate does not qualify native signing.

The installed v1 entry needs the [compressed result correction and update
plan](CLOUD_FIXED_SIGNING_ARCHIVE_FIX.md). This source correction does not update
Signing or move its existing tag. The initial installer below deliberately
refuses an existing registration; it is not an upgrade command.

The integrated candidate replaces the previous `0d605f42` owner delivery for
installation. Three runtime readers, outer policy, source-map and one workflow LF
attribute rule changed; the
37-file membership, frozen native signer/intake predicates, enabled signer
workflow and public certificates did not. Its policy already binds the exact
offline generic producer candidate and current CI route described in
[source defaults](CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md). The previous owner
candidate `764e5992b604f5a53dbaf48a8a99c788985b93cd` and plan SHA `9a0beb044…`
must not be installed with this revision. Run a fresh Check on the final package;
the actual Signing commit/tree and plan hash will change. Old download bytes
remain preserved. Native acceptance of the original artifact can proceed after
this one consistent installation without waiting for a generic cloud build.

## Exact owner-local sequence

Use the reviewed source checkout's `scripts/install_fixed_signing_entry.py`.
Owner controls require Python 3.12 or later; Python 3.14.4 can run these controls.
The installed Windows signer and unsigned build retain their Python 3.13.7 target.
The owner import guard includes `_compression`, which the 3.14 catalog removed
but the installed 3.13 signer still imports through zipfile/bz2/lzma. The reviewed
new control therefore needs no separate catalog-union workaround. Python 3.11
does not provide the required `Path.is_junction` API. `Package` is offline and accepts only a
clean exact source commit/tree. It creates `fixed-signing-enabled.zip` and the
37-file `candidate-manifest.json`, retaining the disabled carrier alongside it.
Only the installed workflow and outer policy change execution state. Frozen
private signing, C# ownership, intake, public Root and diagnostic code retain
their reviewed bytes. LF rules cover the owner template on Windows.

```text
python scripts/install_fixed_signing_entry.py --mode Package --repo ABSOLUTE_CLEAN_SOURCE --commit EXACT_SOURCE_COMMIT --tree EXACT_SOURCE_TREE --output ABSOLUTE_NEW_PACKAGE
python scripts/install_fixed_signing_entry.py --package ABSOLUTE_NEW_PACKAGE --manifest-sha256 EXACT_MANIFEST_SHA256 --artifact-id 11285802911 --authorization-batch NEW_APPROVED_64_HEX_BATCH --owner-available-weighted-minutes CURRENT_AVAILABLE_WEIGHTED_MINUTES --output ABSOLUTE_NEW_CHECK
```

The second command defaults to **Check**. It uses read-only owner `gh` calls to
capture the private repository identity, default branch commit/tree, all workflow
registrations, the fixed tag, four public variables and presence of the three
required secret **names**. Existing tag/entry/public variables stop this initial
installer; it does not update an already-installed version. Active existing
workflows must have a single canonical `workflow_dispatch` trigger; additional,
ambiguous, quoted, merged or duplicate event keys stop installation. This avoids
triggering another workflow when writing the default branch or tag.

Check preserves unrelated tree entries and existing attribute rules. It adds
missing LF rules; a conflicting attribute rule stops rather than silently
changing it. Known Python namespace initializers, import/native-loader/bytecode
aliases, and Windows case collisions that could execute preserved code outside
the reviewed closure stop Check and Install before any write. Ordinary unrelated
code/data remains preserved; this guard does not delete files or expand the 37.
Check emits `installation-manifest.json` with the final 37 files,
`installation-plan.json` with existing/candidate blob IDs, a **fully bound**
`authority.json`, `policy.json`, `native-permission.json`, and
`zero-spend-allocation.json`. The Signing commit/tree depend on the actual
Signing baseline, so they are computed here before any remote write; they are
not guessed from the CostFlow source commit. Commit metadata is fixed in this
plan, allowing Git object hashes to be checked independently.

No hand-written JSON or second approval packet is required. The owner supplies
the current available free weighted minutes as a scalar: at least **70**,
covering 30 Windows minutes for signing plus 5 for the duplicate. This is an
explicit owner capacity attestation, not a fabricated provider billing readback.
Do not supply paid capacity or enable spending to satisfy it. The first native
job retains its exact 60-weighted-minute approval ceiling.

Review the plan/manifest hash and invoke the approved installer:

```text
python scripts/install_fixed_signing_entry.py --mode Install --package ABSOLUTE_NEW_PACKAGE --manifest-sha256 EXACT_MANIFEST_SHA256 --plan ABSOLUTE_NEW_CHECK/installation-plan.json --plan-sha256 EXACT_REVIEWED_PLAN_SHA256 --output ABSOLUTE_NEW_INSTALL_RECEIPT
```

Install first re-reads the entire registration baseline. It creates inert Git
blobs/tree/commit and verifies their exact predicted IDs. Before **each** public
variable, immutable tag or default-branch write, it compares a fresh readback to
the baseline plus its own verified writes. It writes the four public variables,
creates `costflow-signing-fixed-v1` once, and registers the enabled workflow by a
non-force default-branch fast-forward last. It reads back complete installed
commit/tree/tag/variables and the active workflow registration. It never touches
CostFlow main/integration branches, dispatches, releases, secrets, app scopes,
server settings or grants.

If a write fails or its response is uncertain, **stop**. Preserve the output
directory and inspect exact remote objects/variables/refs with the owner login.
There is no blind retry or automatic rollback/tag rewrite. Inert objects have no
ref and do not activate the workflow; variables/tag can be partially created.
Do not re-run Install against a changed registration or fabricate a new baseline
to bypass the stop. Reconcile the recorded plan and actual state before a
separately reviewed completion. Workflow registration propagation can make a
final readback stop after successful installation; this is uncertainty, not a
native pass, and requires owner readback rather than a second installation.

## Controller: 30 minutes plus at most 5 minutes

Deliver `request.json` with **all six** fields and their derivation/provenance.
Preserve the normalized manifest when available. The [exact request and generation
rules](CLOUD_FIXED_SIGNING_ARCHIVE_FIX.md#six-field-request-delivery) are supplied
for artifact11285802911. The installation candidate/plan manifest SHA is a
different document and must never be used as the dispatch manifest SHA.
Prepare the fields from the **fresh** source artifact metadata
and authenticated normalized manifest; keep the old producer run/artifact as
data for a new batch. `11285802911` was observed with expiry
`2026-10-04T22:06:48Z`; its presence/digest/expiry must be read again before use.
There is no old-run retry or new producer/CI required for that qualified legacy
acceptance exception.

```text
python scripts/cloud_fixed_signing_controller.py --request REQUEST_JSON --policy ABSOLUTE_NEW_CHECK/policy.json --authority ABSOLUTE_NEW_CHECK/authority.json
python scripts/cloud_fixed_signing_controller.py --mode Run --request REQUEST_JSON --policy ABSOLUTE_NEW_CHECK/policy.json --authority ABSOLUTE_NEW_CHECK/authority.json --output ABSOLUTE_NEW_ACCEPTANCE_OUTPUT
```

Controller **Check** is offline, ignores all credentials and reads only local files.
Explicit **Run** reads only Recovery PAT A's named environment variable; never
pass B/PFX/password to the controller. No run is dispatched in preparation.
The first dispatch has a monotonic 1,800-second deadline including queue,
setup and result download/verification. The duplicate is a **new dispatch** of
the same six fields and batch with at most another 300 seconds and an aggregate
2,100-second cap. Ten seconds are reserved for cancellation/readback, so a run
may be stopped earlier. Failure, unknown dispatch or missing/negative cleanup
prevents the duplicate. A dispatch POST is never retried: a current API response
must identify the exact run; an uncertain response is reconciled by bounded,
read-only history and cancels only a uniquely proven matching new run. An
unresolved response remains unknown.

The corrected workflow compresses the signed payload and 13 public receipts
directly into one `costflow-fixed-result.zip`, then uploads only that file at
compression level 0. There is no raw staging copy. The controller verifies the source
request, public authority, exact entry implementation, every payload byte,
private/native cleanup, Root ownership cleanup and supervisor termination using
the shared frozen validators. Downloads use the fixed GitHub API endpoint;
artifact redirects are restricted to GitHub's production artifact Azure host,
with no Authorization/cookie forwarded and no signed URL logged. Aggregate
upload and download is capped at 240 MiB, including the Actions wrapper and
duplicate diagnostic. Extraction has a separate 1 GiB aggregate bound and
requires its declared bytes plus 64 MiB free disk. Retention is one day. Neither
compression nor this correction qualifies the original input/native execution.

The duplicate must fail at authenticated history before preparation/signing.
The template maps only the frozen `FIXED_ARTIFACT_ALREADY_CONSUMED` reason to
the public `FIXED_ARTIFACT_REPLAY` receipt. The original C9 diagnostic remains
unchanged, separate from this typed public receipt. The controller requires
missing private/native/Root snapshots, skipped PFX-bearing steps and no signed
artifact. A failed/cancelled first run never qualifies cleanup. Results are
read-only observations, not automatic authority promotion. Keep
`native-pending` until the real Windows positive and duplicate receipts pass
independent review for this exact installed identity.

The generic producer/CI work is specified separately in
`CLOUD_GENERIC_PRODUCER_CI_HANDOFF.md` and can proceed independently.

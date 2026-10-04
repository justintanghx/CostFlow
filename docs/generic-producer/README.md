# Current-source unsigned producer — disabled preparation

The current C handoff repair starts at integrated source
`c133830ca82cbf96c65db3b52fe07262eb0ed6b5`, tree
`2bbb1dee3277c1d58a1d1e0cf1318d3be823a5c7`. The reviewed source-contract integration
is already present; this repair changes producer delivery and bounds its required CI. The final
publication record beside this document binds all controls to real Git source.

[FROZEN_INSTALLATION.json](FROZEN_INSTALLATION.json) is preserved historical
evidence: `4100ed969bd00b59d5f8d3408226103486334bc4` was explicitly object-only,
with `refs_created=false`, `remote_writes=false` and `installed=false`. Its
referenced 13,812-byte offline ZIP was not committed. Authenticated CostFlow
reads originally returned no commit for that SHA because it had no published ref.
This repair reconstructed its exact tree/348-byte commit and all 15 controls from
the frozen parent/overlays. The disabled preparation carrier makes that original
source reachable without installing its runnable tag. See the current publication
record for API readback; the historical JSON is not rewritten.
New delivery code changes the workflow and control
fingerprints; the controller must bind the published final candidate before
initial producer registration. An installed Signing ref is never rewritten by
this repair. Existing owner custody and native acceptance approval remains in
force; no private bytes are needed here.

交付目标是让团队提交一个新的产品 commit 后，复用同一个已审阅的云端构建入口，
自动核对源码、已有 CI 和产物，再把六个公开标识交给固定签名入口。用户不需要为
每个产品 SHA 改 Python、workflow 或签名配置。当前交付保持关闭，未运行云端 CI。

## Owner decisions, once the candidate is ready

1. **Approve one concrete installation and $0 validation packet.** The reviewed
   source-contract integration is present. The team refreshes affected installation
   and authority hashes and freezes the final producer code, workflow, policy,
   fixed entry and exact batch. The packet must include current quota/storage
   evidence and a fail-before-spend boundary. Installation includes default-branch
   workflow registration and immutable `costflow-unsigned-generic-v1` entry; this
   preparation branch does not install either. No per-product code edit is needed.
2. **Retain the approved custody and trust scope.** The existing
   [owner handoff](../CLOUD_SIGNING_HANDOFF.md) and valid parent-recorded owner
   approvals remain authoritative; this repair does not ask to repeat them. Existing
   certificate/PFX presence does not establish PFX encryption, internal identity,
   possession, signing, timestamp/readback or owned cleanup. No private values are
   requested here. An internal CA requires the intended Windows trust target to be
   covered by explicit approval; a newly selected target needs its own approval.
   Runner trust does not establish recipient trust. Internal
   signing does not establish public SmartScreen reputation. The signing-repository
   credential probe is a separate owner-local diagnostic, not permission to expand
   PAT scopes or add the Signing repository to the Codex App.

The integration owner can combine installation and one bounded unsigned validation
for approval after the packet is complete. Private custody/trust authority remains
distinct. Changing the installed Signing v3 `e0d18083…` requires a newly reviewed
immutable version/ref and matching acceptance authority; never rewrite its tag.

## Fixed controls and product data

`scripts/generic_producer/producer.py` adapts existing `cloud_dev.py`,
`cloud_unsigned_product.py`, Velopack tooling and the source/intake validators.
It does not copy their build or packaging recipes. A separately frozen producer
commit/tree supplies control code, native profile and tool identities. An input
`source_commit` supplies the product commit/tree, version, Python, seven lock
files, lock-manifest digest and recipe bytes through authenticated literal GitHub
API paths. Product and producer SHAs may differ. The old v5 workflow and closed
legacy acceptance tuple remain unchanged; a historical v5 pass does not qualify a
new product source.

The fresh unsigned Windows job builds the approved source and permits the existing
bounded frozen CLI `CostFlow.exe --self-test`. It does not run the interactive app
or an installer. This clarifies the source handoff's broader phrase “no application
execution”: the retained build self-test is an explicit execution exception.
Product recipes execute only in the unsigned build environment. The same Windows
user is not a sandbox against arbitrary owner CI-qualified source. The signing
runner treats source archives/recipes as data and executes installed trusted code
only; it does not build or import the requested product.

The controller always starts the setup-python base interpreter with `-I -B`.
Before importing controls it verifies all 15 raw code pins, local commit/tree,
including ignored/untracked files, and rejects extra namespace initializers and
bytecode caches. Venv metadata/PyInstaller/self-test children run after temporary
token removal. Only the literal PyInstaller command and frozen self-test command
are admitted by the build adapter. Module bindings, cwd, argv and credentials are
restored in `finally`. These checks are integrity controls, not process isolation.

## Real CI contract

The proposed `.github/workflows/ci.yml` raw SHA-256 is
`0e627c5138851fe4c526d5736f3d411e75ea3a5b16a376828cc65e5cdead8f26`.
The parent-read installed Signing v3 `e0d180838acc7c4504d7a6c2e9ceb22ddc271290`
still pins the historical CI `de16ed9d…` and producer `4100ed…`/`8fbd0057…`.
It cannot accept the new producer until a reviewed immutable Signing rebind.
Required jobs are `windows-checks`, `postgres-linux`, `postgres-coverage`.
The newest run for the exact product SHA must be complete/successful, attempt 1,
owner-triggered and nonfork, with all three successful jobs on that SHA.
An older green run cannot mask a newer failure or rerun.

Accepted routes are main/master `push`, or a current open/unmerged owner PR from
`cloud/generic-product/*` in the same repository to main/master. Authenticated
current PR head/ref, run summary, run SHA and job SHA must agree. No arbitrary
`cloud/*` push qualifies. Actual GitHub PR run/job head identities must be checked
in the future cloud validation: a merge SHA mismatch fails closed.

## Artifact and resource contract

The producer has exactly two data inputs: `source_commit` and the approved
64-character `authorization_batch`. It yields the original
`costflow-unsigned-product` artifact plus one bounded
`costflow-unsigned-signing-inputs` sidecar, both with one-day retention, and these
unchanged fixed signer inputs:

| Input | Meaning |
| --- | --- |
| `source_commit` | Requested product commit, independent of producer code |
| `build_run_id` | Successful original producer run, first attempt |
| `artifact_id` | Original artifact API ID |
| `artifact_sha256` | GitHub outer transport digest, verified against upload/API |
| `manifest_sha256` | Complete normalized signing manifest, including source identity and metadata |
| `inventory_sha256` | Complete payload file inventory digest |

The separate `inner_transport_sha256` describes the inner `unsigned-product.zip`;
it cannot substitute for `artifact_sha256`. The inner ZIP reserves 1,024 bytes for
the upload envelope: inner cap 209,714,176 B, outer API cap 209,715,200 B (200 MiB,
strictly below the new-artifact 238 MiB boundary), upload reservation 202 MiB.
The retained pack/readback reopens every member, proves the
complete payload/metadata inventory and archived source commit/recipe digests,
and emits no signed/release-qualified claim. The post-upload step checks the sole
original API artifact ID/name/digest/size/run/code SHA before emitting the handoff.
The first API readback still requires exactly one original artifact. It writes
`request.json` with exactly the six fields above, `normalized-input.json` with
the complete payload inventory and all seven transport metadata rows, and the
existing public `handoff.json` receipt. JSON uses canonical compact UTF-8,
sorted keys and no trailing LF. The original archive shapes remain unchanged;
the sidecar is not a replacement signing artifact.

The three files have a combined 2 MiB bound with 1,024 bytes reserved for their
upload ZIP. Local files are read back and cannot overwrite an existing directory.
After the sidecar upload, `handoff-readback` reauthenticates the same batch/source,
rehashes the original transport, verifies the three local files, and requires
exactly the two artifact names, unique IDs, upload/API digests, size caps and
matching producer run/code identities. Extra, expired or substituted artifacts
stop the job. Its final public `delivery.json` includes the small artifact's
identity; the already-uploaded sidecar receipt remains unchanged.
The signer must independently require the producer's terminal successful run.
The team can fetch the small sidecar, verify its API digest/CRC/member allowlist
and normalized hashes, and supply the generated request without asking the owner
to fill hashes or download the full unsigned payload.

The checked-in workflow has a literal false gate; policy `enabled` and all four
authorizations are false. Future immutable code uses the public
`COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON` authority variable for the reviewed
implementation commit/tree, workflow/policy fingerprints, quota evidence and exact
batch. No variable, tag, workflow registration or security setting was changed.
Canonical policy hashing uses sorted compact UTF-8 JSON, distinct from a pretty
printed file's raw hash.

One producer job is capped at 40 minutes, one attempt, one pack/no patches, with an
80-unit conservative Windows resource reservation. Primary upload reservation
is 202 MiB plus at most 2 MiB for the sidecar; no new cache is created. API reads have a 90-second
deadline, 262,144 B JSON cap and complete bounded pagination. Retained workflow
history is capped at 1,000 unique runs. Canonical batch titles prevent failed,
cancelled, rerun or different-product replay under the same batch. A new approved
batch can reuse the immutable entry; it never silently retries an old batch.
Deleted history is not detectable from the Actions list, so retained-history
integrity remains an explicit owner boundary, not a claimed paid environment gate.

The [cloud validation proposal](cloud-validation.proposal.json) separates the
actual product CI from the producer and from the 35-minute native signing batch.
The bounded candidate has 90-minute Windows, 15-minute Linux and 5-minute coverage
caps; Python is pinned to the required 3.13.7 and new pip caching is disabled.
The existing CI report producer snapshots and hash-checks complete reports before
upload: Windows 16 MiB / Linux 4 MiB reservations, each with 1 MiB ZIP headroom,
256 files / 512 entries, one-day retention. Oversize/aliases fail without clipping;
the original C partition/coverage predicates and three jobs remain intact.
Historical run 34635169952 took 76m50s / 3m25s / 12s. It supports timeout sizing
only; it does not qualify the new source. CI reserves 200 conservative review
units; these are not billing multipliers. Private compute and shared storage must
be read back before promising $0. The local read-only billing call was Forbidden;
the parent also reported billing 404, so no remaining allowance is known.
See [GitHub workflow timeouts](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idtimeout-minutes),
[manual workflow registration](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch),
and [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions).

The source-550 exact-SHA query returned zero CI runs. Changing CI creates the new
[bounded product candidate](BOUNDED_CI_CANDIDATE.json)
`48cf9d3f3347b99dac976fbfd0a19cf259b1af56`, tree
`7ecd52fe11e7ad269f037af39d24b4d2265e3917`: only CI, its existing report helper
and its tests change. Application, packaging recipes and all locks remain byte
identical to `550d14fb…`; the new candidate still needs its own real CI.
The preparation branch has no push trigger and the final product HEAD has no
CI skip directive, so a later approved owner PR can run the required checks.
The prior skip-marked preparation commit remains history only.
See [GitHub's commit-message skip rules](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs).
A new artifact cannot inherit the deleted legacy artifact's exception.
One CI (90/15/5), producer (40) and separately approved native batch (35) reserve
185 aggregate job minutes / 350 conservative review units. This is not elapsed
time or a bill. CI + producer reserve 224 MiB; with a parent-confirmed native
240 MiB result envelope, peak overlapping reservation is 464 MiB (486,539,264 B),
all one-day retention, zero new cache. Account storage is shared; current free
headroom and existing artifacts still need the parent's $0 check. Any timeout,
cap or quota failure stops; no automatic retry or paid fallback. The consumed v5
approval is not the new batch. Existing valid custody/trust approval is carried
forward only within the parent's confirmed scope.

After the parent freezes the matching code/policy/authority and registers the
immutable entry, the one execution endpoint is
`POST /repos/justintanghx/CostFlow/actions/workflows/cloud-unsigned-generic.yml/dispatches`,
with ref `costflow-unsigned-generic-v1`, source commit
`48cf9d3f3347b99dac976fbfd0a19cf259b1af56` and the fresh review nonce in
[dispatch.request.proposal.json](dispatch.request.proposal.json), after the parent
approves that exact batch. This file is a proposed request body, not authorization.
The 185-minute envelope reserves exactly one product CI run. A future approved
default-branch registration must use a reviewed `[skip ci]` commit to avoid an
additional main CI run; manual dispatch is unaffected by that message directive.
If registration or any other write will trigger extra CI, stop and re-budget it.
No request is sent by this preparation. Use an existing authorized CostFlow
Actions-write client or the owner's GitHub workflow UI; do not broaden the
Signing-only controller PAT or the source-read-only PAT by assumption.

[HANDOFF_REBIND.json](HANDOFF_REBIND.json) lists every changed producer control,
workflow, CI, source/tree and policy binding for the parent's single review.
The six real artifact fields are generated after the fresh producer succeeds;
no owner hash entry, Signing edit, CI activation or secret operation happens here.

## Review evidence and remaining acceptance

The new [HANDOFF_VALIDATION.json](HANDOFF_VALIDATION.json) and retained handoff
JUnit/log record this repair's final checks. The older validation/source evidence
below is preserved history; it does not validate the new control fingerprints.

`tests/test_generic_producer.py` makes real temporary Git commits/trees/archives,
real ZIP transport and a format-valid inert PE. Throwing candidate recipes remain
data. It applies the actual integration patch in a temporary tree, derives the
same profile through producer and signer, reconstructs the existing fixed intake,
and passes its full inventory/input predicates without product execution. API
responses, CI successes and `SELFTEST_OK` are explicitly synthetic. Fixtures also
reject source/blob/lock/recipe/CI/PR/job/attempt/inventory/digest/cap drift, old batch
replay, forged `.pyc`, extra initializers and actual venv startup token exposure.

The separate integration suite executes the actual patched PowerShell metadata
reader with object/hashtable responses, and runs 130 retained tests against the
patched temporary modules. Shared signing/Windows guard files stay untouched.
Independent review closed two import/startup findings; final producer focused
suite was 89 passed with zero remaining code blockers. The final applicable gate
passed 1,154 tests in 70.05 seconds; the integration suite also runs 130 retained
checks in a subprocess against the temporary patched modules. Ruff passed. This
scripts-only preparation did not run the full desktop/PostgreSQL product gate or
claim real Windows acceptance. Final retained evidence and immutable file hashes
are recorded beside this document.

Remaining cloud blockers: final integrated control/source-map/policy freeze;
default-branch registration and immutable entry installation authority; current
$0 billing/storage/history packet; a real exact-SHA CI route; first real Windows
build/pack and original artifact digest/API readback. Actual key custody, trust,
signing/timestamp/readback and owned cleanup require the separate owner/native
acceptance. This preparation performs none of those actions and grants no main,
PR, release, deployment, credential, private-material or App/security changes.

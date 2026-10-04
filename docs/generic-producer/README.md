# Current-source unsigned producer — disabled preparation

Integration update: the reviewed three-file patch is now installed in the
preparation branch; source-map and all 15 producer control pins are refreshed.
[FROZEN_INSTALLATION.json](FROZEN_INSTALLATION.json) binds the future enabled
producer to offline candidate `4100ed969bd00b59d5f8d3408226103486334bc4` / tree
`60e482f2a1f25ae4a90b5b8c2a442148706e9dd4`, including exact workflow/policy/overlay
bytes. This candidate exists only as local Git objects and an offline data ZIP;
no ref, registration, authority variable or workflow has been enabled remotely.
The fixed signer policy pins that candidate ahead of its initial immutable v1
installation, while preserving the exact old-artifact acceptance. Owner approval
for fixed signer installation/custody/bounded acceptance already exists; this
generic preparation does not ask for it again. The C evidence below records its
original independent preparation, before the integrated freeze and new review.

交付目标是让团队提交一个新的产品 commit 后，复用同一个已审阅的云端构建入口，
自动核对源码、已有 CI 和产物，再把六个公开标识交给固定签名入口。用户不需要为
每个产品 SHA 改 Python、workflow 或签名配置。当前交付保持关闭，未运行云端 CI。

## Owner decisions, once the candidate is ready

1. **Approve one concrete installation and $0 validation packet.** The team first
   applies the [reviewed integration patch](INTEGRATION.md), refreshes installed
   code/source-map hashes and freezes the final producer code, workflow, policy,
   fixed entry and exact batch. The packet must include current quota/storage
   evidence and a fail-before-spend boundary. Installation includes default-branch
   workflow registration and immutable `costflow-unsigned-generic-v1` entry; this
   preparation branch does not install either. No per-product code edit is needed.
2. **Approve private custody and the actual trust target separately.** The existing
   [owner handoff](../CLOUD_SIGNING_HANDOFF.md) remains authoritative. Existing
   certificate/PFX presence does not establish PFX encryption, internal identity,
   possession, signing, timestamp/readback or owned cleanup. No private values are
   requested here. An internal CA requires the intended Windows trust target to be
   approved explicitly; runner trust does not establish recipient trust. Internal
   signing does not establish public SmartScreen reputation. The signing-repository
   credential probe is a separate owner-local diagnostic, not permission to expand
   PAT scopes or add the Signing repository to the Codex App.

The integration owner can combine installation and one bounded unsigned validation
for approval after the packet is complete. Private custody/trust authority remains
distinct. Changing an already installed `costflow-signing-fixed-v1` requires a newly
reviewed version/ref and matching native acceptance; never rewrite its tag.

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

The required `.github/workflows/ci.yml` raw SHA-256 is
`de16ed9d516ff863c1be60b0d30f860addd24c728428c0c917ab9763d503e2c2`.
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
64-character `authorization_batch`. It yields one original
`costflow-unsigned-product` artifact, one-day retention, and these unchanged fixed
signer inputs:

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
the upload envelope: inner cap 249,560,064 B, outer API cap 249,561,088 B, upload
reservation 240 MiB. The retained pack/readback reopens every member, proves the
complete payload/metadata inventory and archived source commit/recipe digests,
and emits no signed/release-qualified claim. The post-upload step checks the sole
original API artifact ID/name/digest/size/run/code SHA before emitting the handoff.
The signer must independently require the producer's terminal successful run.

The checked-in workflow has a literal false gate; policy `enabled` and all four
authorizations are false. Future immutable code uses the public
`COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON` authority variable for the reviewed
implementation commit/tree, workflow/policy fingerprints, quota evidence and exact
batch. No variable, tag, workflow registration or security setting was changed.
Canonical policy hashing uses sorted compact UTF-8 JSON, distinct from a pretty
printed file's raw hash.

One producer job is capped at 40 minutes, one attempt, one pack/no patches, with an
80-unit conservative Windows resource reservation. API reads have a 90-second
deadline, 262,144 B JSON cap and complete bounded pagination. Retained workflow
history is capped at 1,000 unique runs. Canonical batch titles prevent failed,
cancelled, rerun or different-product replay under the same batch. A new approved
batch can reuse the immutable entry; it never silently retries an old batch.
Deleted history is not detectable from the Actions list, so retained-history
integrity remains an explicit owner boundary, not a claimed paid environment gate.

The [cloud validation proposal](cloud-validation.proposal.json) separates the
actual product CI from the producer and from the 35-minute native signing batch.
The existing CI has 120-minute Windows and 90-minute Linux caps; coverage has no
explicit timeout (GitHub default 360 minutes). Conservative resource reservation
for those jobs is 690 units, plus 80 for a producer if new CI is required. These
are review units, not a claim about current GitHub billing multipliers. Existing
CI uploads/cache have no explicit byte/retention reservation in this proposal and
need a separate quota/storage decision before triggering new CI. An already
qualified exact current source needs only the producer's reservation. Standard
public runners are free, but private quota/storage and repository state must be
read back before promising $0. See [GitHub workflow timeouts](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idtimeout-minutes),
[manual workflow registration](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch),
and [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions).

## Review evidence and remaining acceptance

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

# Fixed signing source-contract integration patch

This patch is preparation only. Apply it to the reviewed fixed-entry development
candidate before freezing its initial installation, not to an installed
`costflow-signing-fixed-v1` ref. No workflow is activated by these files.

The patch base is `0d605f42fe1e8f9a625ae66afef2bf956d352b6d`, tree
`4f1370ed2eec13fcdf1a91d7523253abde1870cd`. It changes only
`scripts/fixed_signing_runtime/source_contract.py`, `scripts/cloud_fixed_signing.py`
and `scripts/Get-CostFlowFixedSigningMetadata.ps1`. Those tracked implementation
files remain untouched in this producer worktree. The integration owner owns
application of the patch, refreshed raw hashes/source-map/install manifest,
reviewed outer policy and final frozen code commit/tree. A stale source-map is
a blocker to installation, not an instruction to bypass its check.

## Contract

The existing six signing inputs remain unchanged. A producer rule may add
`code_commit`, a full lowercase 40-character Git commit. An empty value is
allowed only in a disabled preparation policy and cannot pass execution-proof
derivation. This field selects only the reviewed producer workflow code; the
requested product `source_commit` remains independent data.

The optional field requires exactly `.github/workflows/cloud-unsigned-generic.yml`,
branch `costflow-unsigned-generic-v1`, no branch prefixes, event
`workflow_dispatch`, actor `justintanghx` and artifact `costflow-unsigned-product`.
The completed first-attempt producer run, its artifact workflow identity and the
workflow Git-file proof bind to that fixed code commit. Product Git commit/tree,
version, Python, lock manifest and recipe hashes bind to the requested source.
The signer never evaluates candidate recipes or imports candidate code.

The new CI rule may add `source_route: main-or-owner-product-pr-v1`. It requires
exactly `.github/workflows/ci.yml`, branches `[main, master]`, prefix
`[cloud/generic-product/]`, events `[push, pull_request]`, actor `[justintanghx]`
and jobs `[windows-checks, postgres-linux, postgres-coverage]`. Its workflow bytes
remain owner-pinned; the retained reviewed CI SHA-256 is
`de16ed9d516ff863c1be60b0d30f860addd24c728428c0c917ab9763d503e2c2`.

For this route, each CI proof item has `pull_request`, which is null for push.
Push is accepted only on main/master with no PR run summaries. PR is accepted
only from the same nonfork repository and owner, with an open/unmerged current
PR from `cloud/generic-product/*` to main/master. The reader obtains the current
PR using literal `pulls/<number>` from exactly one authenticated run summary;
summary URLs are never followed. Current PR number/ref/head SHA, run summary,
run head SHA, requested source SHA and required job head SHA must agree.
Closed or advanced PRs require a new valid route/run; they cannot reuse stale
head evidence. The existing policy without optional fields and exact legacy
original acceptance tuple retain their former behavior.

The reader selects the first/newest run returned for the requested source SHA,
without a success or event filter. A newer failure, wrong route, fork or rerun
cannot fall back to an older success. The new route accepts exactly one selected
run, preserving the existing bounded job pagination and first-attempt checks.

## Offline evidence and next cloud check

`tests/test_generic_signing_integration.py` reads the three canonical HEAD Git
blobs into a fresh temporary directory and applies the real patch. It checks
the actual tracked checkout bytes before/after and never edits them. This avoids
Windows checkout newline conversion; the CI workflow proof also uses retained
canonical Git-file fixture bytes. GNU patch comes from PATH or retained Git
Bash tools. It loads those patched
Python modules with explicit module references and invokes the patched
PowerShell reader through AST-extracted actual helper bodies with inert API
responses, including production PSCustomObject and hashtable formats. Candidate
recipes are throwing data strings and are never executed. The suite passed
76 tests, including a subprocess running all 130 retained source-contract and
fixed-signing tests. The patched Python and new tests also passed Ruff.

These synthetic API observations establish the verifier contract only. The
retained CI workflow explicitly checks out
`github.event.pull_request.head.sha || github.sha`; one newly approved cloud
validation must still read actual first-attempt run, jobs and current PR data
and establish that their `head_sha` equals the checked-out product head. A merge
SHA mismatch is rejected, never translated into an assumed product pass.

After the parent reviews $0 quota/scope and freezes the producer code/policy,
use one owner same-repository product PR in the stated namespace to main/master.
Complete the existing three real CI jobs and one approved generic producer run,
then use authenticated metadata and the original artifact transport to exercise
the patched fixed intake as data. Record producer code commit/tree/workflow hash,
product commit/tree, actual CI run/job/PR identities, complete inventory and
transport/manifest hashes. A missing/expired artifact, stale PR or latest failed
run stops the batch. Do not retry an old failed batch or substitute older CI.
The full product CI has its own resource allocation and cannot be charged to
the separate 35-minute native acceptance.

Remaining blockers are the integration owner's installed-code/source-map freeze,
reviewed disabled producer policy and dedupe/history budget, new $0 execution
authorization, real CI/producer metadata and artifact readback, and separately
approved fixed native acceptance. This patch grants no private-material, Root,
signing, grant/secret/App-scope, main, release or deployment authority.

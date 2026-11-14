# Candidate source-bound contracts

This describes the integrated source candidate, not a deployed feature or a
production execution receipt. Release/controller/manifest/readiness integration
and business qualification remain separate. See
[integration scope](CONTRACT_INTEGRATION_SCOPE.json) and
[release preparation](CONTRACT_RELEASE_INTEGRATION.md).

## Ordinary import and financial authority

The existing secure native file-import service accepts the registered SFH
`costflow.source-contract-import.v1` capture. The server requires an active
authorized actor/session and contract-import permission, then rereads the
complete official table and verifies source/schema/master bindings before the
locked write. Source record identity determines the stable contract identity.

The same import queues exact source batches of 256 records under the existing
organization dependency fence, then one contract, supplier and project financial
publication chain in that order. The terminal jobs resolve the complete current
project directory, including raw-name groups created by those source batches.
Both eager and deferred publication recalculate those groups rather than copying
forward an empty enumerated project scope. This does not expand import authority,
replace manual inputs, alter retained job scopes or add a second repair queue.

Eligibility requires awarded status, confirmed supplier, resolved projects,
dictionary cost codes and conserved real source allocation amounts. Final Cost,
when nonblank, precedes Bid Cost. Multi-project/code contract amounts are not
invented by averaging. Whole-contract validation precedes project slicing;
invalid or drifted evidence cannot fall back to legacy automatic matching.

FLOW uses original amount/detail relationships. Permitted fallback allocation
is contracts first, then codes, with exact integer-cent conservation and an
explicit assumed-average basis. Contract balances do not cap a payment. Unknown
supplier identity prevents automatic contract deduction but retains independent
expense. Persisted final shares are consumed once rather than averaged again.

An original invoice's explicit change-order wording cannot be covered by a
candidate lacking the source contract's true change-order flag. An observed
`Contract Amount` that conflicts with a selected whole contract also requires
review; a matching amount never selects between contracts. Missing or
unparseable totals remain unknown. These contradictions retain the entire flow
amount as uncontracted with a visible diagnostic, including through manual
project/code/amount overlays. Existing manual contract choices and explicit
clears keep their separate authority. One cent between positive declared and recorded whole-contract totals is allowed
only after filtering leaves one source agreement and original work explicitly
names its scope. This does not infer component coverage, select among contracts,
or relax change-order or manual-field protections. Larger differences still
require review. Previously published allocations require
the supported scoped reprojection path; changing code does not repair stored
results or establish new financial totals by itself.

The shared original-form evidence path remains part of this closure. Payment
approval Vendor Name takes precedence; only a missing direct name allows unique
Vendor Onboarding fallback. Speed currency proof and evidence/source binding
remain required. Ordinary source synchronization preserves server-owned evidence
and invalidates its binding when underlying business inputs change. The frozen
legacy transformer is unchanged.

The explicit `/source/refresh/original-forms` entry and existing source-import
continuation retain normal session, lease, receipt, audit and bounded batching.
Source commit success does not claim complete original-form verification. This
candidate does not install nightly routes/configuration or enable migration 093,
and does not add the extra Payment capture-file import interface.

## Recoverable ledger replacement

Ordinary imports upsert source-owned identities. Explicit
`replace_all_recoverable` additionally binds the current expected ledger hash.
Under the existing import transaction it saves/readbacks an immutable recovery
snapshot, applies verified source rows, soft-deletes replaced heads/lines, and
migrates manual references only through reliable source or unique complete
business identity. Unresolved references remain `pending_restore`; explicit
clears, manual amount/project/code/include choices and remarks remain protected.

Pending original IDs are not effective eligible assignments, even if an old ID
still exists. The existing UI shows the reason. Explicit clear or same-ID
reselection reaches the normal edit dispatcher; merely opening or cancelling a
dropdown does not confirm a choice. Project/amount/code edits use the normal
contract recalculation and history/undo path rather than inventing new shares.

Migration 091 persists allocation fields. Migration 092 adds the recovery
journal; neither migration performs a ledger rebuild. Recovery is exposed by
`GET /imports/contracts/rebuilds/{rebuild_id}` and the corresponding
`POST .../restore` with current base revision, existing authorized session and
stable idempotency key. It rejects changed post-state, restores inputs with
increasing revisions and recoverable tombstones, then requires normal scoped
reprojection. The result is restored inputs, not completed financial output.
An uncertain response must be resolved through the same rebuild status before
retrying; no direct database recovery runner is introduced.

## Exact split compensation successor

The existing `POST /jobs` typed `split_compensation` request can admit one
successor for an exact subset of a succeeded first compensation while the
original native downstream jobs are still unconsumed. `compensates_job_id` and
`expected_output_revision` always identify the original native split job. A
successor additionally supplies both `predecessor_job_id` and
`expected_predecessor_output_revision`; it cannot use a compensation as its root
or extend a successor chain.

New native global repair batches retain their organization fence while a
compensation still writes only its verified record subset. All three unconsumed
global terminal jobs must remain present; partial or arbitrary global jobs are
not accepted as complete downstream coverage. Retained record/project batches
keep their original validation path.

The original root advisory lock, compute-claim mutex, native downstream coverage
and queued/unstarted barrier remain in force. Admission and execution bind the
predecessor's same root, owner, successful output, selected source membership and
latest selected FLOW revision. Any other overlapping compensation is rejected,
including queued, failed or completed successors. Exact idempotent replay retains
the existing job, including requests created before these optional fields existed.

A strict subset does not republish predecessor siblings. Its current input proof
is checked separately from the predecessor's whole fixed-input proof. Both are
rechecked before and after output so source, manual amount/project/code, retained
recognition pins and master changes abort rather than overwrite user inputs.
The original downstream jobs wait for the successor's successful output without
being recreated, retargeted or falsely marked complete. This is not a general job
retry, source refresh or permission bypass.

## Existing client behavior

Project transport excludes full raw source proof and peer-project physical
lines. Visible contract lines and amounts remain scoped to the authorized
project. Proposal clicks resolve the actual current official attachment through
the authenticated API rather than persisting signed URLs or substituting a
record page. Missing official links and authorization failures remain visible.

The b74 performance/lifecycle fixes remain part of the integration: shared TLS
trust cache, compact receipt recovery, cached FLOW validation/projection reuse,
outline handling, OCC/SSE convergence and deleted-Qt-wrapper shutdown protection.
Focused tests are not full release or production acceptance.

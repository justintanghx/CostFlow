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

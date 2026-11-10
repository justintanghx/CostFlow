# Source-bound contracts and historical FLOW rebuild

This document describes the implementation and its operating boundaries. It is
not a production execution receipt. Deployment, source capture, replacement,
job completion and production readback are separate acceptance steps.

## One business rule path

The SFH mapper binds registered Lark field IDs to their observed types. The
source record identity, not a date, label, amount or row ordinal, determines the
contract UUID. A changed award status or date updates that same identity.

`contract_source_allocation` uses integer cents. A contract participates only
when it is awarded, has a confirmed standard supplier, resolved project(s),
dictionary cost code(s), real source allocations, and a conserved total. A
single source project and cost code uses the entire observed contract amount.
Multiple projects/codes require real source amounts; no contract amount is
invented by equal division. Final Cost, when nonblank, precedes Bid Cost.

The entire contract is validated before any project slice is taken. Current
physical header and line values must agree with the retained source packet.
An invalid packet or drifted ledger cannot fall back to the legacy matcher.
Pending/unawarded sources remain visible as ledger records without fabricated
eligible lines. Complete business identity distinguishes duplicate/conflicting
sources; every provider record remains addressable.

For FLOW, original amount/detail relationships take priority. When a source has
no finer allocation, permitted equal division is contracts first, then codes,
with exact cent conservation and explicit `assumed_average` evidence. Contract
balances never cap a payment. Unknown supplier identity prevents automatic
contract deduction but does not remove the original independent expense.

Payment contract supplier evidence uses the approval form's Vendor Name first.
Only a missing direct name allows a uniquely linked Vendor Onboarding fallback.
The direct/fallback identities and conflicts remain separate from the original
payee. A matching display name does not authorize merging supplier entities.

## Authoritative entry points

- Native JSON contract import uses `costflow.source-contract-import.v1` through
  the existing secure file-import service. It requires the existing active
  actor/session and global contract-import permission. Before applying, the
  server rereads the registered complete Lark table and verifies record/schema
  hashes against the preview. Imported evidence cannot select another endpoint.
- `POST /source/refresh/original-forms` refreshes 1–500 explicitly selected,
  existing Payment/Speed records. It uses the existing source-refresh lease,
  session/permission checks, inventory, preview, import transaction and audit.
  The registered official reader captures only whitelisted form fields. A
  private in-memory receipt is checked again under the source write fence.
  Clients cannot create that receipt or insert an original-form trust marker.
- Normal source synchronization preserves server-owned original evidence. A
  changed underlying source invalidates its binding until recaptured. The
  frozen legacy transformer is unchanged. Original amounts and payees are not
  rewritten by evidence refresh.
- Desktop splitting and server FLOW reidentification use the same source-detail
  and allocation core. Source item identity and allocation evidence survive
  persistence, process-worker transfer, local cache and server read models.
- Cloud cost tables read persisted server financial facts. Contract commitments
  use only eligible source rows; payment attribution cannot reactivate a retired
  or unresolved old contract ID. The existing contract-level maximum of
  commitment and attributed payment, plus independent expense, remains the
  financial aggregation rule.

No scheduler is enabled, actor created, permission granted, or credential copied
by these entry points. The official collector's evidence-only path does not
claim that an unrelated legacy nightly publication path is available.

## Recoverable whole-ledger replacement

Normal imports upsert only source-owned identities. The explicitly selected
`replace_all_recoverable` mode additionally requires `expected_ledger_hash` from
the current authoritative ledger preview. If a ledger edit commits while the
capture/preview is being prepared, replacement rejects the stale preview rather
than overwriting that edit.

Within the single existing import transaction, `source_contract_rebuild`:

1. Reads the latest ledger, ledger lines, manual contract assignments,
   split-level contract decisions and ledger-view cell values.
2. Stores and reads back an immutable hashed recovery snapshot.
3. Applies verified source records, then soft-deletes obsolete ledger heads and
   lines and the explicitly replaced ledger-view overrides. Other views and
   manual flow input fields are not cleared.
4. Migrates manual contract/line references only by reliable source identity or
   a complete unique business identity, while respecting manual code decisions.
   Explicit clears stay clear. Unresolved choices retain their original IDs and
   snapshot as `pending_restore`, without making those old IDs cost-eligible.
5. Saves the post-state and a count-based terminal result in the same transaction.

The journal is additive migration 092. Runtime access is limited to the existing
local organization role, has no DELETE privilege, and cannot alter a saved
original snapshot. Migration 091 adds persisted source-allocation fields; it
does not rebuild data on its own.

Pending manual references are read from the existing override JSON, including
through packed FLOW projection workers. The contract cell shows **Pending
restore / 待恢复** with a specific reason and a warning explaining that the old
choice is preserved but cannot deduct a contract. A pending override remains an
explicit locked no-match even if its old ID still exists; it never falls back to
automatic matching. Current manual amounts, project/code, inclusion and remarks
are retained. Selecting a contract again or explicitly clearing it removes the
stale diagnostic through the normal write and repaint paths. Existing FLOW rows
need normal scoped reprojection before the server publishes this diagnostic.

`restore_replacement` is a guarded recovery operation, not an automatic retry.
It verifies both hashes and requires the current inputs to equal the saved
post-state. A later manual edit stops recovery without overwriting it. Recovery
restores original inputs with increasing revisions and retires newly created
rows as recoverable tombstones. It reads back original business fields and then
requires normal reprojection. No permanent deletion is used.

### Supported recovery entry

The authenticated Business API exposes `GET /imports/contracts/rebuilds/{rebuild_id}`
for status and `POST /imports/contracts/rebuilds/{rebuild_id}/restore` with JSON
`{"base_revision": <current contract-import revision>}`. The rebuild ID is the
64-character identity in the original replacement receipt. Use the existing
Bearer token and `X-CostFlow-Actor-Session-Id`, plus one stable `Idempotency-Key`
for the restore. There is no standalone database runner or uploaded snapshot.

Both routes use the normal native/Lark authentication and active-session check,
require the current local-organization administrator and `import_contract_ledger`
permission, and reject a forced password change. The restore rechecks current
authority after obtaining the import fence and again before transaction commit.
The input journal, increasing contract/import/dependency revisions, original
actor/session audit, sanitized receipt, global change event and bounded existing
projection jobs commit together. A rejection rolls them all back. The response
reports restored **inputs**, not completed financial reprojection.

On a lost response or `source_contract_recovery_outcome_unconfirmed`, read the
same rebuild's status first. A committed restore returns its saved audit/operation
identity and current projection status counts. Retrying the exact original key,
actor/session and base revision returns the original receipt without changing
revisions or enqueuing jobs, including after a newer manual edit. A changed request
with that key is rejected. A new key does not repeat a completed restoration.
Neither endpoint exposes journal snapshots, source forms or arbitrary audit data.
The status is not a promise that an applied rebuild is still safe to restore;
the locked post-state equality check remains mandatory at execution.

Prerequisites are the matching Business API code, PostgreSQL migration 092 and
its existing grants, an active authorized session and the normal projection
worker. Memory-only storage and missing migration fail closed. No scheduler or
permission is enabled by this entry. Production migration, invocation and
post-projection readback still require the coordinator's separate approval.

## Bounded historical work and concurrent edits

The existing durable compute queue is reused. Source reidentification and
supplier resolution use at most 256 records per job, and final financial work
uses groups of 16 complete projects. The existing dependency order, leases,
retries, cancellation and terminal output checks remain authoritative.

Bounded supplier-recognition jobs bind each selected record to its completed
FLOW receipt, scope and current source batch. Distinct batches and legitimately
newer manual projections need not share one global FLOW revision. Partial
vendor output rejects extra identities but is not proof of organization-wide
completion. Final supplier work requires complete current coverage, locks and
binds the current verified vendor head, and retains newer manual peer outputs.

Current source fingerprints are a prerequisite, including for a manually deleted
group that legitimately has zero leaves. A tombstone or absence alone is not a
successful zero-result proof. The normal startup bootstrap inspects missing or
stale source coverage; targeted receipt consumers do not run that bootstrap.
Before a full rebuild, inspect readiness and complete any required normal source
repair. An isolated fixture that omits derived fingerprints must initialize them
through normal source-matched jobs before rerunning the affected FLOW result.

Jobs read manual rows under the normal dependency fence when each batch runs,
not from a task-start copy. Explicit field presence protects a manual clear.
Manually selected cost code and contract are protected together; manual amount
and legacy-unknown amount provenance are retained. An unprovable old/new source
item relationship is flagged rather than guessed. There is no global read-only
switch or prohibition on new edits for the duration of the rebuild.

Replacement and recovery publish the same row-scoped revision tokens used by
retained editors, including both ledger supplier-override routes. Increasing a
physical row revision alone is insufficient to reject an outdated editor.

## Acceptance required before production completion

- Verify the complete current Lark capture, schema, count, currencies and source
  totals. Distinguish total records, business-key conflicts, awarded records,
  single-project/code eligible records and missing real multi-line allocations.
- Complete original approval supplier evidence for the selected Payment scope;
  distinguish a missing name from a name that lacks a confirmed standard match.
- Run real PostgreSQL import, refresh, bounded jobs, manual concurrency and
  restore/readback tests, then the retained full gate on the final candidate.
- Bind deployment to exact tested code/image and approved runtime actor. Verify
  existing external backup and rollback controls; production is never the first
  migration, process-worker or recovery execution environment.
- Read back all requested project/contract/FLOW totals from production after
  successful queue completion. For project 975, include before/after contracts,
  flows, assigned and independent amounts, code costs and a source-grounded
  explanation of each difference. A lower total alone is not acceptance.
- Proposal identity is durable (source, record and attachment binding), not its
  provider URL. On click, the existing session/project-authorized API rereads the
  actual Proposals attachment and requests its current official link. No record
  page substitution, public sharing, permission expansion or signed-URL storage
  is permitted. Resolution failure is visible; an empty official link response
  remains an unresolved provider capability, not a successful preview.

## Original-form refresh continuation

The existing browser/file FLOW entry still uses `transform_artifact_to_flow_rows`
and the fenced source inventory/delta preview and commit in `import_source`.
Its original raw workbook mapping and request/fingerprint identity rules remain
authoritative. Original-form evidence enriches existing records and is not a
replacement API-to-base-row mapper. The disconnected API staging skeleton must
not be enabled as a substitute: its preparation/storage modules and active-lease
integration are incomplete in this candidate.

The normal client source-import worker continues verification only for the
server-returned changed record keys, after the source commit. It uses the same
existing refresh lease, authorization and receipt endpoints. Payment batches
contain at most 25 records; Speed batches contain at most 250. Larger imports
continue all remaining batches, reusing a bounded owner/session/source/content-
bound capture cache (600-second TTL, two entries, 32 MiB compressed total).
Expired captures are reacquired only for unfinished batches; completed receipts
are not replayed as new writes. An uncertain result is read before resuming.
The idempotent begin key is saved before starting a lease. Cancellation, 403,
source changes and unresolved outcomes leave visible pending/blocked progress;
source commit success does not claim full verification success.

This continuation is wired to the normal preview/confirm import worker and the
explicit original-forms endpoint. It does not enable a scheduler or silently
claim that the older nightly FLOW publication path refreshes original forms.

## Scheduled contract updates

The SFH contract path now uses the existing source configuration, claim, durable
import preview/apply and same-transaction publication receipt. It is disabled by
default and supports upsert only; old configuration grants do not authorize the
new capability. See [scheduled contract operations](SOURCE_CONTRACT_NIGHTLY.md)
for migration 093, real-actor checks, activation prerequisites and remaining
nightly FLOW limitations. This does not authorize production activation.

Pending manual references keep their original IDs and restoration evidence.
Their effective assignment is an explicit empty list until the user makes a new
choice or a reliable restoration is completed. The FLOW and contract display
show a pending-restoration reason. Financial loaders treat them as independent
expenses even if a retained old ID still happens to exist in the active ledger.
Manual amounts, projects, cost codes and include/exclude choices are untouched.

Ordinary FLOW display, filtering and content hashing use the same effective
contract choice. Current projection warnings take precedence over old saved
manual warning arrays, so newly discovered pending restoration is visible and
a resolved warning does not reappear from historical manual state. Explicitly
empty source fields remain empty when packing different leaves of one source;
an empty source cost code must not be replaced by a leaf-specific code.

A source contract's physical header project is distinct from a selected
project display slice. A valid multi-project contract retains its actual empty
header project and complete physical detail evidence for eligibility checks.
Only the authorized project's recognized details enter its display; another
project's lines may validate the contract but are not exposed as local costs.
The shared project-facts packer removes complete raw contract evidence and
physical peer lines from the transported contract display rows. Full snapshots
and scalar updates hash the same visible project context; changing server-only
proof does not change that display hash, while changing a visible amount does.

Financial publication consumes each persisted multi-contract allocation once,
validates its exact leaf amount and current project/code/contract-line scope,
and does not average the saved shares again. A final persisted leaf cannot be
reclassified by a fallback intended for original source details. Conflicting
final scope stays an independent expense with an explicit ambiguous basis.

Relevant split edits use the existing contract-recalculation stage before
project publication. A manual multi-contract choice whose amount, code or
project has changed retains its original IDs and allocation evidence as pending
review; no replacement shares are invented. The pending change belongs to the
same history effect, and undo restores it while recalculating both authorized
projects for a move. Notes and ordinary scalar no-ops retain their prior paths.

An explicit pending-contract clear or same-ID reselection must reach the normal
cloud edit dispatcher even when its visible value is unchanged. Merely opening
the dropdown, leaving it, or pressing Escape does not confirm a new choice.
The pending explanation remains visible instead of being replaced by a generic
multiple-contract tooltip.

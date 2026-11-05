# Reviewed awarded-contract imports

## Strict assigned contracts (v1)

The existing authenticated `POST /imports/files` entry accepts a strict JSON
manifest for `import_type=contract_ledger`. The schema is
`costflow.reviewed-lark-contracts.v1`; this is an explicit subset of the registered
SFH Lark source, not a replacement snapshot. Unselected contracts are unchanged.
Workbook imports keep their existing behavior.

The manifest contains `source_snapshot_sha256` and `rows`. Each row identifies
the complete tenant/region/base/table/record namespace, the original API record,
the reviewed project and vendor IDs/names/revisions, one cost-code revision, the
explicit final USD amount as a two-decimal string, and the reviewed project
contract snapshot hash. `ROW_KEYS` in `business_api/reviewed_contract_import.py`
is the authoritative field list. Amounts are never copied across trades, lots or
units. A negotiated final amount is required; the bid amount is not a fallback.

Use the original actor session, organization, idempotency key and base revision.
`X-CostFlow-Project-Ids` must exactly cover the manifest projects and the import
mode must be `incremental`. Authentication and project permission checks run
before reading the upload. No new credentials or permission exceptions are
introduced. The client cannot supply a different provider endpoint or table.

The existing contract import menu also accepts the reviewed JSON manifest. Its
normal authenticated client derives the requested project IDs from those rows;
it keeps the existing actor session, file fingerprint, idempotency key and
source-revision lookup. Malformed schema or project IDs fail before upload.

Preview obtains a fresh complete capture through the already configured official
Lark reader. The current awarded-record hash and selected raw records must match
the manifest. It then verifies the USD source field, unique source-to-master
ownership, current master revisions, the reviewed target snapshot and absence of
existing identities. This includes soft-deleted records and manual line state.
An uploaded hash alone is never source proof. If the official reader is absent or
access is denied, preview fails without a business write.

Confirmation reuses the durable preview owner/token/lease and verifies the source
again. It reloads the current authenticated actor's organization, project scope
and import permission before claiming or replaying the operation. The complete
authenticated actor is passed to the apply callback only for that invocation;
preview-time roles and permissions are not persisted as execution authority.
The original organization and accounting gates serialize the business
transaction. All target checks finish before any inserts. One contract, one
persisted allocation and one stable provider binding are inserted per record;
there is no update, merge or restore branch. The persisted award status is
`中标`, while the signed date remains empty. The existing contract and project
rollup jobs publish the financial result. Automatic payment matching may change
as a derived result; manual attribution overrides remain authoritative.

The business audit stores the manifest fingerprint and the complete committed
receipt, including created identities and queued jobs, in the same transaction.
Recovery with the same owner and idempotency key returns that receipt without
repeating inserts or queueing. Changed content or another owner is rejected.
On the production composition, existing transaction validation/finalization
hooks must remain in the same transaction, including during receipt recovery.
A new idempotency key encountering an existing source binding is a conflict.

Acceptance requires the actual preview/confirmation receipt, one head and line
per selected source, allocation totals equal to the explicit final amounts,
unchanged existing manual records, successful original publication jobs and a
fresh client readback. A saved preview or committed row count alone is not
complete business acceptance. Production execution also follows the coordinated
writer window and the operated backup/recovery process; this feature creates no
new backup or deployment mechanism.

## Full source registration (v2)

`costflow.reviewed-lark-contracts.v2` uses the same authenticated upload,
preview, confirmation, accounting gates and durable receipt. It registers
reviewed awarded source contracts even when master mappings, final amounts or
allocation evidence are missing. `REGISTRATION_ROW_KEYS` is the authoritative
field list. The snapshot hash covers every original table record and all its
fields, rather than a checkbox-filtered field whitelist. Both preview and apply
revalidate the official complete capture and the selected original records.

An unmatched project keeps its exact source name with an empty project ID;
only an administrator with the existing organization import permission may
register that unassigned head. Scoped users still require a real authorized
project. A supplier may retain its source name without a vendor-master ID.
Linked masters still require unique ownership and current revisions. The
import does not create placeholder masters or infer a composite address split.
Project recognition uses the native `ProjectIndex` and `ProjectResolver` with
all active parent and child projects and verified aliases.
Historical verified aliases containing one complete address without a unit or
lot also retain an explicit native street alias when the current display name
gains a unit. Conflicting historical or current street owners remain ambiguous;
qualified source names are not reduced to that unqualified alias. Only confirmed
evidence resolving to one UID creates a link. Suggested, ambiguous and unmatched
names remain unassigned; ambiguous candidates can identify historical contracts
requiring review when supplier and scope/code evidence also match.

A missing or unresolved final amount is NULL, never zero. A bid remains in the
original source record and is not promoted to a final contract amount. A known
source final withheld for an amount-grain review retains its original value and
a visible review remark. An unallocated head has no invented allocation line;
one explicit source cost code may receive one complete, established amount.
Multiple trades, lots or units never repeat that total as separate allocations.

The target guard covers the entire organization ledger, including deleted heads,
lines and manual overrides. Stable source identities preserve existing contracts
without updates or revival. A matching historical document, or proven project,
supplier and allocation evidence, is a review candidate rather than an automatic
merge. Equal amounts alone do not establish identity. Collision checks use
native vendor normalization for candidate names, including punctuation
variants, while retaining the native legal-entity conflict check. They never
automatically merge companies or relax the project and scope/code conditions.
Historical project names use the same native resolver's candidate identities,
including suggestions only for withholding a possible duplicate, never for
assigning a project. Native cost-code parent/child relationships and exact
reviewed scope labels also identify records for review; sibling codes alone do
not. These checks include deleted lines and stored zero amounts and never fill
or change them.
An address-only caption is not equal scope when an independently reviewed row
and an unedited source-backed old head have explicitly different trades and
nonoverlapping known contract/proposal identities. Original source scopes,
document and code matches still protect existing contracts; missing source
evidence retains the conservative caption match.
Source award/rejection
contradictions remain explicit conflicts. Operator-held historical candidates
must remain visible in the review rather than silently becoming new records.
The optional `review_source_reason` records a reviewed source-specific
contradiction, cancellation or unresolved document/parent relationship. The
Change Order checkbox alone does not exclude a contract header. Shared contract
documents require scope review before repeating their amounts across records.

An explicitly reviewed `reviewed_independent_scope` identifies a distinct scope
using an exact label from the source SOW, Scope of Work, Description or
Trade/Materials Needed field. It releases only the shared-document review hold;
existing-contract, source identity, history and status checks still apply. The
label is appended to the visible contract name so native financial deduplication
retains distinct units or components even when their amounts coincide. Each head
keeps its source Final amount (including an unknown amount); this evidence does
not infer an allocation, divide a total, or authorize changing an existing head.

V2 stores the full source identity, original record, hashes and stable provider
key in the native contract `raw_json`. Its transaction receipt records the
created source-to-contract mapping and `source_binding_mode` is
`contract_raw_and_mutation_audit`. It does not insert contracts into the deployed
project-only master binding table or change that table's constraints. Legacy
contract bindings remain read-only evidence where a schema already has them.

An explicitly reviewed `reviewed_source_alias_records` list can attach duplicate
source rows to one new contract. Each alias must be awarded, reference the same
specific signed Drive file, and have identical business fields except `Bid
Amount`, `Contract` upload metadata and `Proposals`. Differences in final amount,
SOW, unit or project are rejected. The official full capture verifies every
canonical and alias record. Source identities and full alias records are retained
on the head and in the audit mapping; `rows_imported` counts physical contracts
while `source_records_covered` counts their source rows. Future imports recognize
aliases without duplicating or modifying the existing contract.

Preview and confirmation distinguish newly created contracts, preserved existing
contracts and unresolved conflicts. Created IDs and imported/skipped counts come
from the actual transaction. A batch with no new contracts queues no duplicate
rollup work. A committed receipt remains authoritative on replay.

Acceptance checks the actual created IDs, preserved existing IDs and manual
values separately. Unallocated and unknown-amount heads are valid business rows;
unresolved conflicts are not reported as imported. The contract read model
retains the original project name for unassigned rows and paginates NULL/empty
project IDs consistently. Its cursor version invalidates older ordering tokens.

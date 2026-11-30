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

The SFH mapper gives Negotiated / Final Amount precedence over Bid Amount,
including when the final amount is zero. Awarded agreements can use an observed
supplier name and an original project name. A single cost code receives the
full amount. For multiple codes the mapper keeps the stated amounts and divides
the remaining cents across codes with missing amounts. The complete agreement
must balance before it contributes to a project.

For the same project and supplier, FLOW resolves specific codes, divisions and
original-form evidence. Within a flow it reserves the clearly assigned payments
first, then fills eligible contract codes in stable order. The last candidate
retains any overpayment. An unassigned payment contributes its independent
expense once. Saved shares supply the amounts to downstream views.

Ordinary stage payments and cumulative overpayments retain the established
project/supplier/code/source allocation rules. Co-listed base and CO totals are
agreement summary text, not proof that the current item is an independent CO.
An explicit current-item CO heading, a CO-only declaration, or a bound original
CO item retains local review. Payment amounts need not equal either total.
A valid agreement can represent the CO in its full amount or in already-selected
real project/code details. For a CO item, a unique original-work match to a real
line description precedes a broad contract caption. Unrelated same-amount lines
cannot supply coverage. Every remaining candidate is checked independently;
conflicting coverage leaves only that CO item independent, rather than guessing
one agreement by amount or publishing shares that later fail persisted review.

Complete original monetary items sharing project, supplier and work can identify
one declared CO component and retain the other items' normal attribution. The
source amounts must conserve their source total; free-text Invoice Amount or
base-total differences do not invalidate that conservation. Conflicting CO
identities, including equal candidate component amounts, remain local. A lone
conserved source amount with only summary totals does not establish a lost item.
Relations never cross projects. Only bound or unresolved original relations
carry state in existing item-bound source_work metadata; ordinary items retain
their existing metadata shape. Persisted matching revalidates this relation,
while manual project/code/amount and contract choices retain their authority.
Existing source relations require supported original-source reprojection;
code changes alone do not repair stored results or publish financial outputs.

The shared original-form evidence path remains part of this closure. Payment
approval Vendor Name takes precedence; only a missing direct name allows unique
Vendor Onboarding fallback. Speed currency proof and evidence/source binding
remain required. Ordinary source synchronization preserves server-owned evidence
and invalidates its binding when underlying business inputs change. The frozen
legacy transformer is unchanged.

The explicit `/source/refresh/original-forms` entry and existing source-import
continuation retain normal session, lease, receipt, audit and bounded batching.
Migration 095 adds private storage for complete native instances keyed by
organization, tenant and instance code. A provider-linked, approved amendment updates
the original flow. An approved withdrawal recalls it and preserves its face amount.
Replaying an older instance preserves the effective version. An unrelated instance
with the same serial number remains available in the archive for reconciliation.
An administrator can read a template
and creation period one provider page at a time with
`POST /source/refresh/native-approvals`. Each response gives the next cursor,
the listed and distinct counts, the successful reads and the failed instance
codes. Migration 096 persists the cursor, unread instance codes and application
result. A window retains both upstream read failures and instances whose
business import failed. A retry that rereads an already captured form counts
the successful upstream read once. The configured Payment and Speed workers revisit creation windows to
observe changes to older approvals. Their background identity check sends the exact
source ID (`payment` or `speed_lark`) to the same dedicated reader as SFH. The
reader accepts only the configured administrator in the explicitly recorded local
organization. Each source still requires its own current import grant.
They apply each page through the existing
source import transaction before advancing the cursor. That transaction reconciles
the tenant instance with the existing request, protects manual cells and queues
recognition and financial work when the effective input changes.

For historical project recognition, the same administrator endpoint accepts
`archived_instance_codes` in a page for the original template and time range.
It reads the organization's stored instances, reuses the authorized incremental
import, and returns the source batch, changed keys and processing errors.
Provider capture remains available for missing instances. Archive replay leaves
the nightly cursor intact.


An authorized administrator can retrieve the full document with
`GET /source/refresh/native-approvals/{instance_code}`. After 095 and 096,
`BUSINESS_API_NATIVE_APPROVAL_RUNTIME_ENABLED=1` installs the two workers.
Use the normal source import permission and active administrator session at
`/api-sources/{source}/native-approvals/nightly` to read status (GET) or set
the schedule (PUT). POST to its `runs/{request_id}` child to trigger the same
worker. The status includes archive, applied, review and window read counts.
Unattended import verifies the configured actor with the exact Payment or Speed
source and its active import grant. An identity service that only supports SFH
or suppliers cannot authorize those imports.

Recognized contract and flow lines share the project directory aliases and
current parent accounting selections. For unmatched captions the source
spelling stays in the original record. A match against a known original-name
bucket retains that bucket's spelling and compares the full address including
the house number and Unit or Lot.

Within a project and supplier, explicit payment lines reserve contract capacity
before ambiguous lines spend it in stable order across source batches.
Source commit success does not claim complete original-form verification. This
candidate includes an opt-in SFH nightly route and runtime, but does not deploy
or enable them. Production SFH identity/transport wiring and migration 093
enablement remain unqualified; ordinary imports retain the 091/092 boundary. It
does not add the extra Payment capture-file import interface.

## Receipt-bound replacement jobs

An applied ordinary replacement may advance one job from its own persisted import
receipt through `POST /imports/contracts/rebuilds/{rebuild_id}/jobs/run-once`,
with the original `run_id` and one `job_id`. Current actor/session and the
receipt, journal, audit and job identity are checked before business commits and
failure publication. Empty, unrelated, old and scheduled jobs are not accepted;
completed jobs are read back rather than re-executed. Pending or unknown outcomes
are not success and never authorize replaying the replacement or draining the
general queue. This API does not supply the still-unqualified production
controller identity/transport wiring.

## Recoverable ledger replacement

Ordinary imports upsert source-owned identities. Explicit
`replace_all_recoverable` additionally binds the current expected ledger hash.
Under the existing import transaction it saves/readbacks an immutable recovery
snapshot, applies verified source rows, soft-deletes replaced heads/lines, and
migrates manual references only through reliable source or unique complete
business identity. Unresolved references remain `pending_restore`; explicit
clears, manual amount/project/code/include choices and remarks remain protected.
Explicit replacement retires custom-cell values in the `contract_ledger` view;
other views and manual FLOW amount/project/code inputs remain protected. This
ledger-cell behavior must not be confused with upsert or with permission to
overwrite manual FLOW choices.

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

For the November 25 SFH replacement, the twelve previously withdrawn contract
choices can be released through `POST .../prior-choices/release` on that
rebuild. The request uses the same authenticated administrator session,
base revision and idempotency header as recovery. `GET .../prior-choices`
reads the committed receipt after a timeout. The server checks the original
and pending choices and current split revisions against their reviewed
digests. It preserves explicit clears, recognized cost codes and amounts.
The response gives the IDs of reusable original jobs or the count of newly
queued jobs scoped to the affected records and projects.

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


## Published attribution and display basis

A stale automatic source-contract review label may be superseded for display only
when the current leaf and its already-published attribution agree on project,
recognized cost code, amount, original source item, contract, real line identities
and successful allocation basis. Manual choices, explicit clears, pending restore
and inconsistent or unassigned items retain their existing basis. Original-name
project keys are compared exactly; no standard project identity is fabricated.
The read side requires the existing attribution writer's canonical compact JSON
encoding, retaining the old label for malformed or differently encoded publication
text. It does not parse unchecked allocation-publication TEXT in PostgreSQL or discard whitespace inside
original names. All original warning flags remain available. Project views derive the label only
after verifying the published facts hash. FLOW filtering, sorting and content
hashing use the same display rule. A separate display-derivation identity expires
view caches without changing financial revisions, source facts or their hashes.

Native and exact-record FLOW hash checks preserve the same seven source-authority
fields as the existing runtime normalizer before applying visible aliases. This
keeps the established canonical protocol, including an unbound vendor suggestion
whose visible name falls back to the original payee, without rewriting either
value or changing normal packet hashes or financial versions.

Project-scoped FLOW continuation keys use the existing exact project-group key,
including `raw:` original names, rather than an empty standard recognition ID.
Sorting, returned cursor identity and continuation comparison share that key;
recognized fields and financial facts remain unchanged. Distinct punctuation in
original names remains distinct. Normal display-cache identity advances when
this routing order changes, without relaxing cursor scope or revision checks.

Payment publication uses the same authorized project directory, including exact
original-name groups. For already-published facts whose payment directory omitted
that raw label, the verified single-project display may fill the missing name on
a widget copy from its exact `raw:` identity. Original facts, hashes, financial
versions, manual fields and amounts are unchanged; existing labels, distinct
punctuation and the normal coverage checks remain authoritative.

## Owner-reviewed supplemental lot evidence

An independently reviewed document may distinguish existing source obligations
that collide under the ordinary project/vendor/scope/date duplicate key. This is
optional, not a new evidence requirement for ordinary contracts. It never creates
project masters, new source records, inferred detail amounts or equal allocations.
Original detail codes and amounts must already be complete and reconcile to the
source total. All members of an affected original duplicate group must be covered;
an extra unreviewed member, reused lot or changed reviewed record is rejected.

The release owner supplies the reviewed registry and document through these four
server-only settings, all present or all absent:

- `BUSINESS_API_REVIEWED_LOT_REGISTRY_PATH`
- `BUSINESS_API_REVIEWED_LOT_REGISTRY_SHA256`
- `BUSINESS_API_REVIEWED_LOT_DOCUMENT_PATH`
- `BUSINESS_API_REVIEWED_LOT_DOCUMENT_SHA256`

Paths must be distinct absolute files. The normal `business_api.app:app` startup
verifies their pinned bytes before serving. These deployment settings do not grant
an account import permission. Request fields, uploaded manifests and approval
booleans cannot install a registry. The settings require an explicitly approved
configuration release; image-only release never authorizes environment or mount
changes. Alternatively, an approved private image data layer may supply exactly
`/app/deployment/reviewed_lots/manifest.json` and its two pinned local files. The
manifest has schema `costflow.reviewed-lot-private-bundle.v1`, with only `registry`
and `document` entries, each containing `basename` and `sha256`. Startup rejects
path escapes, links, conflicting settings and changed bytes; absent manifest
leaves the feature disabled. The manifest proves content consistency, not approval.

Private contract data must not enter shared Git or third-party image registries
without separate authorization. Keep it outside the source archive, bind its
hashes and the final image/TAR independently to the owner-reviewed release, and
use the existing approved direct artifact transfer. Source provenance describes
code only. Runtime configuration and mounts remain unchanged; rollback uses the
separately verified compatible recovery image.

Preview persists the registry identity. Confirmation retains original user,
fresh-source, schema and master checks, and revalidates the same reviewed registry
before writes. The reviewed capture hash is audit provenance, not a permanent lock
on unrelated contracts: current source hashes remain bound by the normal preview
and confirmation protocol. Exact reviewed records and schema remain pinned.

Persisted packets retain the original source, financial values and identifiers,
plus a distinct-obligation marker and hashed evidence. Cost consumers validate
their relationship before accepting these packets; ordinary packets are unchanged.
Independent supplemental documents are not represented as byte-identical provider
attachments unless that equality was separately verified. Successful isolated
preparation or rollback tests do not establish real-account confirmation, worker
publication, production acceptance, or final dynamic-cost changes.


## Existing Supabase maintenance responsibilities

The contract controller supports the original fixed local-socket maintenance
owner, `supabase_admin`, as well as its retained `postgres` path. The reviewed
connection channel must explicitly select one; actual session/current identities,
target container, database and system identifier remain bound. The Supabase owner
path preserves the original default container OS identity and never uses SET ROLE,
reads credentials, changes authentication, or falls back to TCP. Application
`costflow_business` remains a separate restricted runtime session.

Readiness and migration-default checks share the live maintenance ACL contract.
For the existing Supabase role design, an owner-created journal may retain
postgres's complete seven table privileges without grant option. Both named roles
must match the existing role attributes read from current catalogs. This does not
make the journal an anti-DBA boundary or remove existing maintenance DELETE and
TRUNCATE powers. Ordinary grantees, PUBLIC and added column ACLs are not permitted.
RLS, runtime's three privileges, policy, trigger and original 091/092 SQL remain
unchanged. No database grant or default privilege change is required. The shared
module is part of the original source-bound operational qualification, not an
independent authorization flag.

Overlapping approval imports retain the contract assignments of a newer completed split. The earlier contract task waits for the newer attribution output and processes only records still owned by its original split. Historical Speed forms keep the payee information table in the archived form and use the payment amount for cost allocation.

When a historical ledger import recorded a surviving approval and its retired aliases, native approval replay uses that recorded survivor. The source, organization, request number and every retired key must match the original import receipt. Multiple live parents or an unverified alias remain reviewable. A cancelled or rejected amendment without descendants does not compete with the approved successor of the same original approval. Competing approved successors retain their conflict.

An ordinary import that must repair the global supplier baseline still owns its
original split records. Contract attribution uses that record list and the affected
projects. Overlapping work keeps its financial publication fence until the newer
attribution has written its own receipt. An already completed global vendor job
can supply the original identity for recovering a missing contract child.
When one vendor run covers multiple split revisions, the earlier contract task
checks the vendor output for the individual source record and its current split
before accepting the newer attribution. If a later contract assignment updates only some
of a record's split lines, all billable lines must still have the same completed
contract publication. The unchanged lines keep their split revision.
When multiple sources share a contract, the import fingerprints its own changed
physical records. Split, supplier, contract and financial jobs retain all affected
payments, including those from the other source.

Historical Payment expense lines may store a project as typed text. Each line
keeps its own project and amount. In the earlier Payment form, the Amount(USD)
column supplies the currency. When the same numeric control is labeled Amount,
it preserves the line value. An approved payment still needs an explicit
currency. Payee instructions and attachment tables remain in the archived approval.
For the historical project-expense template, accounting-only continuation rows
stay in the archive. Client refunds keep their original project, refund reason and
amount in FLOW and use the existing non-hard-cost Payment classification.

Daily SFH upserts compare the former and current owners of changed contracts.
The import queues payments for the matching project and supplier, including
existing assignments and records awaiting their first FLOW publication. A moved
contract refreshes both financial owners. An unpaid contract can refresh its
project without creating payment jobs. Unchanged input produces no new jobs.
When a contract correction advances FLOW, supplier resolution verifies the
original split, contract and vendor publications for the full set of siblings.
Scheduled SFH corrections record the FLOW revision they publish. For an older
scheduled receipt that omitted that revision, the contract and FLOW output
must share their original database transaction and creation time.
If a queued financial job revisits a raw project group after another job
retired it, the publisher checks its historical publication and its absence
from the current project directory. The group stays absent from the result.
A name may appear and disappear between two approval pages before its first
cost publication. In that case the financial job verifies the group against
the same import's completed supplier output and original receipt.

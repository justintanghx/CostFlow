# Explicit source amount pairing and historical repair

An explicit `flow_split_amount` list is positional financial evidence. Empty
positions and invalid/non-finite values must not be discarded or coerced to
zero. Complete dictionary-code/display-label pairs form one entry; repeated
codes, zero and negative amounts remain separate source entries. Pairing keeps
the former numeric-token row IDs (0, 2, 4, ...), preserving their edit anchors.

If explicit amounts cannot be paired with the generated project/code entries,
the automatic result is one unallocated total row with
`split_amount_mapping_unresolved`. It retains the original source text and flow
total, has no automatic recognized Cost Code, and displays a review warning in
Workflow and Cost Code. Display aliases cannot refill the empty automatic code
from source text; explicit manual code choices, including an empty choice, remain
authoritative. Multiple unresolved projects receive no guessed project identity.
Re-recognition and retained historical recognition cannot assign that total to
one code. Manual resolution remains possible through the existing split/edit
entry. When `flow_split_amount` is empty, clearly anchored dollar allocations in
the reason/details fields are matched to complete project tokens before any
positional heuristic. Complete coverage, exact cents and an exact source total
are required. Repeated project entries, zero and negative amounts are retained;
ambiguous aliases, partial coverage, conflicting fields and mixed allocation/rate
evidence remain unresolved. Pure rate/weight descriptions retain the existing
path. Unknown labels without a recognized project anchor remain outside this
narrow proof; the change does not establish that all free-text amounts are safe.
If all positions pair but their sum differs from the flow total, each original
amount is preserved and the difference is flagged; amounts are never scaled.
For a single unsplit row, the existing nonempty flow total remains authoritative
and a differing detail amount is flagged; a missing total uses the valid detail
amount. When code/display entries and amounts pair but project positions do not,
each known code and amount is retained with ambiguous project identity instead
of distributing those amounts across a different project count.

## Historical migration contract

`source_code_display_repair_plan` is a pure planner. It does not write, enqueue
jobs, authorize a rollout, or constitute completed historical correction.
The original release task remains the only production writer.

1. In a read-only, repeatable snapshot, bind the deployed old engine, candidate
   engine, source row and override revision, dictionary, existing split tree,
   contract-assignment absence, and output revisions. Compare both algorithms
   using the same effective source and dictionary. Scan all active sources;
   report the complete denominator and every rejection reason.
2. Automatically eligible repairs are exclusively proved code/display splits:
   exactly two former leaves per new entry, unchanged source totals, retained
   numeric IDs and exact former automatic structure/amounts. Every former leaf
   needs explicit `__amount_origin_v1: auto`, no other leaf overlay, and an
   explicit boolean `has_manual_contract_override: false` from the current
   assignment table. `is_user_modified` alone is not amount ownership evidence.
   Preserve matching manual project identities; reject manual or unknown
   amounts, manual code states (`user` or `manual_override`), any contract or
   remark/inclusion overlay, inconsistent projects, and revision conflicts.
   Ambiguous total rows require separate review, not this narrow retirement
   migration. Source amount overrides and source-version drift also block it.
3. Rehearse the exact migration and inverse on disposable PostgreSQL with real
   projection jobs. Verify a repeated run is a no-op, stale expected revisions
   reject, concurrent edits survive, and a forced failure rolls back atomically.
   Save before-images inside the existing audited recovery mechanism; do not
   create a second backup system. The production database must not be the first
   execution of either direction.
4. Under the existing authoritative mutation transaction/record guards, lock
   source inputs, split rows, and relevant assignment scope. Revalidate all
   hashes, versions and absence probes. Absence itself requires an insert fence
   (existing mutation advisory guard or serializable conflict protection);
   locking only current assignment rows cannot prevent a new assignment.
5. Update only planned recognized fields, split amount/basis/warnings of retained
   numeric rows. Keep project fields and original source text. Retire the extra
   display leaves with an auditable tombstone, never a physical delete. Increment
   revisions, retain exact before/after images and row identities, and enqueue
   the existing scoped flow/project publication in the same transaction.
6. Read back authoritative leaves, published projections and installed client.
   For example, four source amounts of 80, 10, 7 and 3 must produce exactly four
   leaves totaling 100, with unchanged source fields and retained manual project
   ownership. Verify related project/code/contract totals and unrelated protected
   rows. Do not report completion while the job or publication is pending.
7. Rollback uses exact before-images only if current rows still match the recorded
   post-migration revisions and hashes. Restore changed fields and retired-row
   state in one audited transaction using new monotonic revisions, then republish
   the same scope. If a user changed a row after migration, stop and resolve that
   conflict; never overwrite the newer edit with an old image.

## Release limits

Focused domain and projection tests do not replace the final retained product
Gate, real PostgreSQL migration/rollback rehearsal, signed client/installed UI
acceptance, production backup preflight, or the original writer's deployment
review. Source code and an approved plan alone are not an online fix.

## Additional controlled repair paths

`single_pair_repair` handles separately proved one-code/display-pair historical
trees. Its narrow planner binds the previous automatic shape, source revisions,
project identity, amount ownership and contract evidence. The projection guard
quarantines a changed source as one unresolved total rather than combining a new
automatic tree with stale manual entries. Its apply/restore operations retain
the existing audited mutation and publication path; later manual edits block
restoration.

New single-pair repairs also bind the complete original published FLOW frame
inside the locked forward audit. Restoration rejects a missing frame. Only the
private former-engine builder bound to the exact compensation job and audit can
run those jobs; an ordinary builder is rejected. The worker compares every
restored business field with the audited frame before committing, allowing only
new output revisions and timestamps. A different result aborts that transaction.

`automatic_projection_repair` handles an explicitly reviewed scope with no
persisted split input, including tombstones, and no manual or unknown amount
ownership. A preview binds full source/current output fingerprints, dictionaries,
project owners, contracts, retained recognition and algorithm hashes. Enqueue
rechecks that manifest under the normal dependency guard and submits only the
existing four domain jobs. Two checks in the normal FLOW worker verify the same
inputs before mutation and every persisted output field before publication.
No source or derived table is directly rewritten by the producer.

An enqueue receipt means accepted for processing. Completion still requires all
four jobs, financial/publication coverage and actual client content. A fresh
preview after integration must preserve the reviewed business outputs while
binding the final candidate hashes; an older-image preview is not a commit
manifest. The reviewed scope excludes records with changed project identity or
unproved code alignment instead of relaxing protection to include them.

If outputs have committed, compensation requires an inverse manifest against
the current after-state and the exact former algorithm. Pause the ordinary
executor, verify no leased/running work remains, and run only the compensating
job IDs through the existing handlers in a separate maintenance process. Resume
the ordinary executor after complete readback or a documented recovery decision.
Cancellation alone cannot undo a published generation. The retained PostgreSQL
rehearsal exercises all four forward and four compensating jobs with monotonic
output revisions and unchanged source/input tables.

The compatibility baseline includes the current server's project aliases and
owner resolver. The historical deployed owner DDL is retained only as a test
fixture; no additional production schema migration is introduced. Workflow
display changes explain unresolved amounts and suppress guessed code aliases on
the current image baseline, preserving the separate standard-name release's
ownership.

Keep the published client source as the canonical presentation baseline. If the
server still uses an earlier presentation implementation, prepare its narrow
amount backport against that exact immutable image and record the source/file
hashes separately. Do not replace canonical client files with older server
copies. Retain intervening server changes outside the reviewed overlay, and
verify the built image before a coordinated production write window.

Project publication must lock every input it will seal before writing. Legacy
structural operations and direct financial rebuilds must include sibling source
records in that read fence, just like explicit scalar edits. Freeze the original
financial/comparison write projects before adding those read dependencies, and
retain only that frozen write set in the job. Read-only related projects must not
become financial writes. The existing post-lock scope comparison and publication
proof rejection remain in force. Verify the actual server image: a host checkout
can lack the deployed owner and publication-proof compatibility changes and is
not a substitute for image-based PostgreSQL acceptance.

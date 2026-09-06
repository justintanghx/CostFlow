# Approved implementation: cloud resources and client repair

The user approved execution of the three accompanying design documents on
2026-09-05. Their earlier planning-only status records the diagnostic phase;
implementation is now authorized. Production maintenance, migration and release
still require the concrete recovery/readback package specified by the plan.

Baseline: GitHub main `1b498dbb310ecc818bdbdd70b7f85edab18bdd16`, tree
`c40f4d8e443bc38550e9ec17657ed521fafadc29`. Task branch:
`codex/cloud-client-repair`, checkout:
`C:/Users/thuai/.codex/worktrees/20260905-cloud-client-repair/CostFlow`.
The primary checkout and its untracked files remain untouched.

## Verified candidate closure

The 18-item source candidate is frozen and pushed on `codex/cloud-client-repair`
at `8f9774a54f2f06986e4058ccc2c6f91962d6a3ad`, tree
`aa88d5fd37e69be130779aa3f9a6145e63cfa5c8`. Its complete quality gate passed
with exit 0: 6,261 passing JUnit cases, one retained opt-in skip, zero failures
or errors. Qt isolation recorded 677 passes; real local PostgreSQL recorded
189 passes. Compile, maintained/touched-source Ruff and generated docs passed.
The receipt is
`C:/Users/thuai/.costflow-release/cloud-client-repair-20260906-gate-8f9774a5/quality-gate.json`.
Source and gate identities were read back with a clean tracked worktree and
matching remote branch. Historical format/lint debt remains advisory.

This closes source-candidate verification. Signed installation, actual
independent desktops/browser downloads, 4 GiB production-equivalent load and
data-bearing production-version migration/rollback remain release acceptance
boundaries, with no candidate deployment or production migration claimed.
The four separately authorized log-reader cancellations are already recorded.
The checklists and earlier pending statements below are historical checkpoints,
not a replacement for this final candidate receipt.

The user then approved a separate follow-up batch of nine requirements,
recorded in [the supplier unification plan](../supplier-unification/plan.md).
That work continues from this candidate on `codex/supplier-unification`, keeping
the validated branch unchanged. Its future changes are not covered by the
8f9774a5 quality receipt.

## Implementation progress

- [ ] A: coalesce concurrent reads, bound memory and construction, lightweight
  manifests/persisted outputs, diagnose daemon CPU, trustworthy focused checks.
- [ ] B: common financial facts, subject-level merged amounts/overrun, contract
  labels and split relationships, consistent derived views (7, 9–12).
- [ ] C: own-user ten-step edit history, smooth freeze/arrows, English summary,
  local links and selected supplier downloads (2, 8, 13, 16–17).
- [ ] D: retire translation and desktop backup code/resources, bounded import
  preview, shared source success timestamps (3–6).
- [ ] E: local financial ledger draft/compare, authoritative atomic accounting,
  Ramp matching, full/partial imports, manual preservation and deletion (18).
- [ ] F: focused real integration terminals, documentation regeneration once,
  retained final candidate gate, review, commit/push and release handoff.

### Completed e32f6f2a gate and retained read-scope fixture correction

The frozen e32f6f2a/tree accb27f8 full gate completed every section with exit 1.
Compile, maintained/touched-source Ruff (137 files, no added diagnostics) and
generated documentation passed. JUnit recorded A: 5,396 cases, two failures and
one retained opt-in skip; B: 677 cases, zero failures/errors; C: 189 real
PostgreSQL cases, zero failures/errors. The immutable receipt remains at
`C:/Users/thuai/.costflow-release/cloud-client-repair-20260906-gate-e32f6f2a/quality-gate.json`.

Both failures were independently confirmed as retained fixture/expectation
drift. An empty project edit scope does not remove the existing organization
read grant; its metrics test now asserts both actual project rows, while the
existing forbidden-project and empty-edit-scope mutation denial tests remain.
The cost-report mock now answers the exact lightweight active-project-ID query
and checks its organization parameter. Product authorization and queries are
unchanged. The complete affected three-module focused selection passed 143
cases in 27.53 seconds, including the retained write denial assertions; Ruff
passed. No costflow code changed, so a second documentation generation is not
needed. A final frozen candidate gate is still required after this correction.

### Final runtime, history location and ledger confirmation closure

The gate on 967f3de1/tree af90e0d3 was intentionally interrupted before these
source changes. Its preserved interruption receipt is not a green gate.
The following four final scope findings are now implemented and reviewed:

- Current-contract FLOW pages and remaining organization/desktop views publish
  shared compressed transfers in the existing background job executor. The four
  optimized single-project financial views retain their existing publication
  path. API startup opens its pool without constructing a whole FLOW graph;
  old-client first-access warm/retry behavior remains covered.
- Migration 053 adds a replaceable cache bounded to 128 entries and 512 MiB of
  compressed data per organization (64 MiB maximum per payload), with at most
  16 active preparation jobs and one constructing worker at a time. Cache
  identities bind scope, query, cursor and committed delivery generation;
  permission pages additionally bind the authenticated actor. Ordinary view
  bytes are shared across users; private preferences are attached separately.
- Generation checks reject committed events awaiting delivery and use delivered
  order, so an earlier allocated event committing late cannot preserve stale
  data. API reads, worker construction and same-generation reuse also check
  current project output heads, schema and uncovered failed/cancelled jobs.
  A failed upstream rollup cannot certify an older summary as current. Transfer
  publication emits no business SSE event and does not invalidate its own pages.
- The desktop waits up to 90 seconds only for explicit shared preparation,
  preserving the requested identity and actor. Closing the adapter cancels the
  wait; other failures remain visible immediately. Invalid views, unsupported
  cursors and stale/malformed FLOW cursors are rejected before job admission.
- Personal history now exposes an explicit location action, selecting the first
  affected location for a batch. Stable identities cover ordinary grids,
  custom columns, budget versions, metrics and off-process payment details.
  It preserves filters/folds; unavailable or hidden targets show a message.
  Budget moves are found by version identity in their actual current project,
  including after undo/redo. Location performs no business mutation.
- Each new ledger import requires explicit confirmation that all amounts are
  USD, the existing accounting base currency. Local and server guards reject
  missing/false/non-USD confirmation before accounting. Preview shows payments,
  refunds, ledger net, created/updated/retired cost, newly included flow cost and
  cost-detail amount delta. The last value is not presented as dynamic-cost
  change: the common pending-cost/contract rules still determine subject totals.
  Preview confirmation binds the currency and these amounts.

Focused evidence: history/composite UI plus cloud runtime recorded 174 passed;
ledger/history UI 21 passed; real ledger/budget move integration and explicit
currency guards passed. The final generic-transfer PostgreSQL run recorded
8 passed in 36.80 seconds, covering real 201-row FLOW paging (200 + 1), two
independent desktop cache stores, concurrent admission, provider restart,
late commit visibility and failed-upstream rejection. After adding request
preflight, its FLOW and query identity rerun recorded 2 passed in 12.53 seconds.
The retained API/migration selection recorded 189 passes and one obsolete
startup-warm assertion; that assertion was updated to the new startup contract
and passed its focused rerun. Two transport wait/cancel checks passed. The
read-only standards/spec reviewers closed all identified findings; they did
not substitute for running tests or installation acceptance.

Migration 053 was exercised only against isolated/local PostgreSQL. Actual
4 GiB simultaneous-login/import RSS and CPU, installed two-desktop convergence,
real browser downloads, signed installation/upgrade, and data-bearing
production-version migration/rollback remain release acceptance work. No
production deployment, database migration or installed resource deletion is
claimed. The retained full candidate gate must still pass on a frozen commit.

### Installed translation resource retirement and interrupted candidate

The third gate on 37a745de/tree 2970bef3 was intentionally interrupted when
the final scope audit identified missing old-install resource retirement.
Its exact task-owned process tree was verified and stopped before source edits;
`cloud-client-repair-20260906-gate-37a745de/interruption.json` records
`interrupted_not_passed`. It does not provide a green candidate receipt.

The new frozen-client migration discovers only CostFlow's private AppData
bundles/incoming bundles, active installation, Velopack root and the fixed
legacy Inno uninstall key. Source runs never scan installed resources. It runs
after login in a cancellable QThread included in normal/update shutdown waits.
The shipped catalog binds 34 old files, totaling 1,205,710,198 bytes. Each
component is fully checked and its literal plan recorded before deletion.
Unknown content, modified bytes, hard links, reparse paths and busy files are
kept, with a bounded modeless notice; component markers are deleted last so a
cancelled partial migration can retry. There is no recursive directory deletion,
shared Ollama lookup, business-data cleanup or cloud request.

Read-only review caught a check-to-unlink race. The final implementation holds
every ancestor and target with Windows handles denying shared write/delete;
the target's 128-bit file identity and SHA-256 are rechecked on the same handle
used for disposition. Empty directories also use held handles; Windows rejects
nonempty removal. Other operating systems fail closed. The relevant API
contracts are Microsoft's [CreateFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew),
[file identity](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info)
and [handle disposition](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-setfileinformationbyhandle).

Eighteen focused Windows checks passed, including actual open-file exclusion,
equal-length modification with restored timestamps, attempted ancestor rename
and target write immediately before disposition, cancellation/retry, preserved
unknown content, report failure and the real worker/controller shutdown path.
Both read-only review axes passed the resource-retirement slice.

A task-exclusive full-size copy rehearsal deleted all 34 catalog files and
freed exactly 1,205,710,198 bytes (about 1.12 GiB) from the copy. The elapsed
13.34 seconds includes post-operation installed-source hash readback. Every
installed source hash and the task's business-data sentinel remained unchanged;
a second retirement was a no-op. The exact copy and deletion manifests remain
in `.planning/cloud-client-repair/retirement-copy-rehearsal-20260906-01/`.
This proves the real filesystem service against full-size known resources,
not a signed installer/update execution; installed acceptance remains open.

### Second candidate gate and local database preparation

The complete gate on 43824cc9/tree 3bf8e99b completed with exit 1. Compile,
maintained/touched-source Ruff and generated documentation passed. A recorded
4,047 cases and one native worker crash; B recorded 677 cases, 15 failures and
six teardown errors; C recorded 182 cases and 22 failures. The preserved receipt
is `C:/Users/thuai/.costflow-release/cloud-client-repair-20260906-gate-43824cc9/quality-gate.json`.

The A worker exited inside Qt6Core with 0xc0000409. The atomic-worker module
passed its bounded diagnostic rerun (14 cases), so its sole crash cause is not
established. Review did identify an unsafe fake-window lifetime: a delayed
history refresh could create a child thread immediately before pytest-qt
removed its parent. The helper now invalidates its runtime, stops timers,
releases the test server, waits for worker completion with a bounded assertion,
and drains completion callbacks before deletion. The controlled late-refresh
case plus retained personal-history/atomic-worker checks passed 25 cases.
The gate retains native exit-code checking and its original lane allocation.

Cloud view fixtures now construct the actual MutationCommand dataclass, with
revision scope and replace semantics. Continuous frozen scrolling checks the
same anchor and within-column pixel offset, retaining footer synchronization
and no reload/mutation assertions. Removed content translation is asserted
absent while static English menus remain checked. These views/menu checks
passed 229 cases in 402.46 seconds; both read-only review axes passed this slice.

The C failures initially came from the older acceptance modules' documented
precondition: an existing application database, rather than an empty PostgreSQL
server. No failure was skipped. A read-only schema dump of production public/auth
(252,330 bytes, SHA-256 dc51715458c7ff811e7554c37f1a1537da5ac85df44e5708fcbf2bbdb6bacd2a)
was restored into the verified empty, task-owned local container. It contained
no table records. Supabase grant-target roles were created locally with NOLOGIN;
the existing restricted costflow_business login and ACL assertions remain.
The sole DDL adaptation was CREATE SCHEMA IF NOT EXISTS public because a fresh
PostgreSQL database already owns that empty schema. The existing shadow migration
implementation applied all 40 versions 013–052. This checks compatibility with
current production definitions on local PostgreSQL 16; it is not a production
migration, data-bearing rollback rehearsal or PostgreSQL-15 acceptance.

The retained PostgreSQL modules then passed 23 of 25 checks. Session-test cleanup
now deletes only its exact audit's compact event receipts before the referenced
mutation. Both remaining checks passed separately after repair. The project-
supplier fixture now performs actual publication in its existing isolated test
schema, avoiding other tests' source-manifest leftovers and preserving project,
vendor and contract identity assertions. Both read-only review axes passed.
The interrupted A lane was completed before candidate freeze: 5,347 passed,
one retained skip and 23 subtests passed in 257.11 seconds, with no native
worker exit. This is lane recovery evidence, not a complete gate. Only tests and
this verification record changed since 43824cc9, so generated costflow symbols
do not need another regeneration. Final gate remains pending;
these focused corrections do not change either earlier failed receipt.

A separate read-only production follow-up at 2026-09-06 10:40:29 UTC measured
CPU busy 7% and 1% in two one-second windows, available memory 1,383 MiB, and
business API memory 279.8 MiB. All ten containers were running, checked service
start identities/restart counts were unchanged, and no candidate was deployed.
Those samples support the earlier four-reader recovery only; concurrent-user
and import-peak performance acceptance remain open. Existing per-container CPU
and memory limits were still unset and were not changed.

### First candidate gate: failed and retained

The complete gate on 3e678ecb/tree c0f50722 completed with exit 1. Compile,
maintained/touched-source Ruff and generated docs passed. Lane A recorded 5,368
tests, 74 failures, one collection error and one skip. The same collection error
prevented B/C from completing, so no PostgreSQL/full-gate success is claimed.
The immutable failure receipt is outside the repository at
`C:/Users/thuai/.costflow-release/cloud-client-repair-20260906-gate-3e678ecb/quality-gate.json`.

The diagnostics archiver still imported the retired installer's optional 7-Zip
locator; that small locator now belongs to the diagnostics module. Migration
fixtures now cover every exact registered version while retaining checksum,
rollback, target identity and secret-redaction failures. These checks passed
68 tests in 5.86 s. No production migration or archive collection was performed.

The Qt gate exposed a real header boundary bug: view resets can request a prior
row's tooltip/decoration after that row disappears. Both header orientations now
reject out-of-range sections. Fifteen failed entry/locale/outline/link/close,
event and legacy-export checks passed in 14.79 s after this fix and updates to
fixtures for current grid-origin, queue and delivered-event contracts.

Twelve SQL/display failures passed in 5.84 s after their fixtures acquired the
mandatory ledger line identity, source success receipt, budget-tab presence and
split record identity. Subject overrun now asserts the approved own-level net
amount; source scans assert their bounded record scope. Contract links exercise
the publication reader and generation-bound stored extra, rejecting request-time
contract reads. Architecture inventory removes retired device-database references
and declares the ledger's configuration-only client construction; both retained
boundary checks passed in 0.66 s. None of these results converts the failed
candidate receipt into a pass. The corrected candidate requires a fresh full gate.

### Verification matrix maintenance before the candidate gate

The retained authority matrix now includes financial-ledger accounting and gets
its preview hash through the real preview API before validate/commit. Readiness
compares exact handler identities with the registry; adding an untested handler
still fails. Fixed counts no longer produce one failure per existing scenario.
The disposable-schema setup plus preview, validation, denied write, commit,
idempotent replay and stale revision passed against real PostgreSQL. Together
with the locale-pinned project import Qt entry, the latest check passed 2 tests
in 7.42 s. No production fixture or user workbook was used.

Historical 2.2.2 release identity tests now use four explicit immutable test
inputs; the validator defaults to the actual repository in production and a
separate check rejects an unrelated live version. Current Build dispatch and
legacy tail ordering are checked within their own branches. Hash, immutability,
PostgreSQL, permission and release assertions remain required. The retained
release/version pair passed 85 tests before detecting the missing ledger matrix
entry; that entry and its exact-coverage checks have since passed focused tests.
The authority-terminal rerun passed 41 former failures; the final ambient-locale
failure was fixed by selecting and restoring the test language explicitly.

Standards review passed. Spec review found that historical input isolation also
removed the current About/version wiring check. The replacement exercises the
shipping About method and reads its QTextBrowser using both the actual package
version and a changed sentinel version; hardcoding an old version fails. Only
the modal wait is substituted. Both cases passed in 1.54 s.

The shipping local-authority guard now precedes clearing a previous edit error,
as required by the retained entry check. Architecture and changelog text describe
the candidate's compressed reads, own-user history, local downloads, ledger and
retirement contracts. The final package shape has now regenerated Development
section 8 and Symbols once. The retained final gate is still pending; these
focused results are not a release or installed-client claim.

### Financial ledger file-to-accounting desktop terminal

The native Qt controller now has a focused file → mapping controls → worker →
private draft/reopen → actual BusinessApiClient → real API/PostgreSQL terminal.
It selects detail rows 2–4, skips the blank middle row and excludes the footer.
Local analysis and reopening issue no HTTP request or accounting write. Clicking
Next produces exactly preview and commit, saves the acknowledged ledger revision,
clears the retry command and requests a view refresh. Payment -100 and refund +20
produce two costs with authoritative incurred/paid/dynamic totals of 80; the
Excel bytes remain unchanged. This check passed in 7.44 s. Initial harness issues
were a keyword-only client argument and Windows' incompatible default async
loop; the harness now supplies psycopg's compatible SelectorEventLoop explicitly.

The display-cache input and repaint request are narrow substituted seams here;
their retained verification/publication tests remain separate. This is not an
installed two-client repaint claim. No user workbook or production data was used.

### Published bytes replace decoded project objects on HTTP reads

Migration 052 adds publication-produced compressed JSON, and project analysis
schema v4 makes the existing bootstrap queue older generations for rebuild.
The worker encodes incrementally, with explicit 512 MiB JSON / 64 MiB compressed
capacity failures. Existing JSONB/current-plus-previous generations remain for
domain readers and rollback; no production migration has run.

Desktop HTTP reads fetch the small manifest plus compressed bytes. The existing
bounded cache shares those bytes; it no longer decodes the large project into
Python row objects. A 256 KiB iterator inserts only the caller's own preferences
and the small revision/event envelope, with standard single-member gzip when
accepted and ordinary JSON otherwise. Both paths retain the existing response
shape/content hash, active-project and pending-job checks. Client requests now
advertise gzip through their existing verified decoding path. Streams run off
the API event loop; no large response-model serialization occurs on that loop.

Fifteen focused transfer/cache/client checks passed (4.57 s), including Unicode,
request-owner isolation, exact hashes, gzip refusal and capacity rejection.
The retained real PostgreSQL cold manifest/snapshot/pending terminal passed
(11.65 s). The same 10,003-leaf concurrent terminal passed (60.72 s total):
publication 46.882 s, sixteen reads 4.482 s versus 10.221 s previously, four
persisted blob reads, all four views retained in 2,629,633 estimated bytes.
Its 44,982,076-byte subject JSON metric is the decoded client body, not compressed
network traffic. SQL assertions reject HTTP reads of the JSONB row payload.
JUnit: `.planning/cloud-client-repair/runtime-transfer-large.junit.xml`.
This improves reads; first publication and real 4 GiB server/native-client
acceptance remain separate from these local measurements. Both independent
review axes passed the fixed 0ec03494...751e0a29 slice. The retained client and
migration catalog checks also passed (31 tests, 2.87 s).

### Budget reassignment in personal history

The existing budget-tab reassignment entry is now one personal edit across its
source and destination projects. Its inverse restores the original project,
all version/detail identities, tab order and exact legacy alias, including NULL
and surrounding whitespace. History retains bounded version/detail metadata,
not workbook copies. Only workbook versions already touched by active history
are read when bridging the owner's restored revisions. Forward mixed batches
containing reassignment remain unsupported; the existing menu sends one command.

Three real PostgreSQL paths passed in 16.75 s: amount edit → reassignment → amount
edit can undo/redo twice, with both legacy alias representations and unchanged
raw workbook/snapshot inputs; an absent source rejects without writes. Five
subsequent paths passed in 24.85 s: another user's empty-project ABA or content
ABA, revoked source-project permission, retained selection/content history and
split creation history. Rejections preserve the whole database/history state.
Initial validation exposed a stale source-project revision during redo; inverse
revision lookup and exact version bridging now use the restored project.
Standards review found that a restored tab lacked the derived current-version
identity needed to bridge a prior selection action. That identity now comes from
the already-read version metadata. The added selection → reassignment → selection
PostgreSQL terminal passes cumulative undo/redo twice (8.09 s). Spec review of
the original slice found no other defect. This checkpoint does not close
installed-client or final candidate acceptance.

### Bounded ledger upload and cumulative capacity

Local parsing and server accounting now share a 20,000-payment project limit,
including retained rows after partial imports. Parsing caps all selected ranges
together at 200,000 source rows / 64 mappings; empty rows do not count as payments.
Field-size checks are shared. Ambiguous prior-payment proposals are bounded
before expanding references; already confirmed replacements need no proposals.

Only POST /financial-ledgers/preview and /financial-ledgers/commit accept the
dedicated 16 MiB body limit. The commit alias uses the same authenticated typed
mutation, permission, session, revision and idempotency handler and refuses other
entity/operation kinds. Normal endpoints retain their configured limit. Bodies
are bounded while streaming, including absent or false Content-Length; accepted
bodies populate Starlette's request cache for downstream parsing. Desktop JSON
encoding stops before the limit and before any transport. Definitive capacity
failures remove the oversized retry command, retain the draft/costs, and show
bilingual limits. Local comparison capacity failure disables accounting visibly.
This route requires coordinated client/server rollout; none has been deployed.

Twenty-nine focused checks passed (4.83 s). Thirty subsequent domain, client,
normal API and Qt retry checks passed; the new Qt capacity check passed in 1.70 s
after comparing persisted JSON form rather than Python tuples. Real PostgreSQL
HTTP accounting above 1 MiB passed, then it and the retained recipient/excluded/
partial-import terminal passed together (10.96 s). They exercise no-write preview,
matched flows without duplicate costs, identity/session rejection, exact replay,
revoked session rejection and cumulative-capacity rejection. Initial HTTP testing
exposed the consumed-stream/empty-body forwarding issue, fixed via the request
cache. This checkpoint does not replace full deployment/load/UI acceptance.

Both review axes found a recoverable mapping regression: swallowing all merge
errors bypassed the prior-payment editor's rollback. Tentative invalid choices
now return to that editor before changing the previous tables. The duplicate
claim is removed, no draft change is emitted, and choosing a new payment can
continue. Its Qt terminal and retained capacity/draft terminal passed (1.70 s).

### Parent-bound split creation

Creation now participates in personal history with a readable added-row label.
Undo hides only the guarded new row; redo restores its retained inputs. Active
topology and source guards bridge exact own changes across field edits and parent
deletion, including first materialization and an empty rebuilt projection. A new
identity is checked against both retained inputs and all published rows before
record-scoped lookup, so it cannot overwrite an automatic row, even with another
record ID in the payload. This fixes the review's creation collision finding.

Two real PostgreSQL cases passed in 13.16 s: parent/capacity/identity rejection
without input/audit writes, and assignment/create/amount/parent-delete followed
by complete undo/redo twice with projection rebuilds and source fields preserved.
Two more passed in 10.76 s: net-zero create/delete preserves prior redo, while
another user's structural ABA still rejects old history atomically.

The desktop now sends the selected parent's verified revision when adding a
child. The server checks that version, active ancestry, record identity, supported
level and the parent subtree's current projects before retaining the automatic
tree. New rows retain the verified source record key. Parent/source/record scope
is included before input locks; a project-less total-flow parent cannot bypass
its children's project permissions. Root insertion retains its existing supported
levels and requires the source record's project scope. This API requirement needs
coordinated server/client rollout; no production deployment has been performed.

The new real PostgreSQL first-child terminal passed (7.17 s), covering stale or
missing parent revision, level/capacity rejection, cross-project denial, no
materialization/audit on failure, source-preserving input retention, actual
projection rebuild and deleted-parent rejection. Two retained structural cases
also passed. Qt structural/contract entry passed (6.12 s) after replacing its
obsolete SimpleNamespace command fixture with the actual MutationCommand type;
the parent revision is asserted in the dispatched request. The creation inverse
is covered by the subsequent checkpoint above; installed acceptance remains open.

### Personal split deletion and exact restoration

Interactive history accumulation is now bounded before retention/deep copy:
4,000 guarded effects and 4 MiB of encoded history per action, including the
aggregate of a forward batch. Capacity rejection leaves the whole transaction
unchanged and preserves undo/redo. The desktop gives a bilingual, actionable
message to select fewer rows. The existing ten-step limit is unchanged.
Seven pure history checks passed (3.86 s); two retained PostgreSQL batch paths
passed, and the capacity rollback check passed in 6.98 s after replacing an
incorrect fixture audit-count assumption with exact before/after counts for
edits, jobs and batch receipts. Qt definitive-rejection paths passed; the new
capacity message check passed in 1.52 s after correcting its test import.

Durable source guards now also cover supplier, remark/inclusion and contract
assignment history after a whole-flow rebuild publishes no rows. Internal
history restoration validates bounded retained leaves, live parent ancestry,
one live source, current projects and current contracts/vendors. A client
payload cannot enable this restoration path. First automatic materialization
bridges only exact assignment guards, including earlier commands in the same
atomic batch; legacy blank record keys still resolve through published identity.
Project/source/record locks retain their order when projections are absent.
Point cell edits and contract assignments now queue their exact source record;
contract recalculation retains only its assigned project scope.

Seven focused PostgreSQL cases passed in 32.91 s, including mixed net-zero tree
read-count verification and retained assignment/supplier contracts. Five further
cases passed in 26.81 s: the supplier/remark/assignment/delete history repeated
after empty projection for first automatic materialization, legacy blank keys
and one combined assignment/delete action, plus two retained import/edit lock
interleavings. They verify denied-project/source-change atomic rejection,
unpublished forward edits cannot use the internal inverse, and source-bounded
jobs. Review's assignment-guard repeated-read finding is fixed: those guards
share the same structural command cache and physical-row match.

Delete and restore now enter the owner's shared ten-action history. The inverse
changes only guarded deletion flags, restores precisely the children previously
active, and leaves source, recognized and monetary fields intact. Both directions
validate the complete subtree's current projects. Input and assignment guards are
read in two bounded batches; child restoration and editor revision publication
also use bounded batch writes. An assignment changed after deletion blocks an old
structural inverse. Exact own revisions/topology are bridged across cumulative
undo/redo; a net-zero delete/restore batch preserves redo.

Eight focused real PostgreSQL cases passed in 37.38 s: the five-action amount /
child delete / parent delete / parent restore / child restore sequence repeated
through complete undo/redo, including an empty rebuilt projection and net-zero
batch; another user's structural ABA; first automatic parent/leaf/legacy deletion;
and retained assignment/amount/project history. The SSE assertion now accepts
the revision-only history notification before checking the unchanged compact
project event. Assignment and flow-level input history after an entirely empty
projection, structural creation/update history and installed UI acceptance remain
open; this checkpoint does not close the full history workstream.

Both review axes found the same mixed net-zero boundary: field edits before or
after delete/restore could hide the structural command from the row summary.
The batch now preserves structural read commands and bridges the first topology
boundary once per record, independent of the last field command. Three real
PostgreSQL cases passed in 18.13 s, covering both mixed orders and the retained
five-action deletion/restoration cycle. The history result stays unchanged and
the prior undo/redo remains usable.

### Record-local structure history guard

Successful insert/delete/restore/full structural writes advance a record-local
revision in the existing revision authority. Split field history now guards
that token, bounded active topology and durable source identity, instead of
scanning the mutation audit for the latest structural edit. A retained row
cannot be reassigned to a different source record. Source guards remain present
after whole-tree deletion removes every published row.

Three retained automatic-mode field history cases and legacy whole-tree source
guard/restoration passed. A new real PostgreSQL ABA case passed (6.87 s): Bob
adds then deletes a sibling, leaving Alice's row and the active topology exactly
unchanged; Alice's old undo still conflicts without changing her row or history.
Its first attempt needed a missing initial edit added to the test fixture.
Structural inverses and continuity across the owner's structural actions remain
open; this checkpoint establishes their guard only.

### First automatic deletion and structural scope

Follow-up review tightened three boundaries. Current published project
recognition is checked alongside retained input projects, preventing deletion
through stale materialized ownership. Split SSE fan-out contains only row ID,
revision and deletion state, with a hash of that compact signal. A P2-only SSE
reader receives no P1 amounts or recognized/source fields. Removing the outer
recursive SQL sort lets PostgreSQL stop at the capacity threshold; deterministic
ordering happens after the bounded read. This follows PostgreSQL's
[recursive CTE evaluation contract](https://www.postgresql.org/docs/16/queries-with.html).
Three real PostgreSQL checks passed (12.78 s), including stale P1 input/current
P2 projection permission rejection, P2-only serialized SSE content/hash, and
EXPLAIN ANALYZE showing 1,001 recursive rows consumed from a 2,001-row subtree.

The first deletion of an automatic leaf or parent now accepts its published
revision and materializes its source-preserving inputs. Subtree discovery is
bounded at 1,000 rows, checks every descendant project and rechecks the scope
after waiting for record serialization. Changed scope, stale revisions, denied
projects and capacity failure roll back without an edit or materialization.
Deleting a parent also advances child editor revisions and emits an event for
each affected project. Jobs derive their record/project scope from persisted
inputs and published rows, without trusting a client's project hint. Legacy
blank record keys are retained from verified record identity before deletion,
so restoration can target the original source after the projection is empty.

Real PostgreSQL automatic leaf/parent deletion and legacy restoration passed;
the parent case plus three retained mutation contracts passed in 7.09 s. The
legacy case and three existing automatic-mode history cases passed in a focused
run that initially failed only its lock-observation fixture. Using live
`pg_locks` instead of a transaction-cached activity snapshot made that concurrent
scope-change test pass (6.67 s), verifying atomic rejection after the record
wait. Structural personal history and the installed UI terminal remain open.

### Deleted split inputs remain authoritative during rebuilds

Follow-up review found and repaired two boundaries: deletion closure now uses
retained manual parentage before automatic parentage, preserving a child moved
out of a subsequently deleted parent; global loading filters current source
keys/legacy record IDs in SQL before fetching split history. Unrelated inactive
tombstones and their raw payloads are not fetched. Four focused checks passed
in 10.61 s; the moved-child PostgreSQL test first rejected its test-only Decimal
payload before reaching the mutation, then passed after using a JSON-compatible
amount (6.82 s). This is not production memory or structural-history acceptance.

Inspection for structural history found that the projection loader omitted
deleted split inputs, allowing automatic recognition to recreate removed rows.
Both scoped and global loaders now retain tombstones through the packed worker
input, filter them from visible manual rows and exclude their automatic rows
and descendants from the merge. This also handles a wholly deleted tree and
Ramp's automatic-refresh branch. Restoring the retained inputs permits their
rows to be published again.

Mixed trees containing the desktop's manual UUID rows can refresh matching
automatic siblings. Unmodified automatic amounts follow the current source;
manual amounts and raw project/code fields retain their authority. Real
PostgreSQL delete/source-change/rebuild/restore passed for source-scoped,
global and Ramp paths (7.17 s, included in the 7.98 s focused run, and 7.28 s).
Seven checks in that focused run passed; one old SQL-shape assertion requiring
deleted-row exclusion was replaced by a deleted-input/visible-output assertion
and passed separately (3.97 s). Structural first-entry materialization,
personal structural inverses and their cross-client terminals remain open.

### Current budget version selection history

Changing the current budget version now records a version-choice inverse and
bounded version identities/revisions, without retaining workbook contents.
Selection advances the tab revision, so a different user's ABA switch cannot
be mistaken for an untouched tab. Exact own version boundaries bridge content
and tab history; unrelated later imports or edits still conflict. The menu
shows the project and source sheet/import time/amount of each version.

Four PostgreSQL cases passed (20.04 s): two repeated six-action content,
selection, delete/restore histories; equal selection and net-zero switch
batches preserving redo; another user's ABA and a newly imported version
refusing old history without writes. Content snapshots/recognized inputs/raw
source JSON remain unchanged throughout the selection paths. Ruff passed.
Structural split history and installed-client/full-candidate acceptance remain
open. Permanent budget deletion keeps its existing explicit irreversible
confirmation and is outside personal history; no workbook archive is added.

Review additionally covered a mixed net-zero batch ending in tab restoration,
after switching away and back. Version bridging now uses the affected tab's
initial/final version metadata rather than its last command kind. The real
PostgreSQL mixed batch completes two cumulative redo/undo cycles (9.21 s).

### Budget cell and input history

Current-budget edits now retain only changed input cells/settings and guarded
input hashes, without copying each workbook into personal history. Original
imported JSON and original columns remain untouched. Disjoint row insertions,
deletions and cell changes use indexed row matches rather than a quadratic
sequence comparison. A 10,000-row sheet with separated changes retains under
2 KB in the tested case. History is bounded to 20,000 changed inputs/2 MiB per
budget action; an excess visibly rejects and rolls back the edit.

The dropdown includes cell addresses and old/new values. Exact version/tab
relations support continuous sheet edits and delete/restore steps, including
equal saves and net-zero batches, while refusing another user's ABA edit or a
newly imported version. Four focused checks passed (14.71 s), followed by the
menu-description and two net-zero batch paths (three PostgreSQL checks,
14.89 s). Current-version selection and structural split history, native UI
acceptance, final documentation regeneration and final gate remain open.

Independent review found two budget follow-ups: restoring all inputs could
normalize unrelated legacy NULL/blank values, and capacity was checked too late
for many removed dictionary keys. Inverses now write only changed inputs and
retain SQL NULL, blank text and JSON null distinctly, including nullable header
rows. Delta size/count checks run before each append and before splice slices
are allocated. Five checks passed (18.08 s): both unchanged/changed legacy-empty
input histories, early capacity stop, atomic capacity refusal preserving redo,
and the retained cell/tab cycle. Ruff passed.

### Project child flag in personal edit history

The existing project child-flag edit now participates in the same ten-step
history as project names/numbers, including continuous multi-step undo/redo.
History retains only the flag and legacy parent-key inputs from source JSON;
restoration preserves absent keys, legacy child markers, real parent identities
and unrelated imported content. Equal flag saves retain their encoding and do
not clear redo. Descriptions use bilingual Yes/No rather than code values.

Six focused PostgreSQL cases passed (25.20 s): repeated flag/name cycles from
three legacy encodings, equal-save redo, a different user's ABA refusal, and
retained project/vendor delete/restore name-conflict protection. The existing
typed master input contract also passed. This does not close the remaining
structural/budget/custom-column history or installed-client acceptance work.

### Custom columns and their cell history

Column creation, label/type/order edits, deletion and restoration now share
personal history with project/summary custom cells. Typed inverses restore the
column metadata and retained deletion state; they do not replay or delete cell
contents. Column history stores only bounded cell identities/revisions/deletion
flags (up to 10,000 project rows), and cell writers take a shared column lock.
A column undo cannot hide another user's new, cleared or ABA-edited cell.
Exact own column/cell restoration bridges only its original related revision;
equal saves preserve redo without accepting another writer's revision.

Focused PostgreSQL evidence: three new-cell/cleared-cell/ABA refusal cases and
the retained cross-view ten-step cell case passed. Two repeated column/cell
cycles and no-op cases plus three retained cell/column conflict cases passed
together (20.40 s). The later-column-conflict rollback, repeated five-step
create/cell/rename/delete/restore cycle, and initial-empty-input preservation
passed together (14.37 s). A conflict after the first selected undo restores
neither step and leaves both history and all cells unchanged. Ruff passed.

Review follow-ups add the same exact relation bridge at the net-zero batch
terminal, in both cell and column directions (two PostgreSQL cases, 10.68 s).
The common mutation/history prelock also locks all canonical column identities
in sorted order before revision locks, with shared cell locks and exclusive
metadata locks. Two real concurrent-client cases passed (10.17 s): opposite
column batches and a history move versus an opposite batch. PostgreSQL confirms
the second writer waits on the first before any edit, then receives the normal
revision conflict with no partial writes or extra personal history.

### Budget tab deletion and restoration history

The existing soft-delete/restore operations now retain an explicit tab-state
inverse and bounded version identities/revisions, without storing or restoring
workbook contents. A later budget edit or import invalidates the old operation.
All budget mutation kinds now acquire their canonical project scope before
revision locks; a move includes both projects in the shared sorted prelock.

Three PostgreSQL cases passed (13.60 s): repeated single/cumulative tab history,
unchanged complete workbook versions, no snapshots in personal history, and
refusal after another user's current-budget edit or typed import. The retained
budget/custom typed-mutation roundtrip passed (7.07 s). Current-version
selection, sheet content deltas and other structural operations remain open.

Review found the separate file-import entry still wrote sheets in input order
without project prelocks. It now resolves all sheet hints first, locks their
projects in the shared sorted order, and rechecks each name-to-ID match before
writing any version. Sheet ordering within one project is preserved. The actual
XLSX parser and file-import transaction passed against a concurrent opposite
two-tab history move: PostgreSQL confirms the importer waits, then both finish;
four versions remain, exactly two current, imported amounts 100/200 persist,
and old redo refuses to overwrite them. That PostgreSQL case and the retained
import revision test passed together (7.56 s).

### Persisted desktop project snapshots

Large-project focused terminal: 10,003 real PostgreSQL flow leaves produced
10,007 subject snapshot rows. Eight concurrent readers completed sixteen reads
across subject/supplier/fee/payment; each view loaded its persisted payload once,
all readers agreed on revision/hash and retained their own preference overlay.
An injected failure would reject any HTTP-side reconstruction. The validated run
took 63.17 s: publication 42.852 s, sixteen reads 10.221 s. Subject wire JSON was
44,982,076 bytes; its Python object exceeded cache admission, so only three small
views remained (95,728 estimated bytes), within the 128 MiB cap. The shared in-flight
load still served the concurrent subject readers. This exposes remaining cost of
large generation rebuild/serialization; it is not a 4 GiB server RSS/load verdict.
JUnit: task-local `.planning/cloud-client-repair/runtime-large-validated.junit.xml`.
The initial run lacked output-volume metrics; the retained test now asserts the
large fixture reaches the subject snapshot and records rows/wire/cache evidence.

Migration 051 and `project_analysis.v3` extend the existing atomic project
publication with validated desktop snapshots for subject, supplier, fee and
payment views under presentation contract v3. The shared runtime builder moved
out of the HTTP app; the worker uses the same builder and its existing injected
transaction reader. Concurrent candidate queries serialize on that cursor, and
cancellation still drains the builder before releasing it. One view is built at
a time, with a 100,000-row preflight ceiling; current plus previous generations
are retained. Normalized rows, candidates, financial facts, hashes and metadata
are published with the raw sibling outputs in the same transaction.

A cold project manifest query reads one small persisted metadata column. A
snapshot reads its stored payload through the bounded cache, keyed by published
revision/hash, then attaches the caller's own small preferences. It does not
rebuild, normalize or hash the entire view. Every request verifies the active
project and pending project jobs before reusing RAM. Queued/running jobs and
new failed/cancelled jobs expose an awaiting-publication failure; a later repair
records already included terminal jobs without deleting their audit history.
This ordering does not rely on transaction-start timestamps.

Focused evidence: the existing publication/rollback path passed (9.50 s); 43
retained runtime/candidate checks passed (8.98 s); eight cancellation/cache
checks passed (4.07 s). Three PostgreSQL cases passed (21.26 s): actual cold
manifest/snapshot API requests for four views, two authenticated preference
overlays, invalid scope refusal, a backdated pending job, failed-job recovery,
cancelled ledger publication recovery, and foreign-project ledger publication.
The cold-manifest assertion excludes the separately completed startup FLOW
warm-up; each manifest makes exactly one provider metadata query and each cold
payload two persisted-output queries. Exact client-side content hashes agree.

This is not full performance acceptance: legacy v1/v2, organization aggregate
views, and FLOW continue through their retained bounded paths. Actual large
dataset construction/RSS, installed-client convergence and the release
environment migration/rollback remain open. No production migration occurred.

Review follow-ups cover all actual unfinished worker states, including committed
`leased` and retry-delayed `failed` (the extended PostgreSQL/API case passed,
11.83 s). A global master-input generation now also invalidates dropdown
dependencies in other projects. Those projects copy their existing analysis
rows and already copied financial facts into the new generation before building
desktop presentation; no unrelated cost analysis is run. Their original raw
view hashes remain unchanged. Actual project-master rename/delete, four real
worker jobs, fresh API clients and another project's candidate list passed in
two PostgreSQL cases (14.87 s), with an assertion refusing that other project's
cost-scope builder. Candidate-related jobs expose pending state across projects.

Candidate-only publication preserves the original financial snapshot's terminal
job coverage. It cannot acknowledge a newer failed cost edit merely by copying
old rows. Two PostgreSQL/API cases passed (16.25 s): a real pending-cost edit,
dead/cancelled publication, another project's rename and successful four-job
refresh remain visibly pending until the affected costs are actually rebuilt.
The copied raw hashes stay unchanged, repaired hashes change, and failed-job
audit state remains intact.

The complementary recovery case distinguishes foreign scoped master jobs: a
candidate rebuild may acknowledge their dropdown dependency while retaining
the old coverage for this project's financial work (including global jobs).
Four PostgreSQL/API cases passed together (26.45 s), covering both false-ready
prevention and successful recovery after dead/cancelled foreign master work.

### Commit-ordered multi-user notification delivery

Real PostgreSQL reproduced the remaining global sequence race: one transaction
allocates a smaller source event number but commits after a second client's
larger number was already read. SSE previously skipped that late commit.
Migration 050 retains immutable source allocation/audit identities and adds an
independent delivery cursor plus a small transactional counter. Readers publish
at most 2,000 committed events under that short counter lock; business mutations
and compute jobs never acquire it. An indexed empty probe avoids repeated scans
of retained history. Lock and statement deadlines bound delivery work.

SSE, runtime snapshot cursors, incremental Flow reads and mutation/history/batch
acknowledgements now use the delivered cursor. Receipt translation happens after
the business transaction commits and also on idempotent replay. NOTIFY wakes
for any source allocation, including one numerically below the delivered cursor.
A competing publisher finishing between receipt lookup and delivery does not
turn a saved edit into a false pending failure. Native driver cancellation and
dedicated LISTEN connection cleanup remain retained.

Focused evidence: two real PostgreSQL delivery/scope-gap cases passed (9.57 s);
the extended two-client late-commit/rollback/replay/single/batch/undo receipt path
passed (7.08 s), including an independent publisher winning the receipt race.
Two retained history/batch tests passed (11.42 s). Ten focused SSE/native-driver
checks passed (4.41 s); the lower-allocation wakeup check passed (3.73 s).
An isolated legacy-cursor upgrade/reapply test passed (6.63 s), with table-wide
UPDATE revoked before verifying the actual column-only delivery grant and denial
of audit-field edits. Source rollback consumes no delivery cursor.

Review follow-up: migration 050 also retains compact source/delivery mappings
for interactive mutation audits, atomically with publication. They share the
mutation audit lifetime, independently of the 180-day notification payload
retention; runtime can insert/read but cannot modify a retained mapping. Single,
batch and undo replay remain successful after notification expiry and do not
repeat any writes. The three focused PostgreSQL cases passed (13.14 s), including
expiry with unchanged mutation count, profile values and zero new notifications.
This schema is still unreleased; the migration backfills existing live receipts.
The final source identity is the maximum across both retained mappings and live
interactive notifications, including cross-project events straddling delivery
batches. A partly published mapping cannot acknowledge an earlier cursor. Four
focused PostgreSQL cases passed (16.08 s), including a one-event batch boundary.

No production migration or rollout has occurred. Startup readiness now requires
the delivery schema. Deployment/rollback must coordinate the API cursor contract
and reconnect clients to an authoritative manifest; simultaneous old/new API
instances must not advertise different cursor meanings. Full desktop/SSE content
convergence and release-environment migration/rollback acceptance remain open.

### Ledger comparison publication after reimport

Saved comparisons now also refresh inside the existing background project
publication after a relevant Flow/recipient/inclusion/ledger/cost generation
changes. One bounded organization Flow read serves the saved ledgers, and a
small derived generation marker skips that work for unchanged inputs and
unrelated profile/preferences edits. Ramp candidates are indexed by exact
amount before name ranking. Comparison writes and all affected project heads
share the existing transaction and input-generation fence; this does not alter
saved ledger lines/revision, user costs, payment children or inclusion flags.

Migration 049 adds only the derived marker; project publication schema v2
requests a background refresh for older heads. It has been applied only in
isolated PostgreSQL fixtures. Three focused publication tests passed (16.88 s),
including source amounts 50 → 55 → 45 refreshing mismatch/match without another
ledger import, exact ledger-input preservation and skipping comparison after a
profile-only edit. A separate real PostgreSQL case passed (8.04 s): a job scoped
to another project also republishes this project's changed ledger annotation;
when the flow later belongs here, an existing off-process cost is retained and
explicitly marked for review, without creating or silently removing costs.
All four sibling views converge on the same published revision. The focused
domain cases and changed-file Ruff passed; native entry and independent-client
SSE convergence remain open.

Checkpoint review found two boundaries and both were repaired. All saved manual
Ramp selections now require reconfirmation when their candidate generation
changes (including amount/recipient changes); automatic inclusion by this same
ledger does not by itself invalidate a selection. The visible annotation explains
why the old selection needs review. A real PostgreSQL reimport/publication/source
change path passed (8.93 s), including an amount becoming equal again without
silently restoring the old manual approval.

The shared comparator now bounds total ambiguous candidate links and expanded
source-row references before returning a result; background annotations also
enforce the reference bound before expansion. This includes large same-number
payment groups, whose per-row references could otherwise grow quadratically.
The analysis dialog shows failure, clears stale results and disables accounting
when the comparison cannot finish. Twenty domain checks passed (3.85 s), and
the focused Qt failure path passed with the prior domain run (21 checks,
4.26 s). No input is truncated or reported as completely compared.

Follow-up review covered identity replacement and repeated collisions. If a new
vendor identity creates a new same-name/same-amount Ramp group, that current
group remains visibly pending rather than losing its annotation (real PostgreSQL
path: 8.87 s). Annotation references accumulate in place and sort once, removing
the previous repeated-copy CPU growth. A synthetic 20,000-payment/one-candidate
probe retained every source reference in 0.1085 s on this machine. Reference
ordering is ignored in the comparison hash, so display sorting alone cannot
cause another identical import to queue publication.

Real publication exposed two missing terminals: a ledger import that changed
only comparisons queued no project publication, and PostgreSQL Decimal amounts
inside comparison annotations could not be serialized into the stored view.
Annotations now carry exact currency text across that boundary. Accounting
records a comparison-input hash (including source row references); a changed
comparison without cost changes queues only the existing project publication
job. An identical comparison still queues no calculation, and never rebuilds
Flow or creates duplicate costs.

A focused real PostgreSQL path now runs the production job claimant/handler/
completion code, then reads subject, fee, supplier and payment using independent
connections and only persisted-page queries. Reimporting a ledger amount from
50 to 45 and source row 3 to 40 publishes the mismatch/reference at one shared
revision. A failure after view construction rolls back all heads, the original
Flow generation/amounts and unrelated manual cost remain unchanged, and exact
reimport queues nothing (7.61 s). The retained recipient/inclusion/partial-import
and refund/manual-deletion PostgreSQL checks passed; the subject off-process
source-deletion/runtime test also passed. Background source-generation freshness
is covered above; the complete manual-edit-to-worker-to-client path remains an
integration boundary.

Checkpoint review reproduced the recovery boundary after a publication becomes
dead/cancelled. The shared view manifest now binds its actual comparison hash;
an identical accounting result skips publication only when that hash is already
published or a scoped/global project job can still finish. Exhausted jobs,
expired leases and terminal dependencies do not suppress a replacement job.
Three real PostgreSQL cases passed (15.08 s): an actual worker failure exhausting
its one attempt, a cancelled publication, and retained identical-import/refund/
manual-deletion behavior. Each replacement converges through the production
worker and shared view readers. Flow/recipient comparison loading was extracted
without changing matching rules and now enforces the retained 100,000-row input
bound before constructing groups, for reuse by background freshness checks.

The pending-job check also excludes a requested cancellation and a running job
on its last attempt: the current import can invalidate that worker's captured
input generation. A real cancellation request while the job still reports
running passed (7.69 s); a barrier-controlled reimport after the last-attempt
worker captured its generation passed (8.11 s). The old worker reaches dead,
and the replacement publishes successfully. Both use independent database
connections and retain the unchanged-import suppression after publication.

### Project profile and custom-cell personal history

Existing project profile fields, project-information/cost-summary custom cells,
and metrics benchmarks now join the same authenticated ten-step edit history.
Descriptions use the project, visible column label and actual value change.
Profile numeric nulls remain unset; equal numeric saves such as `100`/`100.00`
advance the physical revision without adding a step or clearing redo. Undoing a
first input retains a tombstone; repeated redo restores the same identity.

Profile history guards all inputs before removing the shared profile row, so
another user's later field cannot be removed by undoing its creation. Custom
cells guard the column revision/type/deletion identity, including delete/restore
ABA. Project scope comes from the canonical cell row even when the optional
project claim is omitted; contradictory claims are rejected. Project and custom
cell batch locks use that same scope before acquiring input rows, and history
movement rechecks current permissions.

Eight new real PostgreSQL cases passed across focused runs, covering repeated
null/create/undo/redo cycles, another user's edits, shared views and the actual
12-to-10 retained boundary, equal numeric saves, column/cell ABA, atomic mixed
profile/cell saves, permission loss and contradictory project claims. Retained
project-profile roundtrip/cross-project checks and 17 typed schema compatibility
checks passed. Structural split, budget and custom-column history, native UI and
published cross-client convergence remain separate open work.

Checkpoint review found that the first empty save could create a false edit and
clear redo. Empty writes to absent/undone profile and custom-cell inputs now
retain an OCC tombstone without adding history. Starting a new profile edit after
undo clears the inactive retained inputs before setting the new field, so an old
undone area cannot reappear when entering a cost owner. Three real PostgreSQL
checks passed (14.63 s), covering the reproduced empty-write/new-edit path and
retained repeated profile/custom-cell cycles; 17 schema checks passed again.

### Personal history for created costs and payment children

Full manual off-process cost creation/update and payment creation/update/delete/
restore now have explicit domain inverses. Creation is undone by a retained
tombstone; redo restores the same cost UUID, payment UUID and idempotency identity.
The legacy payment `new` input uses that canonical identity for its OCC token.
History descriptions show the actual changed recipient/date/amount fields and
derive the owning project from the authoritative parent even for a delete command.

Cost history guards the exact child payment set. Payment history guards its
parent's identity, project, deletion state and revision. Own cumulative moves
bridge only the original revision boundary, including the retained tombstone on
later cycles; they do not accept another writer's equal-value changes. Related
guards remain independent of the row's own revision guard. Seven real PostgreSQL
checks passed, covering two full create/edit/delete undo-redo cycles, partial
restore, canonical alias identity, independent users, related new payments,
parent/payment ABA conflicts and rollback without cursor movement. Five retained
personal-history/batch PostgreSQL checks also passed. Existing-row fixtures now
create rows under a distinct fixture user so they do not erase the new creation
history behavior from the assertions.

Checkpoint review found two additional boundaries: multiple own payment creations
must each bridge their own child guard, and an equal-value save must carry its
physical revision through both parent and child guards without adding history.
Both are repaired. Eight real PostgreSQL cases passed (32.85 s), including two
payments through two complete undo/redo cycles, parent/payment equal-value saves,
and retained other-user/new-child/ABA conflicts. No unrelated child's guard is
rebased and failed cumulative moves still roll back without moving the cursor.

Desktop payment details now use the existing background mutation queue. One Save
sends all changed/new rows atomically, using each published child revision and
canonical payment identity; it closes only after acknowledgement. Delete removes
the displayed row only after confirmation. A rejected request retains input and
shows a sanitized failure. In-flight edits disable duplicate submission, keep the
verified grid visible, and share the existing encrypted own-user recovery slot.
Closing does not cancel a submitted edit; retry uses the same request and updates
an open dialog. A result resolved by another window requests fresh data without
claiming whether the unknown edit succeeded. The obsolete synchronous payment
adapter and its full-cache invalidation are deleted.

Thirty-two focused Qt/worker/history checks passed (8.86 s), including actual
MainWindow entry, event-loop responsiveness, success/failure surface retention,
lost replies, closed dialogs, independent windows and account-change rejection.
A real PostgreSQL payment batch additionally verifies one two-edit history step,
two undo/redo cycles with identical UUIDs, exact replay, and complete rollback
when a later payment has an invalid date. Published cross-client content
convergence and the other structural split/budget input operations remain open.

Checkpoint review identified a payment-batch revision conflict entering the
single-field override prompt even though no batch override exists. That entry
now reports the conflict directly, retains the entered values, and disables
stale resubmission until the user reopens current details; it never offers an
ineffective override or silently rebases the batch. Seven focused MainWindow
success/rejection/conflict and unknown-response recovery checks passed (7.62 s).

A separately reproduced no-net-change boundary is also repaired: changing a
parent amount and changing it back within one atomic batch must carry the exact
initial/final revision through its children's guards. The batch adds no history
step and does not clear redo. Three real PostgreSQL cases passed (14.39 s),
covering parent/payment no-net-change batches followed by repeated complete
undo/redo, plus retained mixed-field atomic batch behavior.

### Shared business snapshots with personal display preferences

Column widths and other user display preferences no longer form part of the
large runtime cache key. Requests share one immutable business payload and attach
only their own small, independently hashed preference envelope. Manifest reads
do not query personal preferences. Business hashes already exclude preferences;
permission-dependent views still partition their business data by user identity.

Focused cache and API checks passed: concurrent Alice/Bob reads build once,
preserve different column widths and preference revisions, and keep the same
business hash. A later width change does not rebuild or alter the other user's
settings. The HTTP manifest reads no preferences and matches both snapshots.

Exact ready/verified-empty manifests also have a separate 2 MiB / 128-entry
memory bound. Evicting a full table, or declining to cache an oversized table,
retains only its small manifest. A desktop with matching local data can check its
hash without rebuilding rows, widgets or dropdowns. Metadata retains neither
personal preferences nor a reference to the large payload. Missing keys join the
same bounded construction, actual data reads still return full rows, and failed
or incomplete manifests are not retained in this second cache. Fourteen focused
cache/API checks passed. Process-cold manifests still need the initial normalized
payload; durable normalized publication remains an open item.

### Unchanged Lark refresh and changed-record imports

Speed Lark and Payment Lark compare normalized source values in batches of 512
under the existing source collection revision lock. Only transport timestamps,
download paths and batch receipt identifiers are excluded from comparison; source
fields, unknown raw values, sheet/row provenance and source identities remain
significant. Unchanged rows retain their raw data, source revision, batch identity
and published leaves. Snapshots tombstone only absent identities; incremental
imports preserve identities absent from the incoming subset. Returning deleted
identities are reactivated and included in the normal computation scope.

A successful unchanged refresh keeps the business revision and shared manifest,
records its import/audit receipt, advances the server success timestamp, and emits
only source metadata. It queues no compute jobs. Retry returns the exact original
receipt/time; a stale source revision still fails. Desktop preview recovery and
confirmation clear the pending import identity without invalidating shared caches.
Manual and browser-collected unchanged imports accept the server timestamp and
retain the visible grid instead of restarting projection polling or a full reload.

Evidence: two real PostgreSQL source lifecycles passed through all five production
worker stages for initial, changed/deleted and restored inputs. They verify
metadata-only no-op/partial refresh, exact replay, OCC, and unchanged source/leaf
preservation. Additional authoritative readback proves complete source coverage
and dynamic cost 60, then 35 after change/deletion, then 65 after restoration for
each source. Test inputs use the actual allowed Speed Lark and hard-cost Payment
types; the generic Payment type correctly remains excluded. Four retained
PostgreSQL import/Ramp cases passed. Twenty-four
desktop adapter and Qt checks passed, including actual manual and collected-file
confirmation without a view reload. This remains a local development checkpoint;
real remote browser collection and final candidate validation remain open.

### Persisted project analysis and bounded pending builds

Review corrections after `6f267835`: user column preferences and other unrelated
metadata no longer invalidate a shared financial publication. Actual input
tables, including budgets and workers, still fence publication. A real concurrent
preference mutation now commits while publication succeeds; a payment change
still rolls publication back for retry. Off-process cost contributes supplier
amount without inventing a flow count. Supplier-master and dictionary changes
now enqueue project publication even when dictionary recognition changes no flow.
A dictionary scan does not append a duplicate project job when the operation
already has a covering job. Real PostgreSQL worker runs verified vendor changes,
dictionary changes with zero and two changed records, one final project job, and
readback of the changed descriptions/supplier scope. The vendor coverage query
checks the same configured schema as its business reads instead of hard-coding
`public`; its exact primary-key and coverage assertions are retained.

Migration 048 adds shared project heads and immutable paged rows, retaining the
current and previous generation. The existing project-rollup worker now publishes
subject, fee-category, supplier and all four payment periods in the same business
transaction as its financial summary. Supplier totals use the subject detail set,
including manual and ledger off-process costs; payment chronology uses payment
children rather than counting their parent cost again. Contract links and payment
widgets are published with the same generation. Startup queues a project rebuild
for a missing/schema-stale head or missing stored rows.

Single-project reads now use the stored head plus an indexed page (and stored
contract/widget supplement where needed). They do not call the subject builder.
The same project revision binds all sibling views; old cursors, missing ordinals,
changed row hashes and malformed manifest hashes fail visibly. A committed input
revision change during a job aborts the whole publication for retry. This uses
monotonic retained input/OCC revisions and output generations, excluding progress
and heartbeat writes, so cancellation remains available. Threaded builders drain
before transaction release, including repeated cancellation.

Both snapshot and derived-row caches now bound distinct pending keys to 16,
in addition to their existing build concurrency and byte limits; duplicate keys
still join the same build. Generation clears cannot bypass the pending bound.

Focused evidence: the PostgreSQL publication/API path checks split deduplication,
supplier totals including off-process costs, refunds, common revisions, HTTP
authentication and ETag, atomic rollback, stale cursors and concurrent payment
changes. The latter keeps the previous published total 85 when an input changes
mid-build, then publishes 90 on retry. Ten focused cancellation/cache/formula
checks passed. Retained scope/record-filter builders remain exercised separately;
the zero-budget test now checks each L1/L2/L3 net overrun and only L1's footer
contribution, matching the approved subject semantics.

This is an implementation checkpoint, not a resource or release terminal. The
runtime manifest still assembles the normalized desktop payload, and multi-project
or payment-record-filter reads retain their scope builders. Lightweight desktop
manifests, measured worker memory limits, real client convergence and the final
product gate remain open. Migration 048 has only run in the isolated local test
database; no production migration or deployment has occurred.

### Identity and queue review after 26236e90

Queued single/batch edits and history moves now pass their original account to
the runtime. A switch during the encrypted-slot claim is rejected before HTTP;
the adapter pins that account in a request header through credential refresh
and session retry. The server compares it with the authenticated bearer user
before any business transaction. Account-change exceptions retain their proper
authentication error type. Personal-history reads use the same account binding.
Unknown responses retain the original account's encrypted request and retry key.

An edit that loses the shared-slot claim remains queued even if the other window
has already cleared that slot before the error callback arrives. A later normal
history refresh resumes its original OCC-protected command; it cannot silently
borrow the other window's updated revision. Contract assignment history now reads
effective split inputs when a prior project edit is restored while its published
leaf is still at the later project. New forward assignments refresh dormant
automatic materializations through the same preparation used by split editing.

Focused evidence: 27 Qt/worker/HTTP checks passed, including eight single/batch
account-switch timings. Six retained runtime mutation/session checks passed.
Two real PostgreSQL checks passed for the authenticated batch rejection before
write and repeated mixed project/assignment undo-redo after a projection update.
These checks close the concrete review findings; the larger implementation and
final candidate gate remain open.

### Single-edit response recovery

The subsequent contract checkpoint closes the two review findings at
`02dfc70f`: cumulative assignment/amount history bridges only the exact prior
own split revision, and full contract inverses preserve explicit empty links
and null inputs while advancing retained OCC versions. Project name resolution
uses the same case/whitespace normalization before locks and during validation.
Contract file import takes the shared sorted project/parent locks before its
first row write and advances canonical edit revisions. A stale editor can no
longer overwrite an import using its pre-import token. Nine real PostgreSQL
contract checks passed in 33.80 seconds, including deterministic import versus
opposite project moves, repeated undo/redo, another user's conflicting edit,
and actual read-model tokens used for subsequent editing.

Single-cell edits now reserve the same encrypted pending slot as batches and
history moves. A retry preserves both the original API route and idempotency
key; it does not convert a single request into a batch. Local input validation
and unavailable-method checks happen before claiming the slot. The HTTP runtime
also rejects an acknowledgment if its authenticated account changed in flight.

This window may continue queuing behind its own active request. Other windows
must resolve that shared request first. If two windows race before either worker
claims the slot, the losing window retains its never-sent edit in its queue.
Successful recovery advances applicable queued revisions and refreshes the
original scoped dialog when it is still open. Twenty-three focused Qt/worker/
HTTP checks passed, including single/batch lost replies, restart retry, account
boundaries, own-window queuing, claim collision and preflight no-write behavior.

### Contract history and review corrections after 8d19f409

Contract headers, split lines and per-flow-split contract assignments now use
the same personal history transaction. Parent deletion records the complete
retained child set; undo preserves lines deleted before the parent action.
Contract inverses use the existing OCC-aware typed handlers, including current
project/contract validation, rather than writing an old database row back.
Creating a header and its lines can be one atomic edit with repeated undo/redo.
Assigning different contracts to siblings remains independent; an unavailable
contract during cumulative redo rolls back every earlier child in that move.
Assignment also checks the live leaf's project and protects source/split identity.

Parent cascades advance child edit revisions so stale child editors conflict.
The read model supplies the canonical business revision for continued editing.
Contract project changes compute and notify the before/after project union;
scoped notifications carry only identity, revision and deletion state.
Idempotent readback uses the last event emitted for that mutation.

**Standards review:** full worker upsert now merges only its allowed recognized
name into retained raw JSON, preserving imported fields during undo. Full worker
and dictionary recreation no longer performs an unnecessary prior restore that
advanced the physical version twice. A worker can be edited again after redo.

**Spec review:** queued paste commands inherit only a confirmed preceding own
edit's version; unrelated version boundaries remain unchanged. Recovering a
confirmed batch also rebases and resumes its queue when the separate history
menu read fails. Existing scoped-dialog refresh context is retained in-process.

Focused evidence: 5 real PostgreSQL contract paths passed, including the real
contract read model followed by an edit, unavailable-contract atomic rollback,
and two-project notification/job scope. Four master history paths passed,
including source JSON preservation and editing after redo. Fourteen Qt/worker
checks passed. The retained mutation boundary file passed 73 checks; its first
run exposed preflight revision validation moving behind connection acquisition,
which was restored and its specific check rerun before the file passed.
These checks do not complete structural split/other-domain history, single-edit
unknown-response recovery, persisted read outputs, independent desktop/client
terminals, final documentation generation or the retained final candidate gate.

### Review corrections after 28c32835

**Standards:** a definitive missing-record/project rejection (404/410), like
other explicit business rejections, now releases the pending history request.
Network uncertainty retains the original idempotency identity for retry.

**Spec:** the encrypted local pending store now reserves one shared request
transactionally across same-account windows. A second request cannot overwrite
it, and completion can clear only its exact request. Ordinary edit dispatch
checks that shared store synchronously, including before startup history has
loaded. A storage read failure blocks dispatch with a visible retry message.

Project-filtered SSE uses global event numbers. Previously an excluded-project
event made the next visible event look like lost data and triggered a full
snapshot read. The server can now certify a gap of at most 1,000 retained events
only when every number is present and none belongs to the subscribed scopes.
The client accepts that proof only against its exact last visible event. Missing
retention, uncommitted sequence allocations or a dropped visible frame still
require reconciliation; no other project's content is transmitted.

Focused evidence: 39 Qt/history/runtime/SSE checks passed, including two-window
unknown-result recovery, startup dispatch, definitive rejection and dropped
visible frames. One real PostgreSQL check passed for excluded scope, visible
scope and missing sequence allocation. These are focused checkpoints; full
multi-client publication convergence, the final retained gate and deployment
remain open. The event-allocation/transaction-commit race was subsequently
reproduced and repaired in the commit-ordered delivery checkpoint above.

### Atomic forward edit checkpoint (partial item 13)

Migration 047 stores a scoped batch receipt. `/mutations/batch` now validates
the active session, actual before/after project permissions and every supported
child, locks the personal history head, then commits all writes and one history
action together. Repeated fields from the same original row version are rebased
only through earlier successful children in that transaction. Failed children
roll back rows, revisions, audits, queued jobs and the redo branch. A retry in
a new active session reads the original receipt; changed retry payloads fail.

The shared lock helper acquires all project scopes, source guards and split
record locks in stable order before child edits. Compatible jobs are coalesced;
responses omit cancelled duplicate jobs. The new failure test also exposed
off-process amount edits accepting arbitrary text; they now use the retained
finite decimal validator.

The desktop worker sends one batch HTTP request and never falls back to a
partially committed loop. This checkpoint supports the existing personal
field/delete adapters. Other master-data and structural adapters remain open;
the batch endpoint visibly refuses unsupported children before any write.
Completing those adapters is required before this candidate can replace the
current product's full set of batch actions.

Focused evidence: three real PostgreSQL/API batch paths passed for mixed-field
undo/redo, no-op branch retention, second-child rollback, permissions, active
session binding and exact retries. Both retained Ramp/edit lock interleavings
passed after the lock refactor. Fifty-two worker/HTTP/migration-catalog checks
and ten actual MainWindow/personal-menu Qt checks passed. No final gate or
production migration/deployment has run.

### Review corrections after 3b3806db and master input history

**Standards:** history movement now acquires the complete selected scope through
the same plural lock helper as forward batches, including stored before/after
project scope. A real PostgreSQL interleaving with two unassigned flows observes
the second user's batch waiting for the undo transaction, then getting an
ordinary stale-revision rejection after undo commits; both rows remain restored.
The first test probe missed the imported forward helper alias and timed out;
the corrected probe observes the actual database blocker and passes.

**Spec:** actual clipboard paste and batch replace now collect all cells before
dispatch and do not announce success or repaint edited values before cloud
confirmation. Main, secondary, scoped workbench and parent-detail grids use the
batch entry. Unknown batch responses retain the complete encrypted request in
the same account slot as history moves, stop later queued edits and expose an
exact retry in the Undo menu, including after restart. Definite rejections clear
only their own request. A net-zero batch (100 → 150 → 100) rebases physical
guards but neither adds a history step nor clears redo.

Worker, supplier, project-name/number and cost-code dictionary inputs now have
allowlisted master inverses; raw imported JSON is not replayed. Worker recognized
recipient restores only that JSON key. New master records undo to tombstones.
Restoring projects/suppliers rejects reused names/numbers. Deleted projects can
be restored only through currently authorized master actions. Dictionary locks
precede child revision/row locks; worker/vendor writes serialize by master kind.
Contract cascades, split structure and other editable-domain adapters remain open.

Focused evidence: six real PostgreSQL master/batch paths passed (including
worker create/delete/restore, project/supplier reused-name conflicts and net-zero
redo preservation), followed by the unassigned-flow concurrency path above.
Fourteen Qt checks passed for real MainWindow clipboard/batch entry, encrypted
unknown-response recovery from the menu and existing personal-history behavior;
twelve changed worker/history cases passed again after the recovery-state fix.
Final product gate, full publication convergence and production remain open.

2026-09-05: fetched and verified origin/main, created one isolated task worktree
(four active task worktrees total), copied the approved design. No product or
production mutation at that point. Initial implementation targets duplicate
loaders and the focused scripts accepting a failed native pytest exit.

First regression: three failures proved four concurrent duplicate loads,
missing byte budgets and cache repopulation after clear. After repair, focused
analysis/cache/runtime API checks: 51 passed, one existing Starlette warning,
9.31 seconds. Thread and async caches share revision construction, bound retained
bytes and distinct constructions, isolate role/project scope and survive one
reader cancellation. Full persistent-output work and real PostgreSQL/multi-client
terminals are still pending; these tests do not mark A or the full plan complete.

Production CPU: with explicit additional user authorization, cancelled only
the four verified stuck `docker logs` CLI requests using pidfds. Daemon CPU
3.263→0.007 cores, host 92.97→24.12%; scanner stacks four→zero; all container
start/restart/health identities unchanged. See cpu-log-reader-recovery.md.

## Implementation checkpoint (not a release or completed plan)

Subject facts now retain this level's net overrun/surplus at levels 1–3, and
pending/overrun/surplus use the same subject cell-sharing contract as dynamic
and incurred cost. The financial fact schema advances to v10 so existing stale
rollups must be regenerated. Screenshot example 24,760 minus 24,360 yields
400; child +400/-300 gives parent +100. Focused financial/projection checks:
99 passed. Real PostgreSQL regeneration and final merged-grid/export terminals
remain pending. Non-flow presentation aliases no longer borrow the scope code.

Frozen columns now scroll by pixels. Span lookup during frozen painting uses
binary search and per-frame geometry reuse. A 1,300-row synthetic grid with a
1,000-row merge at row 800 rendered in a median 22.683 ms (58 visualRect calls),
compared with the diagnostic probe's 155.662 ms/16,230 calls. These are local
synthetic observations, not a production or full-DPI guarantee. All 23 frozen
column tests passed. Four scrollbar arrows were rendered and inspected, and
real Qt clicks moved both scrollbar values in both directions. Cloud summary
labels now format cached authoritative totals in the selected UI language;
16 focused summary checks passed without new data requests.

The reused metrics table still had a separate whole-column snapping path; that
path is now removed too. Both table types share the exact pixel range so the
last edge is reachable without a rounded trailing blank strip. Frozen-cell
hit testing and editor placement now use the same merged-cell origin as paint;
clicking a visible portion of a 1,300-row subject merge selects its subject,
not the covered flow row. Editors remain inside the visible frozen portion.

Thirty-nine retained/focused freeze, span, zoom and retired-overlay checks passed
(5.43 s). Added Qt mouse entry verifies the edit signal names only the subject
origin, and real arrow clicks step both axes. Four selected checks also passed
with actual offscreen device pixel ratios 1.5 and 2.0 (1.55 / 1.53 s), each with
three application zoom subtests. A 150% synthetic render was inspected using
explicitly loaded installed Windows fonts; the offscreen plugin otherwise has
no usable font discovery on this machine. This is Qt geometry/render evidence;
native installed-client and remote publication acceptance remain open.

Content translation workers, services, glossary, local model/runtime installers,
startup/exit wiring, action handlers and static feature messages are removed.
The gateway no longer advertises translation configuration. Both Inno entry
points and Full Setup/release scripts no longer bundle, copy or unpack models.
Static bilingual UI and AI cost analysis remain. A versioned, transactional
SQLite retirement removes only translation cache/settings, including the
device-settings startup path; unrelated-data preservation and reopen are tested.
Actual old installed model directory retirement, installer rehearsal and size
measurements remain pending.

The Save/Backup menu and four handlers, local workbook writeback and automatic
zip/exit/recovery backup service are removed. Lightweight device preferences
retain their existing path and behavior; historical user backups are untouched.
Long source preview/blocked notices now scroll inside a bounded dialog with a
fixed decision row and cancel as the default. Real Qt tests exercised 10,000
lines and the visible cancel button. Source lifecycle tests retain confirm,
cancel and no-drift behavior at the new dialog entry.

Focused scripts now fail on a native pytest failure even when JUnit is green;
missing retained targets fail explicitly. Fast/A-lane worker counts are
configurable (2/4/8); duration reports expose setup/call/teardown and B-lane
module wall time while preserving Qt/TLS and PostgreSQL isolation.

Verification notes: the broad historical release-contract module was invoked
once in error and produced 14 failures against its old 2.2.2 expectations and
the current 2.2.8 release code. It was already excluded by the baseline retained
gate; exclusions were not changed. Subsequent runner checks use exact relevant
tests. Dialog test mocks were updated to target the new entry and preserve
later cancellation responses. The final product gate and docs regeneration
have not run; they are reserved for the stable final candidate.

Checkpoint terminal: 42 focused retirement, source-preview/lifecycle, gateway UI
and child-PowerShell exit-contract checks passed in 16.68 s. compileall over
product/API/scripts/tests and retained tests Ruff passed. No full gate, installer
execution, docs regeneration, production code deploy or migration was performed.

Commit-hook repair: the previous whole-file hook blocked on unchanged legacy
source lint. It now reuses the retained delta checker against exact staged
bytes, with strict full diagnostics for staged tests. Two isolated Git-index
regressions passed (new errors and unstaged fixes cannot hide staged failures;
tests never inherit source debt). The first staged check passed across 58 Python
files with zero introduced diagnostics. No hook or final-gate bypass was used.

## Links, checked downloads and contract presentation checkpoint

Flow Link is a formal read-only FLOW/Cost Code column and export choice, with
the persisted URL retained after presenter formatting. The former extra export
link column is removed; Excel emits a real hyperlink. Main, detached and split
windows dispatch from the grid that raised the event. Presentation v3 declares
the column; v1/v2 contract payloads were compared against the baseline in every
view and are unchanged. Field registry uniqueness passed after removing an
accidentally duplicated existing URL definition.

The top Download menu follows AI and enters a temporary rightmost checkbox
column. Check/uncheck/all/clear/invert operate on visible actual details,
including rows below the viewport, excluding parents, groups and collapsed
rows. Sorting preserves IDs; filtering reselects the new scope. New authority
versions/pages clear selection and require an explicit reselect. Incomplete
cloud results cannot start a batch. The options dialog sets a local folder,
layout and browser visibility. Checkbox state never emits a business edit or
appears in exports.

Tasks collect all selected supplier destinations before URL deduplication.
One source download is copied locally to the selected directories; conflicting
existing files are preserved, copy retry never starts a browser, and source /
copy hashes are checked. Distinct Ramp receipts on one supplier/day now have
separate directories so file counts cannot falsely skip another expense.
Native worker completion retains the running object through cancellation.

Contract scopes now show names/vendor/method/amount at every subject level.
The FLOW SQL carries contract entries selected by each leaf's actual contract
IDs; Cost Code propagates those same entries. Client labels are separate from
semantic edit IDs and canonical hashes. Unknown and multiple historical links
remain intact with readable warnings. Real PostgreSQL execution of the new
query and cross-client mutation terminals remain pending.

Focused evidence: 31 link/export/field checks, 63 download/contract/projection
checks and 43 download/path/index checks passed. The real Qt 320-detail fixture
created 200 unique URL tasks and exercised Space toggling, sort/filter/hidden
rows, version reselection and export exclusion. A wider cloud/Qt run took
518.07 s: 263 passed and one stale test attempted to patch deleted snapshot
code. It now asserts the retired method is absent; four exact follow-up tests
passed. This wide module should not be repeated for routine download edits.
Compileall and tests Ruff passed. Browser/source-site terminal, SQL integration,
full gate and generated docs remain pending.


## Shared source success times checkpoint

Server imports now record successful completion with the PostgreSQL clock,
including an unchanged Ramp import. An idempotent retry returns its original
receipt and time. Metadata-only SSE events bypass FLOW enrichment and client
business-cache invalidation; gaps still reconcile the verified snapshot and
refresh the small source metadata view. Initial login loads the same authorized
metadata off the UI thread. Account/transport generations reject stale results.
Failure/cancellation retain successful times; permanent labels are exactly
Speed Lark, Payment Lark and Ramp with compact times and full timestamps in
tooltips. Generic Lark, idle and combined last-update labels/code are removed.

Focused runtime/UI checks passed (5 SSE/status, 9 real Qt/status/refresh).
A task-owned local Docker PostgreSQL 16 instance uses loopback only, an exact
cached image and distinct admin/runtime roles. Initial setup lacked Supabase
base roles; these were added to the disposable test database. Real imports then
found a missing metadata-event client mutation ID; fixed before the exact
failing test passed. Three real PostgreSQL paths passed across the focused
runs: unchanged Ramp time/event/no-jobs, idempotent receipt, ordinary source
import jobs. No production migration or product deployment occurred. The local
fixture is not the final production-equivalent PostgreSQL gate. Speed/Payment
unchanged-import optimization and persisted lightweight business reads remain
part of A; these results do not imply all resource work is complete.

## Financial ledger implementation checkpoint

The project Cost Code toolbar now opens a local Excel mapping/analysis flow.
Mappings include ten ledger fields plus an optional source cost code, explicit
worksheet and inclusive detail ranges. The supplied workbook was read without
modification: 616 payment rows, 23 blank rows, 589 payments, 27 refunds and
137 Ramp rows. Its serialized payment data is about 454 KB, below the existing
API request limit. No sample data was uploaded to production.

Local drafts use Windows DPAPI and an account/organization/project key.
Comparison groups use flow number plus recipient; Ramp uses unique
amount/recipient candidates with explicit confirmation for ambiguity. Complete
and partial imports retain distinct payment identities and require explicit
old-row associations. Negative source amounts become payment costs and positive
amounts become refunds. Browser/download credentials are unrelated to this path.

Only Next: Cost accounting contacts the API. A preview binds persisted source
and recipient/code authority, prior ledger revision and selected associations.
One typed project transaction writes the ledger, row references, comparison
annotations and owned off-process cost/payment pairs or inclusion changes.
Source amounts are not overwritten. Manual edits/deletions are preserved with
row-level warnings; unchanged automatic costs are not rewritten. Exact request
receipts survive an uncertain response and are retried with the same operation
identity. Definitive stale-preview rejection permits a fresh review.

Migration 045 adds the project ledger tables and business-role RLS. The local
shadow migration catalog now includes existing 044 and new 045. Production
migration/deployment has not occurred. General mutation replay now restores job
order from its saved impact rule instead of random same-timestamp UUID order.

Cost Code receives a read-only Flow / Ledger Comparison column after the flow
number, localized text, worksheet/row/amount/difference hover information and a
colored row marker. Off-process details enter the same subject presentation
through the existing synthetic-record seam and retain off-process mutation
identities; deletion removes the detail. They are not counted as real flows.
Ledger and off-process revisions participate in the subject cache key.

Focused checks: 21 local-domain/dialog checks, 57 retained analysis projection
checks, plus the new off-process presentation/deletion check passed. A real Qt
Next/retry path exposed QProgressDialog closing as cancellation; normal close
now disconnects that user action before delivering the finished worker result.
That path passes and verifies one preview, an uncertain commit, an identical
retry, the saved receipt and subsequent authoritative refresh.

Two real PostgreSQL paths pass: payment/refund totals and idempotency/manual
deletion protection; recipient matching, mismatch without amount mutation,
excluded-flow inclusion, partial import preservation and stale-preview atomic
rollback. The retained financial fact loader confirms incurred/paid/dynamic
all equal 80 for payment 100/refund 20, and all become -20 after deleting the
payment's parent cost. Its existing legacy budget table was added to the test
fixture from the production schema; no financial assertion was weakened.

Remaining for this feature/integration: full API/independent-client terminals,
final publication/read-model timing and comparison freshness after later source
edits, larger-input limits, complete/foreign/Ramp/manual-conflict integration,
shared supplier/fee/payment convergence, release migration readback wiring and
the final retained gate. User history, persisted lightweight read publication
and the other outstanding A–F items remain open; this checkpoint is not a
release or a claim that the approved plan is complete.

### Review corrections after 89dd4312

The fixed checkpoint was reviewed independently along the required Standards
and Spec axes. Withdrawn hypotheses are not findings.

**Spec:** three confirmed findings are corrected. A complete import missing a
previously enabled flow now keeps that inclusion and adds a review warning;
the automatic restoration branch is deleted. An additional active payment
created manually under an automatic cost now protects the parent and all its
payment contributions. A foreign-project flow number with a different or
ambiguous recipient now requires review instead of creating a cost.

**Standards:** accounting previously locked project → cost, while ordinary
editing locked revision → cost → project. The shared mutation entry now locks
the authoritative project scope before child revisions and rows for ledger,
off-process and flow-cell mutations, rechecking project identity after locking.
This preserves the existing row validation and optimistic revision checks.

Verification: 19 focused local ledger tests passed. The two existing real
PostgreSQL paths were extended and passed, including retention of a missing
payment's inclusion and an extra manual payment. A third deterministic,
two-request PostgreSQL test observes the actual blocking lock, releases the
ledger transaction, checks the manual edit receives a revision conflict, then
verifies its retry and ledger idempotent replay each apply once. Ruff passed.
These are focused checks, not the final product gate or deployment acceptance.

### Personal history server checkpoint (partial item 13)

Migration 046 adds a bounded organization/user history head and idempotent move
receipts. Existing typed mutation transactions now record supported input
differences with their automatic/manual mode; imports and ledger accounting
remain outside personal history. The existing transaction body is extracted
for reuse, retaining typed validation, revisions, audits, events and jobs.

At this checkpoint, supported inputs are off-process cost field edits and
delete/restore, flow dynamic inclusion and remarks, recognized supplier
overrides, subject pending values/notes and project pending notes. Split edits,
other editable entities, atomic forward paste/batch actions and desktop
history/menu wiring remain in progress. This is not completion of item 13.

GET /edit-history reads only the authenticated user's head. POST
/edit-history/move accepts an action identity and expected history revision,
checks current permissions, locks the user's head, restores a consecutive
range in one transaction and saves a receipt. Own restoration rebases only
the exact previous revision boundary; equal values cannot bypass another
writer's revision. A later conflict rolls back earlier restores and the cursor.
Compatible dependent jobs are coalesced before commit. Retry after a new active
session reads the original receipt rather than repeating the move.

The inverse adapters restore only their allowlisted editable fields and input
mode after the typed business validation. Pending-cost absence becomes a
tombstone, preserving automatic calculation rather than an active zero lock.
Supplier restoration protects source identity/revision and preserves raw
payees and other recipients. Its real PostgreSQL path exposed and corrected
an existing unterminated quoted column in supplier authoritative readback.

Focused verification includes four pure history contracts and the migration
catalog suite (54 passed together); retained ledger/pending PostgreSQL paths
also passed after the transaction extraction. New real PostgreSQL history
paths cover multi-step undo/redo, no-op branch retention, replay, other-user
conflicts, second-step atomic rollback, current permission rejection, pending
automatic-state recovery and independent recipients. The HTTP/ASGI path uses
the real repository with explicit test authentication/session boundaries to
verify unauthenticated rejection, own-history reads, foreign action rejection,
forged user-id rejection, active-session retry and revoked-session rejection.
Real desktop/auth/TLS/SSE acceptance and the final retained gate remain open.

### Review corrections after 8711db3b

**Standards:** the review found a mixed-field false conflict and a remaining
project/override lock-order inversion. Restoration now bridges the same
physical row only after checking each candidate field state, exact revision
boundary and related-record guards; full row values are temporary reads, not
stored history snapshots. Ordinary subject/project pending overrides now join
the shared project-first lock order.

**Spec:** the same mixed-field issue and a supplier summary that reused its
project-name variable were confirmed. The summary now retains the project name
and separately displays the recognized automatic supplier.

Focused real PostgreSQL evidence: amount → recipient → amount can be undone
and redone across all three steps; another user's amount → different amount →
original amount still conflicts. Both pending value and project pending-note
paths were interleaved with another user's ordinary edit: the edit waits, then
gets a stale-revision rejection and succeeds once on an explicit fresh retry.
The supplier path checks the project/flow prefix and automatic old supplier.
The original five history PostgreSQL paths passed before these review fixes;
new or changed paths were checked separately. No full gate/deployment occurred.

### Split field history and automatic mode

Recognized project/code and split amount edits now use the same personal
history transaction. History stores the allowlisted recognized inputs and their
manual mode, never raw project/code fields. A first automatic edit records its
published input values; undo returns the input to automatic mode while retaining
its physical revision. Dormant projection materializations no longer freeze
automatic sibling amounts. A later forward edit refreshes dormant inputs from
the current published automatic leaf, and visibly rejects a still-pending leaf.

Project locks precede per-record split serialization and row locks, including
history restoration. Source revisions still reject replay after an import.
Focused PostgreSQL coverage performs amount → code → amount, cumulative undo/
redo, checks raw fields and automatic mode, then changes the source and verifies
old redo conflicts while a new edit keeps the newly published amount.
The initial test exposed NUMERIC versus legacy DOUBLE/TEXT representation in
history; split amounts now use one decimal representation for guard comparison.
Eleven retained manual/automatic projection tests also passed. Structural split
creation/deletion, atomic forward batches and the desktop menu remain open.

### Review corrections after cefef34a

**Standards:** returning to an automatic/unknown recognized value no longer
passes that old text through today's master dropdown validation. The guarded
row is validated through its typed amount input before restoring the allowed
recognized inputs. Source locks now precede split/cell input locks, matching
the existing Ramp import order.

**Spec:** automatic/unknown restoration is corrected as above. Split history
also protects its record topology and latest structural audit identity; adding
a child prevents old parent-field history from replaying. Restoration checks
edit permission against the action's stored before/after project union, rather
than only the original command payload.

New PostgreSQL paths cover blank/unmatched cost codes, unknown project
restoration, revoked destination-project edit permission and child insertion.
A deterministic interleaving pauses the real Ramp import loader after its
source lock, observes the ordinary edit or undo waiting, then releases the
import and verifies both terminate. Initial test-only failures used an
incorrect permission fixture column and a cached pg_stat_activity snapshot;
these were corrected without changing the business assertions.

### Personal history desktop checkpoint (still partial item 13)

The existing buttons, cumulative dropdown and shortcuts now use the personal
cloud history controller. Project/view navigation shares the same history;
uncommitted text editing remains local. HTTP and encrypted retry IO run in a
Qt worker retained through native completion and included in window shutdown.
The cursor changes after acknowledgment. An uncertain move is stored with its
original idempotency key under the org/user identity; other business edits wait
until that result is resolved. Switching accounts rejects old worker results.

History revision notifications use the org SSE scope so the owner's other
project windows can refresh their own history. Notifications contain only the
revision, skip FLOW enrichment and preserve business caches; other users do not
load the owner's history. Opening the menu also refreshes its bounded metadata.
The HTTP path retains actor-session and client-version headers.

Focused Qt checks cover cumulative menu selection, no optimistic cursor change,
acknowledged repaint request, encrypted exact retry after reopening, account
switching and local text undo. Two retained real MainWindow menu/limit paths
passed. Metadata event and gap checks cover both source timestamps and edit
history. Atomic forward paste/batch history, structural/master edit coverage,
full independent-client convergence, final gate and release remain open.

Checkpoint validation: 14 history PostgreSQL paths passed (one first, then
the remaining 13 in 48 seconds). Adding the metadata notification initially
failed its typed envelope's required client_mutation_id; the notification now
has its own stable in-transaction identity. Nine focused Qt/HTTP/metadata-cache
checks passed together. Ruff and whitespace checks passed. These results do
not replace the final product gate or production-equivalent acceptance.

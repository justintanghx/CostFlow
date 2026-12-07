# CostFlow — Development Document
> The single source of truth for how CostFlow is built. Any AI or developer that
> changes the code MUST keep this document in sync (see
> [Maintenance contract](#11-maintenance-contract-read-this-first) and
> [`AGENTS.md`](../AGENTS.md)).

### 2.4.38 candidate for smaller offline business views

The desktop reads every packaged view locally. Views with repeated content can
share authenticated compression dictionaries. The release preserves each view's
content hash and the edition's logical identity so existing verified snapshots,
search and filter data, and locally synchronized changes can still be used.

### 2.4.37 candidate for daily refresh and native approvals

On reopening FLOW, the desktop checks its latest verified local snapshot against the
cloud manifest. For a changed head within 200 deliveries it requests the missed
events through that head and verifies the reconstructed content before publication.
A missing or incompatible series uses the existing authenticated snapshot transport.
The server and desktop can negotiate larger, row-aligned blocks. Clients without
this capability continue to use the previous protocol.

Build a refreshed desktop baseline from a restored database with the production
PostgreSQL collation and locale library. The order of project IDs on a multi-project
FLOW row contributes to its content hash. Compare the exported organization FLOW
root with the registered cloud head for the same scope, revision and event cursor.

Payment and Speed native approval imports let the scheduler renew its lease while
the import is running. The transaction checks the active claim, administrator
identity and source grant again before committing rows and downstream work.

### 2.4.36 candidate for project recognition

When a payment description starts with an abbreviated street address followed by
a repair instruction, the shared project matcher keeps the address as the project
name. The source description and the amount remain available on the payment.

### 2.4.35 candidate for project recognition

Payment detail fields supply project evidence for both historical and incremental
recognition. Flow leaves and contract lines share the project directory. Unregistered
sites use the same grouping across batches. An expense without a project remains
in FLOW with its original amount.
The legacy VBA address column is a search hint derived from descriptions. A
receipt reference or a number isolated by that calculation cannot establish a
site. A unique door number in a declared project field or a site-specific phrase
can establish one. The recognized name in FLOW uses the individual payment
leaf's site, while the source project column keeps the incoming text.

### 2.4.34 candidate for native approvals and contract allocation

Payment and Speed approval instances use the existing guarded source import. The
scheduler revisits creation windows for later changes. Project and supplier
recognition, protected split cells and contract balances are applied before
publishing financial results. See [source contracts](CONTRACT_SOURCE_REBUILD.md).

The separate source-contract candidate is described in
[`CONTRACT_SOURCE_REBUILD.md`](CONTRACT_SOURCE_REBUILD.md). Its ordinary import,
original-form evidence and protected recovery paths do not activate nightly
scheduling. [`CONTRACT_RELEASE_INTEGRATION.md`](CONTRACT_RELEASE_INTEGRATION.md)
records the still-unqualified release boundary; it does not change the b74
performance release's acceptance scope.

## 0. Document metadata
| Item | Value |
| --- | --- |
| **Audience** | Contributors, reviewers, AI agents and automated tools |
| **Language** | English primary; bilingual UI terms in [§10.5 Glossary](#105-glossary) |
| **Companion docs** | [`AGENTS.md`](../AGENTS.md), [`STORAGE_LIFECYCLE_RUNBOOK.md`](STORAGE_LIFECYCLE_RUNBOOK.md), [`docs/SYMBOLS.md`](SYMBOLS.md), [`docs/ui_redesign/README.md`](ui_redesign/README.md) |
| **Regeneration** | `python scripts/gen_docs.py` updates §8 and [`SYMBOLS.md`](SYMBOLS.md) |
| **Verification** | `python scripts/gen_docs.py --check` (also in `check.ps1`, pre-commit, CI) |
| **Verified against** | Device-private/migration SQLite `SCHEMA_VERSION=34`; 2.4.0 candidate PostgreSQL application migration catalogue through 086, upgrading a verified 060 baseline; production migration and deployment acceptance remain separate; module counts from §8 autogen block |
Table of contents
0. [Document metadata](#0-document-metadata)
0.5. [AI and contributor onboarding](#05-ai-and-contributor-onboarding)
1. [What CostFlow is](#1-what-costflow-is)
2. [Feature catalogue and feature logic](#2-feature-catalogue-and-feature-logic)
3. [High-level architecture](#3-high-level-architecture)
4. [Data analysis logic](#4-data-analysis-logic)
5. [User-interface display logic](#5-user-interface-display-logic)
6. [Folder & file layout](#6-folder--file-layout)
7. [Path resolution rules](#7-path-resolution-rules)
7.5. [Domain model reference](#75-domain-model-reference)
7.6. [Redesign phase map](#76-redesign-phase-map)
8. [Project structure (auto-generated)](#8-project-structure-auto-generated)
8.5. [Symbol index (auto-generated)](#85-symbol-index-auto-generated)
8.6. [Curated public entry points](#86-curated-public-entry-points)
9. [Testing logic](#9-testing-logic)
10. [Build, run & quality gate](#10-build-run--quality-gate)
10.5. [Glossary](#105-glossary)
11. [Maintenance contract (read this first)](#11-maintenance-contract-read-this-first)
---
## 0.5 AI and contributor onboarding

### Lark-first desktop login

The login form defaults to the existing Lark sign-in flow. Native account/password
controls remain available under About → Administrator password login for emergency
access, with the existing authentication and permissions unchanged. Lark sessions
hide the native CostFlow Change Password menu; native sessions retain it. This UI
change does not delete accounts, detach identities, or change server roles.


### Project-profile display-only preparation candidate

Individual `project_type` and `cost_owner` upserts reuse the existing sealed
financial values and refresh the summary presentation, rather than recalculating
cost facts. Other profile fields and imports keep full preparation. Existing
publication fences, revisions, history and readback remain mandatory. This local
candidate adds opt-in, exact-hash row deltas for published `project_info` and
`cost_summary` grids. The bounded existing server cache retains authenticated
baselines; missing/evicted bases or non-display changes use the complete response.
Clients retain the previous verified snapshot and merge only after validating
scope, identity, event ordering, complete target hash and unchanged financial
values. Older servers/clients retain the complete-response path. This reduces
repeat transfer, not initial loading or every Qt repaint; publication remains a
background task. The local synthetic PostgreSQL checks do not establish production
RLS/owner equivalence, installed-client acceptance or a released update.

### 2.4.32 candidate for incremental desktop updates

The standard updater keeps its HTTP timeout for network transfers. Local package reconstruction runs on the download worker until the native process exits. The updater verifies the result before applying it. Clients already running 2.4.30 or 2.4.31 still use their installed five-minute limit for the transition.

### 2.4.31 candidate for immediate local FLOW display

The business edition includes authenticated row pages, group membership, visible columns and a full-range search index for large organization FLOW views in their standard grouped layout. The release exporter validates the source publication and binds those records to its content hash and display settings. The client opens matching data locally once the organization login key is available. A background manifest request can complete while the table remains usable. Custom layouts retain their existing preparation path.

### Desktop login and local viewing in 2.4.32

Each process requires a successful sign-in before opening business data. The login
window can prefill a username. A protected reader identity left by an earlier
release grants no access. After login the active session can continue reading
the local business edition during a network outage. Existing online write
permissions still apply.

### 2.4.30 candidate for offline business data

The installer carries an organization-specific business database. A completed login binds its read key to the local Windows account. The desktop can then display saved business data through a disconnect and during updates. Business writes still use the existing authenticated mutation paths. When the local view differs, the desktop requests missing content directly through the authenticated business API at `/runtime/snapshots/parts`. The response binds the scope, revision and actual data. A failed transfer leaves the verified view available. The same API serves changed source records and saved reports at `/runtime/business-edition/records`. The desktop verifies their contents before applying them to its local database. Record updates also persist the affected display scopes locally. On reconnect or restart the client resumes outstanding view reads, including newly discovered projects and project picker groups. Native project facts and original-name groups use their respective cloud publications. The build inputs and operating commands are in [BUILD_EXE.md](BUILD_EXE.md).

### 2.4.29 candidate desktop and server integration

The normal client requests FLOW bundles with a bucket root and row checksums,
project facts v3 and compact receipts through the trusted business endpoint.
The login profile is independent of these protocols. Deploy a matching API
and projection worker first. Both services need the selected publication and
scalar edit modes and the source delta flag. Migrations 059, 084 and 086 cover
deferred project publication, source preparation and atomic edits respectively.
Retain the original receipt endpoint and its request checks for older clients.

### 2.4.28 candidate desktop integration

The production profile uses the existing 2.4.26 receipt lookup, FLOW bundle
and project facts v2 endpoints. The validation profile requests compact
receipts, bucket-bound FLOW snapshots and project facts v3. Both profiles
validate the original mutation identity and confirmations.
Prepared FLOW caches retain their account, scope, generation and integrity
checks on normal opens, local searches and grouped filters.

The ordinary SFH contract import binds administrator confirmation to the
source capture and ledger. Its first replacement requires the matching API,
projection worker and migrations 091 and 092. Scheduled processing also
requires migration 093 and the SFH identity reader. Installing the desktop
does not activate those jobs. The published release is tracked separately
in `docs/releases/published.json`.

### 2.4.26 candidate integration (historical source preparation)

The 2.4.26 candidate combines the Lark-first login interface with matched API
and client support for project-profile display-only preparation and verified
row deltas. Native administrator login remains available under Software Info.
The full retained Gate, signed assets, server deployment and installed-client
acceptance must bind the final committed candidate. Historical Gate exceptions
and earlier version evidence do not qualify this candidate. Publishing continues
to use the reviewed independent `scripts/release_226_tail.py` path with explicit
current/previous release identities; the 2.4.25 published assets remain immutable.

### Budget preview timeout recovery candidate

A lost budget upload or preview-lookup reply enters the existing bounded
60-second preview wait using only the original idempotency key and base revision.
The client does not resend the workbook, create a replacement import, confirm a
preview, or cancel the server operation while recovering its result. Transient
lookup network errors share that same deadline. Missing, denied, malformed or
original-file-required responses stop automatic recovery and retain the original
identity unless the server has proved a terminal failed/cancelled state. A ready
preview still requires an explicit user decision. Batch failures preserve the
failed group's diagnostics and display confirmed/total groups without claiming
the uncertain current group was rolled back. This source increment requires its
own final-candidate Gate and installed-client acceptance; the frozen 2.4.26 Gate
does not qualify it.

### 2.4.20 candidate integration

The 2.4.20 candidate is an integrated source candidate, not a published update.
Its complete final product Gate, signed assets and installed-client acceptance
must bind the final commit; focused checks or the 2.4.19 owner exception do not
establish those results. Existing imported contracts, budgets and uncertain
requests are retained.

The standalone reviewed publication operator uses 2.4.20/2.4.19 and the
low-transfer COS verification path. The application checkout's shared
`scripts/release_226_tail.py` and related modules retain the historical server
6/5 contract. Build must explicitly select `-PreviousVersion 2.4.19`; publication
uses the standalone operator's COS entry and publisher with a separate explicit
documentation checkout. See [release object verification](RELEASE_OBJECT_VERIFICATION.md).

Budget selection code may run in an isolated development candidate for interface
acceptance before a formal release. Merge that budget increment into this
candidate only after the authorized real 6146 preview, confirmation, persistence
and server readback succeed. Pending JOB, memory or import-automation evidence
does not become accepted merely by adding it to a source branch.

Ctrl+F replacement uses the same permission-checked atomic cloud mutation path
as grid paste. Search matches in read-only cells remain searchable but are not
replacement targets. A submitted or uncertain request is never reported as
"Replaced N cells"; replacement controls wait for the original request and
verified server readback, then refresh the search results. Stale search results
must be searched again before another replacement can be submitted.

The 2.4.16 candidate sends manual-import filenames in an ASCII-safe UTF-8
percent-encoded header with an explicit `percent-utf-8` encoding marker. The
server decodes marked names and preserves unmarked legacy filenames; unsupported
encodings and malformed encoded names are rejected before reading the body.
Deploy the compatible server decoder before distributing the updated client.
Raw uploads use the same direct first-party route as the business API without
inheriting machine proxy settings, while preserving TLS verification. The fixed
2.4.15 Lark intent and existing-request recovery guards remain in place. This
change does not replay failed imports or establish whether an earlier uncertain
operation committed; recover its existing identity first.

The separately gated [Lark collection-generation protocol](LARK_REFRESH_GENERATIONS.md)
coordinates browser collection before import and fences the original source
transaction. It also records field-level amount protection and split-total
differences. Focused isolated PostgreSQL/API concurrency checks passed on the
source candidate; production migration and live two-device collection remain
unverified. The 2.4.7 candidate retains the original login appearance and shows
the international Lark entry by default, subject to server authorization.
Product scope, version binding and the outstanding
signed-build/install qualification are recorded in [RELEASE_2_4_7.md](RELEASE_2_4_7.md).

The 2.4.8 candidate fixes the shared write/retry, permission-refresh selection,
contract identity/revision, and active Lark-session paths described in
[HOTFIX_WRITE_PATH_MATRIX.md](../HOTFIX_WRITE_PATH_MATRIX.md). Its targeted real
Qt/HTTP/PostgreSQL evidence is separate from the historical 2.4.7 full Gate.
Migration 089 and the new signed build/install checks remain release prerequisites;
long-offline Lark device refresh is outside this patch.

The 2.4.13 candidate adds API project-name review to the original Project Info
import entry, follows verified effective project identities, and accepts the
server's current Project Info presentation contract without replacing business
numbers with internal identities. A rejected project catalog preserves the last
verified directory and reports a visible failure; an unchanged background catalog
does not reload the current view. The existing cloud footer follows the current
view's verified/loading/unavailable state without asserting a source refresh.
Pending leaf edits drive the existing Grid busy state through acknowledgement;
other fields retain the original queue and independent revision checks, and
failed leaf inputs remain available through the original retry path.
The retained Gate and signed build/install qualification remain separate.

The 2.4.15 candidate retains conservative name matching and confidence hints,
and permits verified same-identity Workflow and cost-code reads while an earlier
request remains unconfirmed. The original request and write fence remain intact.
The 2.4.19 recovery also permits the verified Cost Summary read. An uncertain
forward edit no longer makes a current canonical view globally read-only: its
original project or verified legacy alias must belong to the current catalog,
and each new explicit edit retains its own server-checked revision and request
identity. A lost write response refreshes authoritative data and resumes other
explicit queued commands without rebasing them over the unknown request.
The durable original is neither deleted nor replayed. Actual owner transitions,
unknown/unreadable scopes, history moves, session and snapshot failures retain
their existing fences; a server receipt alone can confirm the old request.
Passive editability notifications do not restart the receipt retry timer or
schedule another task behind an active lookup. Explicit refreshes coalesce;
temporary history-read failures retry without replaying the original mutation,
while authentication failures stop the old session's poll. The additive
`POST /mutations/receipt/compact` lookup carries the original request hash and
ordered operation identities, not editable business values. It verifies the
same user, organization/project access, transaction evidence and revisions.
Missing evidence stays unknown or unavailable; there is no success inference,
resubmission, or fallback upload to the old receipt route. Deploy the matching
server endpoint before this client.

Permission lease renewal and unchanged effective decisions do not reinstall
the grid. Lease expiry still rejects writes, and identity, scope, version,
decision changes or failed permission reads invalidate the retained presentation
signature. That signature is never a write authorization.
Unchanged permission renewal also retries an installed ledger's guarded
committed-to-saved transition without rebuilding the grid. Loading, last-known,
failed, wrong-view and older-ledger displays cannot finish that receipt.
HTTPS business reads
reuse one fully configured SSL context per CloudClient owner; requests retain
separate headers, responses and deadlines. Trust-configuration value changes
replace the context. Changing certificate-file contents at the same path or
the Windows trust store requires a new client owner/process, as with the
existing persistent HTTP transport.
An unconfirmed Ctrl+F replacement releases its dialog for another explicit edit
without claiming success. Operation generations prevent an earlier late receipt
from completing a later replacement.
Unconfirmed supplier candidates do not become effective owner IDs; imports keep
their retained identity index and manual ownership remains authoritative. The
policy-only recovery candidate is version-bound; isolated evidence does not
establish production deployment or installed-client acceptance.

The pending-cost edit repair permits input only at cost-code levels 1 and 2,
including retained snapshots and paste dispatch. Explicit HTTP rejections save
the original request and a bounded rejection identity in the encrypted draft
store in the same transaction that releases that request's pending fence. Lost
responses retain their original pending request. A verified project scope can
proceed independently of an unknown cost-code or project-profile write in
another project. The 2.4.19 canonical-view policy above also permits fresh
explicit edits in the same verified project while keeping unknown/unreadable
scopes and history moves protected. No legacy request is cancelled or replayed.
The optional deferred-tracking experiment is excluded from this repair.

The staged, disabled-by-default international Lark sign-in contract is documented
in [LARK_LOGIN.md](LARK_LOGIN.md). It separates verified employee identity from
department business authorization, preserves password login and existing session
revocation, and requires separate approval before configuration or migration 087.

**Recommended read order**
1. [`AGENTS.md`](../AGENTS.md) — placement rules, quality gate, frozen files
2. This document §0.5, §3, §7.5 — architecture and domain model
3. §2 feature row for the area you are changing
4. [`docs/SYMBOLS.md`](SYMBOLS.md) — locate classes and functions by name
5. Matching `docs/ui_redesign/*.md` before changing fields, formulas or roles
6. [`STORAGE_LIFECYCLE_RUNBOOK.md`](STORAGE_LIFECYCLE_RUNBOOK.md) before cleanup, deployment storage work, or changing development machines
**Where to put new code** (from [`AGENTS.md`](../AGENTS.md) §1):
```mermaid
flowchart TD
  start["New code / change"] --> q1{"Only about launching / installing deps?"}
  q1 -- yes --> launcher["CostFlow.py or costflow/app/bootstrap.py"]
  q1 -- no --> q2{"Pure logic, no Qt, no I/O side effects?"}
  q2 -- yes --> helpers["costflow/*.py domain modules or costflow/services/"]
  q2 -- no --> q3{"Long-running / browser / network / Excel work?"}
  q3 -- yes --> workers["costflow/workers/ or costflow/integrations/"]
  q3 -- no --> q4{"Reusable widget or dialog?"}
  q4 -- yes --> views["costflow/views/"]
  q4 -- no --> q5{"A MainWindow feature / orchestration?"}
  q5 -- yes --> controllers["costflow/app/controllers/ mixin"]
  q5 -- no --> mw["costflow/app/main_window.py widget wiring ONLY"]
```
**Detached worktree handoff rule:** if a handoff window opens in a detached
worktree, check `git status --short --branch`, `git log -1 --oneline --decorate
HEAD`, and the approved base before doing any analysis. Do not refresh or switch
automatically; if identity differs, stop and report it instead of guessing.
**Key entry points**
| Task | Start file | Key symbols |
| --- | --- | --- |
| App boot | `CostFlow.py` → `costflow/app/bootstrap.py` → `main_window.py` | `main()`, `_run_startup_login_gate()`, `MainWindow` |
| Load authoritative data | `app/controllers/cloud_authority.py` → `services/cloud_runtime.py` / `services/business_api_read_models.py` | `_v2_load_cloud_authority_view`, verified snapshot publication |
| Show grid | `app/controllers/cloud_authority.py` → `views/grid.py` | `_v2_cloud_grid_rows`, `Grid.apply_state` |
| Edit cell | `app/controllers/cloud_authority.py` | typed mutation queue, OCC conflict handling |
| Filter / search | `app/controllers/filtering.py` | `_v2_apply_filters` (200 ms debounce), `_v2_apply_filters_impl` |
| Online refresh | `app/controllers/refresh.py` -> `integrations/*` -> `business_api /imports/files` | `RefreshMixin`, `ingest_source_artifact`, `BusinessApiFlowSourceImportAdapter.import_file` |
| Shared-business writes | `services/cloud_runtime.py` → Business API | typed mutations/import preview-confirm/jobs |
| Permissions | `services/permissions.py` | `PermissionService.check_action` |
| Scoped windows | `views/scoped_workbench_dialog.py` | `ScopedWorkbenchDialog`, `ScopedViewService` |
| Feature map / refactor anchor | `costflow/feature_map.py` | `FEATURE_ROUTES`, `feature_route_by_id` |
**Shared-business runtime state** (on `MainWindow`)
| Attribute | Role | Set by | Invalidated by |
| --- | --- | --- | --- |
| `_v2_cloud_runtime` | authenticated HTTP/SSE authority adapter | startup login gate | session loss / close |
| `_v2_cloud_authority_state` | verified scope, revision, hash and publication state | cloud authority controller | scope/session generation |
| `_v2_cloud_snapshot` | displayed verified `cloud_ui_snapshot.v1`; may be last-known and read-only while freshness is pending | snapshot worker after manifest/hash validation | scope replacement / session loss / rejected integrity |
| `_v2_cloud_showing_last_known` | prevents business writes from a retained or restored stale view, including scoped-dialog dispatch | last-known preload or transient read failure | fresh verified publication / session reconfiguration |
| `_v2_cloud_mutation_queue` | in-memory pending UI operations; not a durable authority | cloud authority controller | accepted/rejected mutation / close |
| `_v2_cloud_change_generation` | stale-listener publication fence | scope listener setup | reconnect/scope/session change |

Legacy `_costflow_records`, `all_records`, `SplitEngine`, presenter caches and
SQLite DAOs remain migration/test surfaces only. They are not reachable as
shared-business read, write, calculation or fallback authority in the shipping
2.3.0 cloud runtime.

The post-2.3.0 repair retains a complete, self-verified cloud snapshot for the
same authenticated account, organization and authorized scope when a transient
refresh fails. The worker may show that disk cache before a slow manifest read,
with an explicit read-only warning. This does not validate the runtime authority
epoch or make the cache an edit baseline. Ordinary refresh invalidates freshness
without deleting verified bytes; identity/integrity failure still rejects access.
This is a cache of a published cloud result, not a fallback to legacy SQLite
business computation.

FLOW revalidation retains the already verified immutable row store within the
same worker load cycle. An unchanged complete manifest reuses those rows instead
of decrypting and assembling the disk cache repeatedly. Reuse still requires the
same authenticated session, authorized scope, complete manifest and authority
generation; a concurrent event invalidates the candidate. Cached navigation that
needs a new display projection prepares it on the existing snapshot worker and
checks authority again before publication. Pending write errors and read-only
last-known status remain visible. See [WORKFLOW_LOAD_REPAIR.md](WORKFLOW_LOAD_REPAIR.md)
for the incident evidence and verification limits.

The repair also checks updates and displays the installed version on the login
screen before submitting credentials. A server version rejection remains a
required-update state even if a cached feed is older. Unknown latest versions
offer Retry; never guess an installer version or send regular users to a private
GitHub release. Already shipped binaries without this entry require the verified
official Full Setup. First-party login, session/admin/SDK and business API
transports use the same explicit direct policy while retaining TLS certificate
and hostname validation; they do not change machine proxy settings. Window close
retains owned threads until they finish. Close/update polling treats an already
deleted Qt worker as stopped, including deletion detected during method lookup.
Running workers still finish cooperatively before teardown. Closing a detached
view hides that child while preserving its owner's session.

Project publication schema `project_analysis.v9` carries budget quantity, unit
price and source detail, plus project/child-code contract candidates. Contract
display labels are separate from persisted split-row attribution IDs. The top
Download action opens its controls directly; Tools retains combination filters
without a duplicate download entry. Source flow cost codes remain verbatim;
recognized codes and Cost Summary Detail use code plus English description.

The Tools entry opens only Start, Sources and Combined Filter; Download opens
the existing download controls directly. Both command bands are initially
hidden and close on an outside click or Escape, while owned dropdowns and
dialogs remain usable. Hiding a band preserves the selection and running task.
Selection actions are integrated beside the original destination, save mode,
browser option and start/pause/resume/cancel/retry controls; there is no second
download menu or options dialog.

Attachment downloads are desktop operations: displayed third-party links go
from the local browser directly to Lark/Ramp and files are saved locally. They
do not use a CostFlow server proxy, permission request, business mutation,
calculation or synchronization. Local checks fence stale account/session/view
selections. Automatic partial-page checks cannot masquerade as a complete
selection; explicitly checked verified rows can download independently of
unrelated background preload. One task owns its captured destinations until
the worker thread exits. Progress maps only to its selected leaf identities;
refiltering cannot redirect or cancel the task. Network failure retry retains
failed tasks and original destinations; archive-copy retry uses local files.

The project head binds one `project_facts.v2` bundle: shared source records,
leaf references, authoritative financial values and server-declared edit routes.
Five desktop views reuse that bundle and the same display assembler. Payment
date events expand into four granularities locally; actual zero/refund-net-zero
entries, complete axes and exports are preserved. No period matrices or five
separate presentation tables are published for new project generations.

The PostgreSQL read adapter converts cursor rows as they are yielded instead
of retaining a complete driver dictionary list beside converted rows. The
returned business result is still complete; this is not user-facing pagination
and does not remove the driver's underlying result buffer. Source coverage
validates converted source rows individually, retaining all fingerprint, revision
and failed-job checks without collecting every source body. Iterators close on
normal completion, conversion failure and early consumer exit. Read timing excludes
consumer processing pauses, but still includes conversion and cursor fetch time.

Source FLOW delta finalization refreshes project rollups only for the projects
present in the changed source records' complete before/after leaf images.
Unchanged sibling images still contribute their project identity. Admitted
baseline rollups supply untouched project amounts, counts and revisions;
affected groups are replaced from PostgreSQL, including removal of empty groups.
The final small project directory uses database ordering. Old images without a
project identity or baselines without rollups retain the full scoped reader.
Admission fences, source coverage and atomic root/outbox publication still run.

Source FLOW delta finalization disables PostgreSQL JIT only while reading
organization-wide publication metadata and source coverage on its existing
transaction. The reader restores the previous setting on success; a nested
transaction restores it on error or cancellation after the worker thread drains.
The query and all identity/revision/completeness checks remain unchanged. This
does not alter database-wide settings or defer authoritative validation.

Runtime generation guards request only the financial revision from each sealed
project's values, alongside the unchanged input proof and publication status.
Status queries restrict publication revision, organization and project selection
inside each storage branch before loading financial versions or expanding
presentation values. They must not expand historical publications through the
union compatibility view and discard them afterward. The legacy storage branch
retains its original values/proof semantics; compact reads extract identity
directly from financial values without constructing presentation overlays.
They do not transfer per-code financial facts or presentation notes solely to
validate a generation. Financial edits and project readers retain the complete
values by default; both modes apply the same proof, dependency and terminal-job
checks, including legacy proof compatibility and malformed-reference rejection.

Supplier supplementation first removes source payee labels that exactly equal
an active master label. It then probes eligible FLOW leaves and manual state
only for the remaining source records, with a bounded indexed lookup that also
works before import statistics exist. Other spelling/alias/fuzzy decisions stay
in the existing resolver. Deleted suppliers remain candidates for restoration;
refresh source scope, manual exclusions and cross-source stale repair are intact.
Batch status SQL expands schema-v2 terminal coverage once per distinct
organization/content-hash reference, then joins the shared membership map to
projects. It does not rebuild the same JSON membership map for each project.
Per-project legacy arrays remain readable, and missing/corrupt shared coverage
still fails validation; membership reuse never covers a newly failed task.
The financial component of a runtime generation is the sealed project's own
`financial_output_revision`, not the latest organization publication revision.
Publishing a peer therefore cannot change an unchanged project's generation
tuple. The organization tuple changes only at affected project entries. Existing
source, dependency and event fences still apply independently; this does not
permit bypassing a stale FLOW head or a failed/pending financial input.

Cold FLOW Grid preparation runs in the existing `CloudSnapshotWorker`, using
the captured columns, language and permission context. Installation remains on
the UI thread after generation, scope and context checks. If the context changes
while preparing, the retry also prepares off-thread rather than synchronously
restoring the cached rows. Cancellation suppresses installation; preparation
failures use the visible cloud-error path. This does not establish warm-revisit
or complete-load performance acceptance.

The desktop runtime factory requests complete FLOW through `flow_bundle.v1`
with `normalized-row-arrays.v4` shared row descriptors. Its JSON manifest
negotiates the same representation as the gzip NDJSON body; session and
transport retries preserve that negotiation. A missing project financial
publication does not block this FLOW read: source completeness is still
verified and unavailable financial totals remain explicit. The decoder must
verify the final frame and EOF before activation. Validated scalar edit templates
are wrapped directly as immutable descriptors; only variable payloads require
recursive freezing. For a cold complete-body request, gzip chunks can be sent
while encoding continues through a two-chunk bounded buffer. The existing shared
construction retains the complete compressed body for subsequent readers; socket
disconnect detaches the consumer without cancelling that construction. Root/data
registration precedes encoding, and response EOF follows successful construction.
Warm responses retain their published bytes and Content-Length. This overlaps
encoding and transfer only: native reading, normalization and root preparation
still precede the first chunk. Normalization binds contract candidates one row
at a time and validates its newly owned rows without duplicating the complete
row/value collection. The complete FLOW builder transfers ownership of its
native row list and replaces processed entries with normalized rows, releasing
the original dictionaries progressively. A failed candidate is discarded;
ordinary normalizer callers still retain their input unchanged.
The consumed complete-FLOW normalizer invokes the same FLOW mutation rules with
a route collector and constructs full edit descriptors only for unique fixed
templates. Each row retains its identity, OCC revision and variable payload;
contract assignment and override revisions remain distinct. Ordinary callers
keep expanded descriptors. This avoids constructing, normalizing and then
compacting seven full descriptors per row without changing permissions,
canonical values or the wire protocol.
It also shares immutable presentation profiles while producing rows, bounded
by the existing 256-profile/256 KiB catalog limits. Unknown/oversized profiles
stay unchanged; JSON-distinct numeric and boolean values are not conflated.
When values mirrors the exact same structure object, both references are
replaced together; divergent mirrors remain unchanged for validation.
Presentation validation canonicalizes an aliased structure object once, retaining
the same type/value checks; distinct mirrors are still canonicalized and compared.
No object identity alone bypasses validation.
Consumed server FLOW rows store values in immutable arrays with a shared
field-position mapping, bounded to 256 layouts per construction. JSON/hash
adapters expand only the current bounded value object; canonical field presence,
ordering rules and values remain unchanged. Ordinary non-consumed callers and
the wire protocol retain their previous representation. Complete-bundle encoding
projects these immutable cells directly with one shared position/missing-field
plan per layout (at most 256). It avoids per-cell Mapping lookups, retaining
explicit-null versus absent-field distinctions and ordinary dictionary fallback.
Decoded edit routes retain immutable shared templates and per-row bindings;
the complete descriptor is assembled only when a consumer accesses it. Existing
mapping, JSON, validation and edit consumers still see the same descriptor and
canonical hash. Equal string-only variable payloads share one object within a
row; JSON-distinct numeric/boolean payloads are not interned by Python equality.
Local display search over more than 1,000 rows yields between cells on the
existing dialog's Qt timer, targeting 12 ms slices. It still searches the exact
localized displayed cells and waits for the verified complete FLOW base. Pending
matches are visibly incomplete and cannot be jumped to or replaced. A new query,
model change, view/authority identity change or dialog close cancels that scan;
unchanged authority renewal does not. Only a completed scan can report no matches.
This removes a long single search callback, not the total scan cost or a claim
that full-range search already meets its latency target.

Legacy and bucket-root cache validation retain the complete FlowRowStore rather
than expanding another full row collection. Canonical JSON bounds inspect
compact edit bindings without materializing descriptors just for size probes;
only string-only immutable leaf bounds are reused within one bounded encoding.
The encoder still visits the actual content. Legacy 33-field business hashing
reads retained column vectors directly instead of copying all display columns.
FLOW block JSON parsing marks floating-point values through the existing strict
bundle parser's float type, allowing the native row encoder to preserve Python's
exact canonical bytes. The same bounded probe permits native canonical chunks
only when every floating value has that marker; ordinary floats, custom values
and unsupported native encodings retain the standard JSON behavior. No digest
is cached or skipped. Persisted bytes, schemas, old-reader compatibility,
complete manifests and all content/business checks remain unchanged. Ordinary
cache encodings use the standard C encoder without a recursive preparation copy.
The native encoder expands exact retained edit bindings directly into its JSON
mapping, avoiding temporary frozen wrappers and their second copies. It still
encodes every descriptor and variable value; custom binding subclasses retain
their public mapping behavior, and no serialized descriptor is memoized.
These changes do not establish cold-start, first-input or full-query latency
targets; complete cached presentation still waits for full validation.
The bundle encoder consumes retained edit bindings directly and validates each
shared template once per catalog, avoiding per-row expansion and re-extraction.
Custom bindings retain the ordinary descriptor path; encoded frames are equal.
Other validation callers retain copying by default;
identity, hierarchy and structure checks run in both modes. Corrupt or unsupported
responses do not silently downgrade or restart a paged download. Deploy the
matching server before this client. The factory currently retains legacy
content-hash compatibility; bucket-root financial delta activation and the
full-scale latency/memory acceptance remain pending in the V2 progress record.
The existing staging complete-FLOW collector records a bounded 20 ms process
memory sample (baseline, sampled peak, end and growth). Its scope is explicitly
`collector_process`: in-process API tests combine server/client allocations and
cannot certify either independent process budget. RSS is always recorded;
private bytes are included when the platform exposes them. Sampling failure is
reported as incomplete, and the sampler is stopped on transfer failure too.
The retained PostgreSQL FLOW test module also runs a fresh Uvicorn server and
a fresh HTTP collector in separate spawned processes. Fixture preparation
stays in the parent, which receives only result summaries. This separates
server construction memory from HTTP decoding memory and exercises real
streaming; it still excludes Qt/Grid activation and shaped-network acceptance.
For clients negotiating bucket roots, same-project FLOW notes, recognized codes,
split amounts, recognized suppliers, contract attribution and dynamic-cost inclusion can publish an
atomic row/root successor. Financial edits bind the
new authoritative financial contract, status, rollups and footer in the same
transaction; consecutive edits advance the data fence without a complete GET.
An existing implicit organization FLOW root can advance in the same transaction,
using a separately read organization row image and organization financial metadata.
The organization subscriber consumes the existing project event; no global financial
write or global event is introduced. SSE filters organization totals out of project
subscriptions and differently selected organization scopes, then rebinds the message
hash. Scalar receipts bypass complete FLOW enrichment in the real events endpoint.
Explicit organization selections, source-filtered roots, project moves and source
import root deltas are not yet covered by this same-project receipt path.
Native FLOW marks its inclusion flag as already resolved from leaf overrides
and source rules. Display normalization preserves that authority and keeps the
separate source flag unchanged; it must not recompute a leaf decision from the
source status. Invalid resolved values fail explicitly.
Local FLOW grouping keeps one stable display identity per canonical leaf,
independent of its code. Changing a code moves the leaf between synthetic
headers without invalidating its persistent selection index. Grouped display
still assigns each leaf to exactly one bucket and does not duplicate amounts.

Cost-code financial facts v12 classify each own contribution against complete
dictionary identities before ancestor aggregation. Unknown or empty codes enter
one unclassified bucket; neither descriptions, prefixes nor historical fact keys
create dictionary membership. A dictionary parent may retain its own expenses.
Display grouping uses the same classification while preserving source fields.
Deployment requires authorized regeneration of older financial facts; the client
must not relabel stale aggregates as current financial results.

Explicit Payment item amounts independently require one leaf per item, including
repeated project names and zero amounts. Empty source codes stay empty. Generated
item leaves use only their corresponding source description for recognition;
missing item descriptions cannot fall back to a parent description.

Derived desktop views reuse immutable, already-validated JSON bytes, limited to
four entries and 128 MiB per runtime. Account, organization, project, view, facts
revision/hash, assembler and independently verified preferences bind reuse.
Every window decodes its own mutable payload. A last-known cache candidate never
grants freshness; online confirmation and the current authority epoch are still
required before editing. Session changes, discard and close release candidates.
This byte budget covers retained encoded views, not decoded window models or
the total client process memory.

Only the runtime's private, fully validated derived cache can reuse a scalar
validation template. Each read still checks scope, facts, preferences, session
and authority epoch, decodes independent data and applies the original row
validator. External envelopes never acquire a trusted flag. Closing a runtime
sets a terminal fence under its authority lock before invalidating its cache.
Non-fact views do not wait on a project's display-assembly lock.

For complete FLOW previews, the runtime checks the signed-in account, project
grants and authority epoch before exposing local data. The SQLite transaction
binds the actual protected snapshot head, row order, original buckets and
prepared buckets to the verified content root. After an incremental write, the
reader checks the changed canonical buckets against the new row commitments
and reuses sibling proofs only when their protected bytes still match. A changed or damaged derived
record takes the verified restore path. A fresh matching server manifest is
required to restore editing.

A grouped FLOW view can reopen its protected display columns, ordered group
membership, totals and full-range search index. The binding includes the scope,
snapshot identity, language, column configuration and display options. The
first visible rows have a small directly readable projection. Other rows use
the same verified column generation and materialize private edit data on
demand. Older style columns are compacted within their verified generation.
Per-row editor values resolve from the corresponding authenticated fact page. A missing display generation is built from the verified base. Local
filters publish the selected identities together. A model edit invalidates
the affected projection before it can be reused.

The desktop keeps the original protected cache records. For large FLOW row orders,
snapshot heads and query indexes it can also read an authenticated local frame.
Each frame uses a fresh AES-GCM key protected by the Windows user’s DPAPI context.
The authentication covers the field, scope and the digest of its source ciphertext.
A damaged frame falls back to the original protected record. Row handles resolve
against the pinned fact pages as the grid or a business operation accesses them.
A verified page directory binds each protected page to the exact head, order and
canonical proof. A row read authenticates the actual pinned page before decoding
it and can recover from the matching original bucket if that page is damaged.

Fact-grid row construction runs in the snapshot worker using a captured plain
display context, with cancellation checks and no QWidget access. Prepared rows
bind scope, source/view identity, preferences, display context and generation.
The GUI installs them once; a matching cached-to-fresh confirmation restores
authority without rebuilding the installed grid. A changed context, closed
window or cancelled generation cannot install a late preparation result.

A transient transport failure retries a safe GET once; writes are never replayed
by that transport retry. A last-known read-only page schedules revalidation with
1–30 second backoff while the same window, runtime, scope and authority generation
remain active. Leaving the scope, changing session or closing the window fences
the callback. Only a validated fresh response restores editing.
Confirmed active computation uses a distinct pending response; unresolved failed
jobs and malformed results remain unavailable errors. The desktop separates
those states from transport failure, retains the verified read-only surface,
and shows a saved acknowledgment while authoritative results are being confirmed.
An incremental event advances the verified subscription cursor only after its
content is verified. While publication is explicitly pending, the listener may
observe ordered notifications without advancing the reconnect cursor or replacing
verified facts. Reconnection starts from that verified cursor. The server retains
the original durable event when either recognized publication-pending type prevents
an embedded snapshot; other failures are still surfaced.

Recognized-code and remark edits retain their local input until acknowledged.
After a valid own acknowledgment, another serial edit may use its own verified
entity and field revision while derived publication remains pending. A busy
request, unknown automatic sibling revision, foreign event, gap or conflict keeps
the applicable input fenced. A full mutation receipt and its restricted SSE signal
are validated against their respective payload hashes, then matched by the actual
operation, client mutation, entity, field and revision. Fresh rows retire covered
acknowledgments without overwriting normalized semantic values with display text.
Failed input remains available for an explicit retry, correction or discard.

Publication JSON uses bounded C-encoded subtrees instead of a Python loop over
millions of tiny tokens; transfer byte limits and exact decoded content remain.
Shared read-only directory fragments are encoded once per protected publication
transaction within an 8 MiB raw-byte budget, counted inside the existing
128 MiB preparation budget.
Full-project preparation retains one immutable compressed directory, with its
hash bound into each project's private packet, instead of duplicating that
directory in every prepared gzip. Its retained raw representation, compressed
bytes and shared fragments remain included in the same capacity check. Binding
restores the complete directory from the verified bytes. Global eager publication
already owns the exclusive organization input gate: it freezes each project's
metadata and any ledger-only fallback values before advancing the financial head,
then prepares, binds and publishes one project packet at a time in that same
transaction. Frozen inputs and the live packet share the unchanged 128 MiB limit;
any later preparation or publication failure rolls back every earlier write.
Its financial counter lock is held during this bounded project preparation.
Scoped eager work still prepares all packets before taking that counter lock, so
unrelated scoped projects do not acquire additional preparation-time contention.
Binding can reuse unchanged JSON member fragments from that project's decoded
preparation; the transient fragments share the
8 MiB cache budget and are released after binding. Each final project carries its own complete
hash-bound facts and financial revision. PostgreSQL JSONB storage reuses those
encoded publication bytes rather than serializing the fact tree again on the
event loop. See [the 2.3.2 cloud performance investigation](CLOUD_PERFORMANCE_232.md)
for measured workloads and the production application boundary.

Mutations and workers share project/actual-candidate dependency guards. The
default eager publisher shares dropdown directory reads and terminal-job capture
within its protected transaction, with contract choices filtered per project.
No shared capture survives into another publication. Unrelated project
financial identities and FLOW cursors stay stable. Its runtime metadata barriers
batch project heads, and ordinary eager-mode reads do not enqueue computation.
Pure formatting/hashing runs off the API event loop. Pure note changes reuse prior
financial values while refreshing note content, OCC and notifications. The server
classifies exact note fields and actual supplier-job dependencies; clients cannot
forge these job flags. Mixed financial batches conservatively recalculate. See
[`CLOUD_FACTS_CLIENT_VIEWS_PROPOSAL.md`](CLOUD_FACTS_CLIENT_VIEWS_PROPOSAL.md) for
the approved division, local measurements and migration/recovery boundaries.

Before view or project-scope
navigation changes the grid's authority metadata, the grid commits any open
editor through its delegate and existing save signal. A model reset must not
silently discard typed text. Escape cancels the editor without submitting;
navigation does not waive permissions, OCC or authoritative publication.

Cost Summary keeps its immutable financial publication, but profile edit tokens
come from the authoritative project profile row. One read transaction binds the
displayed project type, cost owner, progress and area type to that row's values
and revision; a pending profile publication cannot borrow a newer edit token.
Cached view navigation checks runtime generation and content identity locally
before reuse, including changes received while another view was visible. An
explicit revision conflict clears the pending edit slot and retains normal OCC
resolution; uncertain network outcomes retain the original retry identity.
Unhandled HTTP/1 errors keep the uniform redacted 500 response and declare
`Connection: close`, matching the server's subsequent socket closure. The client
must not pool that failed connection. This adds no automatic write retry and does
not clear pending edits; explicit recovery keeps the original idempotency key.

The opt-in `BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1` path publishes complete
financial values and input seals before generating requested project packets.
The mode is bound to each newly queued financial job; changing the environment
does not reinterpret existing queued jobs. Migration 059 adds nullable proof/hash
columns while preserving old financial values and eager readers. Summary and
metric readiness use the financial seals. A cold project read, after existing
authorization, admits at most one durable materialization per input target and
returns typed pending. Failed, cancelled or exhausted work is visible and cannot
be restarted indefinitely by GET; the existing project recalculation action
provides an explicit repair route. A terminal requested-project materialization
returns `runtime_project_repair_required`; only that authenticated response can
enable the matching project's one-use toolbar retry. The grid remains read-only,
and a changed session, scope, generation or event epoch invalidates the retry.
Upstream financial failures, corrupt snapshots and transport errors do not grant
it. The job adapter sends the project list in the existing top-level `project_ids`
field and keeps the four scalar scope fields as strings, matching the server's
request model. No calculation-eligibility field is introduced.

For eager project packets, a previously successful bootstrap may discover later
output corruption even though financial input identity, row counts and schema are
still current. Under the existing bootstrap mutex and input gates, this admits
one separately audited integrity repair per original input target. Its identity
is a fixed hash of that target, never a new damage hash or random retry token.
All original jobs must have succeeded; upstream gaps and deferred packets are
ineligible. Complete packets do not rebuild. A failed, cancelled, pending or
already consumed integrity attempt cannot allocate another automatic repair,
even after another loss at the same input target. The repair uses existing job
permissions and publication logic; it does not alter source rows, business-role
privileges or the typed client retry policy above.

The batched financial status reader filters pending jobs and uncovered terminal
jobs before accessing their historical project scopes. Per-project terminal
coverage supports direct key lookup; complete proof hashes, dependency versions
and failed/pending states remain authoritative. This avoids repeatedly fetching
wide historical JSON scopes for every summary project.

Deferred workers prepare in a read-only repeatable-read transaction without
business advisory locks. A requested packet is also bound, hashed and compressed
there. After ending that transaction, the worker obtains the existing dependency
guards and revalidates the complete original input versions before its own version
increments, actual scope, financial baseline and unfinished prerequisites. Only
then can it atomically publish. Changed inputs refund only the current live,
uncancelled attempt; cancellation and reclaimed leases cannot publish or refund
another worker's job. This design is under qualification, including the time
spent in final locked validation and writes. See
[`CLOUD_PUBLICATION_CLIENT_BOUNDARY.md`](CLOUD_PUBLICATION_CLIENT_BOUNDARY.md)
for the compatibility, consistency and deployment boundaries.

The 2.4.0 deployment uses the complete 045–086 migration catalog. It requires
the installed baseline through 060, validates installed hashes, and applies only
missing migrations in a transaction with writers stopped. Readback checks retained
059/060 contracts and the final V2 tables, RLS, table and column permissions,
constraints, indexes, source fingerprint trigger, and financial read views. The legacy
`financial-input-seals-059` profile remains a fixed qualification helper; current
release entry points reject it because it omits the V2 migrations. Production acceptance remains
bound to the signed source/image, backup, maintenance and restart readbacks.
Returning from deferred mode requires stopping admissions and finishing or
cancelling materialization jobs. An old database clone cannot replace post-reopen
user writes. A rollback must preserve leaf overrides and accepted edits; an older
server that cannot interpret these fields is not a valid post-reopen rollback.

The staged V2 server option `BUSINESS_SCALAR_EDIT_MODE=atomic_v1` connects forward
single-leaf updates to synchronous FLOW and financial publication inside the
existing mutation transaction. It requires current sealed financial and leaf
baselines under `BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1`. The transaction
retains permissions, OCC, history, audit, idempotency and durable events; no
required computation jobs are queued for a successful scalar commit. The saved
response includes `authoritative.financial_commit` with the committed generations
and `authoritative.committed_delta` using `scalar_edit.v1`. Durable project events
carry only that project's delta: moves remove the old project's row and upsert
the new project's row. Mutable leaf data includes code description, supplier,
manual state and warnings; financial patches include changed values/cost facts,
their positions and before/after financial-value hashes. These hashes are not
FLOW bucket roots. A newly owned leaf has a null base leaf revision. Consumers
must apply/dedupe per operation and project, since a move emits two scoped events.
This is a staged protocol; desktop application and FLOW-root integration remain
unfinished, and batch/history paths retain their existing behavior.
Leave the option unset until client delta integration and the V2
production-equivalent qualification/cutover are complete. No production switch
is implied by this documentation or a passing repository transaction test.

The project publication barrier checks historical terminal jobs once per shared
coverage identity. Active or failed jobs and uncovered dead/cancelled jobs still
block their applicable project or global dependency scope; legacy inline coverage
remains valid. This avoids repeating the same large coverage lookup for every
project without bypassing publication readiness.

Transaction-owned psycopg readers declare already-decoded JSONB so text inside
the facts remains byte-faithful. Typed vendor/supplier replay and unchanged source
imports do not advance business dependency versions. Mutation receipts and
privacy-preserving SSE signals each bind their own exact payload hash; notification
scope is verified independently of that hash.

Lark parent reconciliation locks matching source identities in the existing import
transaction using hashable set membership. Its accepted-parent difference pass
reuses those locked rows and retains the same normalized content comparison,
deletion protection and source-version checks; it does not reload their bodies.
Other callers retain the existing bounded fingerprint/body reads.

Ledger previews, final accounting and background comparisons share an explicit
candidate-record input check. Current source fingerprints, leaf batches, vendor
bindings and the latest job per record/family must agree; failed or cancelled
rebuilds cannot join old split amounts to new source identities. The check covers
cross-project numbers, unknown-project records and Ramp candidates without adding
an organization-wide readiness scan. Shared supplier aliases use coherent published
names, preserving existing whitespace normalization and excluding mixed versions.
Exact confirmed recipient names take precedence over inferred raw-payee aliases:
a split recipient override does not rename the source parent's payee. Duplicate
confirmed names and nonunique inferred aliases remain unresolved; source fields
are unchanged. Preview and accounting use the same identity construction.

Ledger annotation publication uses one scoped batch statement: retire absent
identities, insert new identities and update changed bodies. Unchanged rows retain
their physical versions and the ledger revision that last changed their body.
Current readiness comes from the publication's comparison input/content hashes,
not a requirement that all annotation rows carry one uniform ledger revision.
Money text scale is preserved because it participates in the existing content hash.
The staged v3 project packet stores one complete `ledger_comparisons` baseline,
including annotations for leaves outside the visible dynamic-cost subset. Its
leaves reference that baseline by identity instead of duplicating annotation
bodies. Unpacking restores the display association; the v2 adapter restores the
old inline representation. Scalar candidates apply comparison upserts/deletes
to that verified baseline and check the complete target comparison hash. The
shared hashing function retains the existing persisted hash algorithm.

Future deployment must apply migrations057/058 and republish corrected project
heads before claiming the changes live. All API/worker writers must use the same
dependency protocol. Migration058 shares terminal-job coverage by content hash;
rolling back old server code requires restoring its legacy coverage arrays
first. Allocated database files may remain reusable after old rows expire;
production compaction needs separate backup, lock and rollback planning.
---
## 1. What CostFlow is
CostFlow is a Windows desktop application (PyQt6) for construction cost and
payment analysis. In 2.3.0, PostgreSQL is the only shared-business authority.
Speed Lark, Payment Lark and Ramp artifacts are uploaded through the Business
API, parsed on the server, persisted as authoritative source rows, processed by
server jobs and published as revision/hash-bound facts and bounded read models.
The desktop performs filtering, sorting, grouping and display formatting
only on already verified authoritative facts; it does not rebuild shared recognition,
splits, contract attribution or financial projections locally.

Lark import confirmation shows business differences, not just transport inventory
counts. After capability discovery, the desktop sends only the required delta
bodies to `/source/delta?preview=true` with `preview_only=true`. The server runs
the existing content and Lark identity reconciliation in a repeatable-read,
read-only transaction. Preview does not persist source rows, jobs or revisions.
The regular commit recomputes the same differences under its write fences and
rejects a changed preview hash. Both paths retain the same permission, session,
version, bounded compression and content checks. The explicit body marker makes
old servers reject a preview during rollback instead of importing it. Ramp keeps
its existing durable identity-reconciliation preview; absent counts are unknown,
never inferred to be zero. Original fields and financial authority are unchanged.
- Language/runtime: Python 3.13+, PyQt6 GUI.
- External engines: `openpyxl`/`pandas` for tabular files, `playwright` for
  user-session source acquisition, `keyring` for credential references and
  PostgreSQL for shared business data. SQLite may contain only allowlisted
  device-private state and is never a shared-business fallback.
- Entry point: `python CostFlow.py` (thin launcher) or `python -m costflow`.
The 2.4.3 patch aligns the public source inventory/delta proxy limit with the
existing 8 MiB desktop/API contract. Include
`business_api/nginx-source-delta.snippet.conf` in the API TLS server and verify
both content-length and chunked requests through the public boundary. Other
routes retain their existing limits. Original config, syntax check, rollback
and public readback are required; application-image compatibility does not
substitute for ingress evidence. See `docs/RELEASE_2_4_3.md`.
The product-owner-approved focused Gate exception applies to this patch. Its
signed desktop baseline is immutable 2.4.2; API images, migration 086 and floor
2.4.0 are retained with fresh readbacks. Historical tags/assets/evidence must
not be overwritten. The live feed advances only after new asset readbacks.
The formal successor deployment validates the installed migration ledger and
requires the verified 060 baseline and applies only missing migrations061–086 in
one transaction with every database client stopped. Readback retains the legacy
permission and seal checks and verifies the final V2 authority/cache structures.
Both API and executor receive and read back the same publication and scalar-edit
modes. Scalar mode defaults to empty; explicit `atomic_v1` requires `deferred_v1`
and the complete 086 catalogue. Preparing these controls does not enable them in production.
Before public ingress reopens, recovery can restore the protected database clone.
After public writes resume, recovery must retain the current database: stop all
writers and deploy a qualified compatible forward repair that preserves leaf
overrides, V2 ledger decisions, manual payment corrections, original payment values,
content-root protocols and financial semantics. Rebuild and verify project views
before reopening ingress. The previous 2.3.4 server is not a qualified post-write
rollback. Never replace subsequent edits with the old clone.
The 2.2.2 and 2.2.3 plans and their receipts likewise remain historical, not a
current Gate, action inventory, or future execution authority.
The `docs/ui_redesign/` documents define its field, PostgreSQL, formula,
permission, report and source-version contracts; their old phase breakdown is
historical and cannot replace the master Phase 0–9 plan.
**Design contract index** (do not change code without updating the matching doc):
| Document | Governs |
| --- | --- |
| [`DATA_DICTIONARY.md`](ui_redesign/DATA_DICTIONARY.md) | Field keys, prefixes, terminology, source columns |
| [`SUPABASE_SCHEMA.md`](ui_redesign/SUPABASE_SCHEMA.md) | PostgreSQL cloud schema, migration-only local mirror inventory, audit/authority keys |
| [`UI_ARCHITECTURE.md`](ui_redesign/UI_ARCHITECTURE.md) | Screens, menus, toolbars, scoped windows, right-click actions |
| [`FORMULAS_AND_LINEAGE.md`](ui_redesign/FORMULAS_AND_LINEAGE.md) | Cost formulas, split rollups, formula lineage |
| [`REPORTS.md`](ui_redesign/REPORTS.md) | Weekly/monthly reports, snapshots, revisions |
| [`PERMISSIONS.md`](ui_redesign/PERMISSIONS.md) | Roles, approval, project permissions, conflicts |
| [`SPECIAL_MODULES.md`](ui_redesign/SPECIAL_MODULES.md) | Historical labor, contract ledger and supplier module design |
| [`SOURCE_VERSIONING.md`](ui_redesign/SOURCE_VERSIONING.md) | Source versions, fingerprints, incremental import |
| [`HEADLESS_BROWSER_REFRESH.md`](ui_redesign/HEADLESS_BROWSER_REFRESH.md) | Login vs headless refresh, session fallback |
| [`IMPLEMENTATION_PHASES.md`](ui_redesign/IMPLEMENTATION_PHASES.md) | Phases 0–15 deliverables and acceptance criteria |
| [`FEATURE_MAP.md`](FEATURE_MAP.md) | Primary feature entry points, use-case service ownership and sync rules |
See [§7.6](#76-redesign-phase-map) for the code/test mapping per phase.
## 2. Feature catalogue and feature logic
| Feature | Where it lives | Logic summary |
| --- | --- | --- |
| Data load | `costflow/app/controllers/cloud_authority.py`, `costflow/app/controllers/workbook.py`, `costflow/services/cloud_view_authority.py`, `costflow/services/business_api_read_models.py` | The 2.2.2 client publishes all 14 business views only from an active-session cloud snapshot whose account/org/project/view scope, revision and content hash validate. Organization FLOW first validates a manifest and immediately publishes one matching 200-row revision-bound page, then fills the remaining cursor chain in a background worker with visible row-count progress; Qt still renders only the current surface rather than constructing every row at startup. Each page is persisted in the encrypted verified display cache, and the complete collection is activated only after count, unique row identity, cursor closure, ordering and full canonical content hash all validate. A restart revalidates the small online manifest and reuses matching cached business pages without downloading them again; a partial cache requests only missing pages. Until completion, only losslessly expressible filter/sort requests run against the complete PostgreSQL authority and remain bound to the exact base revision and canonical query hash. Free-text search and value-enumerating filter menus wait for the verified complete cache because localized or derived display cells cannot be proven equivalent to storage-side text; unsupported presentation-only conditions likewise retain the last verified surface with a visible wait state instead of publishing a partial or false-empty result. Once complete, local operations reuse the full verified collection. A single-row SSE change patches only the in-memory target row and affected cached page, advances revision/field/descriptor metadata, verifies the new full content hash, and repaints that row without serializing or rewriting the complete FLOW payload. A valid same-scope SSE invalidation keeps the last verified surface visible but read-only while a complete authoritative reread runs, then replaces it atomically; the event payload itself is never treated as business row data. An explicitly invalid, revoked or expired session, explicitly rejected `session_unknown` re-registration, reconnect validation failure, SSE gap or invalid/incomplete replacement disables editing and follows the fail-closed authority path. GoTrue/session-backend network errors, timeouts and 5xx responses, or a page/SSE transport interruption retain credentials, the failed cursor and same-revision verified pages read-only until recovery; writes remain fail-closed. Local business tables are never consulted. Legacy loaders remain migration/test-only. |
| Read-only source inspection | `business_api/source_data_read.py`, `costflow/services/source_data_read.py`, `costflow/app/controllers/source_data.py`, `costflow/views/source_data_dialog.py`, `costflow/views/parent_full_row_dialog.py` | A source-row action reads the authoritative raw headers/values, canonical fields, provenance, link, recognition result, revision and content hash from PostgreSQL. A project action uses exact `recognized_project_id`, authenticated project scope and revision-bound keyset pages with explicit Speed Lark/Payment Lark/Ramp filters. From any real cloud split leaf, **Open Parent Full Row** reads the immutable source parent plus every current sibling leaf for the same `(source_key, record_key)` and exposes only server-issued typed leaf mutations; aggregate rows cannot synthesize this action. Refresh retains the prior verified bundle read-only until the replacement is atomically validated, and failure stays visible. All paths run through cancellable workers, never read or write a local business table, and fail visibly when authority or permission is unavailable. |
| Cloud desktop authority lifecycle | `costflow/app/controllers/cloud_authority.py`, `costflow/app/main_window.py`, `costflow/app/controllers/workbook.py`, `costflow/db.py` | `CloudAuthorityMixin` owns startup admission, presence/session-loss handling and cloud-runtime generations; `main_window.py` only wires the queued Qt signal and delegates startup. The hidden startup path opens SQLite for local-private state, admits only an active heartbeat-confirmed login that attaches `CloudRuntime`, permanently enables the shared-business SQLite write guard, and starts the first authoritative snapshot before `main()` may show the window. Cloud-mode `ensure_costflow()` never starts legacy business caches or `SyncEngine`. Session loss and window close cancel snapshot, mutation, job and SSE generations, clear all published business UI, and keep local business fallback disabled. Task-owned cloud QThreads remain retained through delivery of their terminal `finished` signal and are released on the following owner-thread event-loop turn, so a queued Qt completion cannot lose its native worker lifetime. |
| Account password and MFA security | `business_api/auth.py`, `business_api/account_security.py`, `business_api/app.py`, `costflow/services/cloud.py`, `costflow/views/account_dialogs.py`, `admin_service/app.py` | Self-service password changes have one authority: `POST /auth/password`. The server re-verifies the current password with GoTrue, enforces the shared strong-password policy and, when the identity has a verified TOTP factor, accepts only a bearer whose authenticated JWT carries `aal2`; it never trusts a client MFA flag. Success preserves unrelated user metadata, clears forced/break-glass state, revokes every other CostFlow session and appends durable auth audit. The desktop performs the TOTP challenge when required, maps stable error codes in the active UI language, and deletes the saved DPAPI password blob after success so the old credential cannot be replayed. Sole-administrator recovery is available only as the local `python -m admin_service.app break-glass-password` operator command: it reads the temporary credential through a hidden prompt, targets one exact existing administrator, forces the next password change/MFA path, revokes sessions and writes request/result audits. There is no public break-glass route and no password is emitted in command arguments, output or audit payloads. |
| Project / vendor / Cost Code recognition | `business_api/project_rollup_jobs.py`, `business_api/flow_leaf_projection.py`, `business_api/vendor_supplier_jobs.py`, `costflow/project_map.py` | Server jobs apply the exact 2.1.27 project-name/address, vendor-name and Cost Code normalization, fuzzy-match, threshold, method/state and user-confirmation priority. Vendor fuzzy matching skips the expensive exact `SequenceMatcher.ratio()` only when both built-in quick ratios prove its existing `0.86` acceptance threshold unreachable, so candidate membership, ordering and outputs remain unchanged. The leaf projection uses opaque compatibility identities for the name/address decision, maps the result back to the stable cloud UUID, then applies the existing signed-contract Cost Code alignment with the same vendor resolver. Mature persisted rows cross worker pipes as fixed-field tuples rather than repeated-key dictionaries, source reads carry the explicit projection fields instead of the redundant raw JSON copy, and their preformatted COPY chunks share the existing bounded buffer without changing row order. Record-scoped imports verify source fingerprints against exactly the requested `(source_key, record_key)` identities rather than the complete source partition. A protected user/manual row and custom manual structure remain byte-stable, while an unprotected sibling in the same partial-manual tree receives the current automatic recognition result instead of inheriting stale recognition. Project mapping/master changes enqueue project resolution, vendor resolution, supplier rollup and project rollup in dependency order. Source-import vendor-resolution jobs use the existing organization-wide stale-repair scope because their coverage invariant is global, while sibling fingerprint, split and rollup jobs retain their exact imported scope; project/vendor-master mutations retain their full or affected authority scope so changed master values are recomputed even when source batch/revision identity is unchanged. Explicitly empty effective scopes cannot publish a new flow revision or trigger a full vendor rebuild, but vendor resolution repairs any independently accumulated stale or missing leaf identities before publishing its uniform revision. Supplier rollups accept only active master projects whose recognition state is `confirmed`, `suggested`, `manual_override` or `user`. Names/addresses are business authority, numbers are display-only, and stable UUIDs remain internal keys. Local resolver code is reference/migration support, not shipping runtime authority. |
| Amount split & classification | `business_api/flow_leaf_projection.py`, `business_api/canonical_cost_facts.py`, `business_api/project_rollup_jobs.py`, `business_api/authority_jobs.py` | Every Speed Lark, Payment Lark and Ramp source row enters the organization Total Flow before project scoping. Recognition and split topology are persisted once in Total Flow; downstream Cost Code, Supplier, Payment, Worker and project rollups consume the same leaf `row_id` through `canonical_flow_cost_facts.v1` and do not rerun project, supplier or Cost Code recognition. Split parents are not published as detail rows. The canonical fact keeps raw source fields immutable, applies the administrator-only amount override as the effective flow amount, and carries the user `include_in_dynamic` and remark overrides with their revisions. Rejected, Recalled and Soft Cost determine only the default `include_in_dynamic=no`; an explicit user yes/no always wins. Changing the administrator flow-total override never rewrites an existing manual split topology or any manual split amount. Server jobs retain the mature 2.2.0 P1 parsing, Decimal rounding and residual-distribution semantics after the frozen 2.1.27 recognition outputs. Formal cross-system money comparisons preserve canonical flow precision until the mature presentation boundary. The desktop never precomputes authoritative splits. |
| Cost rollups & summaries | `business_api/project_rollup_jobs.py`, `business_api/postgres_read_models.py`, `costflow/services/cloud_financial_display.py`, `costflow/app/controllers/cloud_authority.py`, `costflow/services/grid_amounts.py`, `costflow/views/grid_columns.py` | PostgreSQL jobs persist complete immutable project-rollup revisions with a canonical hash. Scoped source/project/split/cost changes recompute only affected projects and copy unchanged projects forward; opening, filtering or sorting a view never triggers a rebuild. A shipping projection worker uses a transaction advisory lock at startup to compare source manifest/batch/row identity and organization-wide output revisions/counts, then enqueue the complete missing fingerprint, flow, vendor, supplier, project and contract dependency chain exactly once. Contract bootstrap uses organization scope, resolves legacy project text in memory and writes all derived rollups without mutating authoritative contract rows. Contract-rollup jobs reuse the 2.2.0 P1 matcher and persist leaf attribution; explicit row overrides remain higher priority. Calculated splits retain the mature 2.2.0 P1 amount, rounding and residual semantics, while the three recognition families remain exact 2.1.27. Shipping compute workers order both global claims and caller-owned exact target sets by the persisted projection dependency contract after readiness/creation time and before UUID tie-breaking, so source fingerprint, leaf, vendor, supplier and project work cannot run in random UUID order. Source-coverage readiness binds each current projection revision and row count; it does not require the latest supplier and project rollups to share an operation because contract, budget, profile and override mutations legitimately refresh the project rollup independently. The formal composite Oracle rebuilds project recognition, leaf rows, vendor resolution, supplier/contract/project rollups and cost-report snapshots in dependency order. Organization flow is delivered as revision-bound keyset pages whose manifest, page cursor, total count, logical identity and full 33-field canonical content hash describe the same authority revision. While the local cache is incomplete, lossless filter/sort operations may use complete PostgreSQL queries, whereas display-text search waits for complete-cache authority; after the cache is complete and verified, all such operations execute locally over the full ordered set. FLOW business footers use canonical amount identities: flow amount is cent-quantized per unique `(source_key, record_key)`, split amount is counted once per authoritative leaf, and parent/group display rows never contribute a second fact. Selection statistics separately sum every selected visible numeric cell literally across columns and parent/child rows, count a merged cell once, and include zero and negative values; budget main and frozen tables use this same selection contract. After session readiness, the desktop atomically publishes one verified revision to the grid, footer, summary, widgets and export. Cost Summary sends only its displayed, editable, scope and authoritative-total fields; per-cost-code financial detail stays in PostgreSQL for the detail views, while the summary and shared financial contract reuse the same verified rollup read and revision. Cached composite revisits explicitly retire any fixed grid summary from the preceding view, and language changes re-render the loaded authoritative state banner from retained snapshot semantics without a network reload or business-value translation. Missing or inconsistent evidence clears the view and never invokes the legacy local presenter. The shared `financial_contract.v1` supplies same-name project metrics at one revision across views and the desktop validates its USD currency and content hash. |
| Interactive grid | `costflow/views/grid.py`, `costflow/views/grid_columns.py`, `costflow/services/grid_clipboard.py`, `costflow/app/controllers/grid_controller.py`, `costflow/app/controllers/navigation.py` | Render rows/matrices, grouped headers, column visibility, copy/paste, sorting. System-owned view titles, subtitles, scope labels, column headings, controls, state messages and authoritative full-result summaries render from the active Chinese/English presentation language; every fourteen-view leaf/group header and export heading resolves a stable `grid.column.*` / `grid.group.*` key. There is no display-text reverse lookup: unknown custom labels and company dictionary text, project names and imported business values remain byte-for-byte authority data and are never translated. Raw revision numbers and content hashes stay available to cache, OCC, SSE and diagnostics but are not shown in normal grid footers, source dialogs or conflict messages. Cloud Project Info create, paste/edit, delete and restore use typed Business API mutations, entity-specific OCC revisions and the server-authoritative recoverable-delete list; delete therefore uses the project-master revision carried by its field mutation descriptor rather than the profile row revision. Successful mutations repaint the current window and converge through SSE in another process, while permission, stale-row, missing-row and transport failures use stable translated messages and retain raw diagnostics only outside the visible UI. Copying a visually merged selection emits matching HTML and plain-text clipboard tables in which each shared value appears only at its merge origin and continuation rows remain blank. Scoped master views such as contract ledger force a grid refresh when the scope changes but the view mode is already active, and contract-ledger async results carry a scope signature so stale rows are discarded instead of repainting the wrong project. |
| Cell editing + undo | `costflow/app/controllers/cloud_authority.py`, `costflow/app/controllers/editing.py`, `costflow/workers/cloud_runtime_worker.py`, `costflow/services/cloud_dropdown_candidates.py` | In the 2.2.2 cloud runtime, an edit immediately shows pending state, then enqueues an idempotent typed mutation off the UI thread with the verified field/row revision. Accepted mutations run serially and are never cancelled by a later edit. Amount receipts patch the affected rows, groups and footer directly; other accepted edits keep the same-scope verified surface visible while the authoritative reread replaces it atomically, so no normal cell edit clears or rebuilds the page. Failures remain visible and restore the verified value; conflicts require an explicit adopt-cloud or retry-from-current-revision choice. Recognition editors resolve project names, supplier names and Cost Codes from the corresponding complete cloud master-data candidate source; display labels never prepend internal IDs, and a verified-empty or unavailable source produces a diagnostic state rather than an unexplained empty menu. Raw Speed/Payment/Ramp fields are read-only at both descriptor and controller boundaries, except that administrators may write the dedicated effective flow-amount override. Legacy undo/local persistence remains outside the configured cloud runtime. |
| Filtering & search | `costflow/app/controllers/filtering.py`, `costflow/filter_terms.py`, `costflow/views/combo_filter.py`, `costflow/views/excel_header_menu.py`, `costflow/services/grid_filter_sort.py` | Multi-term project/source/header filters persisted per OS user in `user_prefs` (including `HeaderFilterSpec` round-trip); shared header sort/filter helpers power the main grid, scoped workbench and pop-out grid. FLOW never evaluates a final filter/search result or enumerates filter values from an incomplete first page. Losslessly representable filter/sort choices are converted to stable source semantics and sent through a revision/query-hash-bound PostgreSQL query. Free-text search, filter-value menus, presentation-only color and complex cross-column conditions retain the verified surface with a visible progress/wait message until the complete cache is available; this preserves exact localized and derived display-cell semantics and prevents false “no matches.” Once complete, filtering and search are local and immediate; hierarchy projection retains matching leaves and their ancestors and recomputes only leaf-owned additive totals. The pinned footer remains visible, and business group/footer calculations exclude duplicated ancestor facts. Selection sums include selected parent and child cells and deduplicate only merged display cells. |
| Lark / Ramp data refresh | `costflow/app/controllers/refresh.py`, `costflow/integrations/lark_refresh.py`, `costflow/integrations/ramp_refresh.py`, `costflow/integrations/ramp_canonical.py`, `costflow/integrations/legacy_lark_ramp_transformer.py`, `business_api/file_imports.py` | Local browser automation may acquire/download Speed Lark, Payment Lark and Ramp source files when it depends on the user machine session; the headless Business API does not import Qt, Playwright or desktop browser credentials. The authoritative import boundary is `POST /imports/files`: the desktop uploads the file, and `business_api` parses, validates, audits, writes cloud `source_transactions`, and queues compute work. Ramp identity v2 requires an explicit `other_ramp` or `construction_ramp` complete-form request, validates that form's identifying cost-code headers while retaining extra columns, and emits separate parent, nine-field fingerprint, canonical-content and versioned ordered raw-row hashes. Parser record keys and occurrence ordinals are explicitly provisional; PostgreSQL reconciliation must allocate the persistent identity. The focused Phase 3 driver ignores machine proxy variables for its strict loopback client, binds the initial project filter before starting the organization-scoped snapshot worker, freezes the second client's scoped projection baseline before constructing the host desktop, and then stops the host's unrelated startup worker; it either reuses the observer's matching in-flight snapshot or starts exactly one scoped baseline request, avoiding competing startup snapshots without weakening the real two-client path. The correctness-only focused baseline, post-job delivery, and final full-organization publication may each wait up to 120 seconds for full Qt publication while each HTTP request retains the configured 30-second limit; this does not relax the separate formal performance gate. It then closes desktops and joins diagnostics before deleting temporary profiles. The independent Speed/Payment collector queue advances at the QThread terminal, after success/failure callbacks emitted inside `run()` can no longer observe the preceding worker as active; guarded queue state prevents duplicate starts. Persisted-run recovery replays durable SSE completion events through the existing Qt listener and never re-executes a job already succeeded for that source batch. No production import path may fall back to local `flow_transactions` writes. |
| Attachment download | `test_text_utils.py`, `test_download_index_record.py`, `test_download_records_dict_eq.py`, `test_refresh_download_surface.py`, `test_source_ingestion.py` | **Partial** - offline tests cover text helpers, download-index recording, grid-record extraction, surfaced failure cause, and batch task construction that lazily resolves missing Speed/Payment links before skipping rows; source attachment-count caps still need a focused regression test and no Playwright controller tests run in CI |
| Authoritative row and contract links | `costflow/services/link_opening.py`, `costflow/app/controllers/download_controller.py`, `costflow/app/controllers/grid_interaction.py`, `costflow/views/grid.py` | Speed Lark, Payment Lark and Ramp row actions dispatch only the normalized link already present in the authoritative cloud projection; a click never reopens a source workbook, scans a database or performs network validation. Invalid links produce an immediate diagnostic. Contract columns expose preview and download from the real grid context menu using only the selected row's verified snapshot metadata. Contract actions match the selected contract exactly, deduplicate by contract id/normalized URL and prompt before opening one of several distinct links. Dynamic Cost exports append an unmerged row-level **Link** column backed by the same authoritative URL and a real Excel hyperlink. |
| AI analysis | `costflow/app/controllers/analysis.py`, `costflow/services/cloud_ai_result_authority.py`, `costflow/workers/cloud_ai_result_worker.py` | The desktop may read a user-selected attachment, but analysis takes flow and Cost Code inputs only from verified cloud snapshots. Pending/discard operations are typed `ai_cost_analysis` mutations; apply sends only the analysis id and authoritative revision to the server-owned `apply_ai_cost_analysis` job, then reloads the verified snapshot. The client never constructs shared split rows or reads/writes the local AI-result DAO in the shipping 2.2.2 runtime. Legacy DAO/SplitEngine paths are migration/test-only. |
| UI language | `costflow/services/i18n.py`, `costflow/i18n_strings.py` | Product-owned controls, headings and cached summaries use explicit Chinese/English keys and owned `retranslate()` paths. Language changes do not refetch or translate business values. Company Cost Code descriptions, project names and imported values remain authoritative. Content translation providers, models, credentials, workers and packaging have been retired. |
| Old private translation resources | `costflow/paths.py`, `costflow/app/controllers/resource_retirement.py`, `costflow/services/retired_translation_resources.py`, `costflow/services/_retirement_windows.py` | Frozen Windows clients retire only shipped hash-bound files at exact former private bundle locations after login. Plans are recorded before deletion; ancestor and target handles deny write/replacement while identity, content and deletion are bound to one object. Unknown, modified, linked or busy content is preserved with visible retry guidance. Cancellation keeps each component marker for restart; shutdown waits for the worker. Source processes and shared Ollama stores are excluded. |
| File imports | `costflow/services/business_api_source_imports.py`, `costflow/services/source_import_contract.py`, `costflow/views/import_help_dialog.py`, `business_api/file_imports.py`, `business_api/ramp_reconciliation.py` | All production imports use `POST /imports/files` with type-specific server parsers and current cloud revision/idempotency binding; stale local state is never a write guard. Preview POSTs are transmitted once and never automatically replayed after a transport or session failure. Ramp preview and confirm use the existing 300-second complete-import budget; real Speed/Payment exports use a 900-second source-operation ceiling because an all-table Speed export can contain about 25,000 rows. The apply claim uses the same 300-second long-operation lease, and its heartbeat retries only transient PostgreSQL transport/pool errors within that deadline; semantic lease loss still fails closed immediately. CPU-bound workbook parsing and archive inspection run outside the API event loop so health, diagnostics and cancellation remain responsive; durable preview completion returns only the compact preview envelope instead of echoing the stored workbook and parsed payload. Both paths return immediately on completion while the desktop displays upload progress, remains visibly busy during server validation/reconciliation and exposes cooperative cancellation. XLSX archive inspection counts worksheet XML rows/cell references even when the producer emits stale `A1` dimension metadata. It allows only inert HTTP/HTTPS hyperlink relationships required by Lark record links; external workbooks, file links and all other external package relationships remain rejected. Ramp always uploads one complete selected form and requires `form_key`, `snapshot_mode=complete_form` and `identity_version=ramp.identity.v2`; PostgreSQL preview/confirm reconciles persistent occurrence, retirement and protected manual state. One confirmation of a complete preview authorizes every listed same-form retirement and manual-overlay impact; there is no second retire-only UI. The active bilingual Data-menu import help documents every shipping import type, both Ramp forms, required Links, preview/confirm and duplicate handling. Contract scope remains part of contract-ledger/Cost-Code processing; external dynamic-cost and standalone Vendor/Contract Scope imports remain retired. |
| Local data foundation | `costflow/db.py`, `costflow/services/business_api_read_cache.py` | Legacy business/mirror tables remain available only to migration, rollback and tests. Once the authoritative runtime is attached, startup skips legacy AutoCache, SplitCache, local Cost Code seeding and `SyncEngine`. Normal 2.2.2 runtime uses only the encrypted account/org/project/view/revision/hash-scoped display cache after online revalidation; no shared-business SQLite table is a read, write, compute or fallback authority. |
| Feature-map registry | `test_feature_map.py` | **Strong** - feature ids, primary entries and symbol paths stay unique and resolvable, so multi-window refactors have one canonical navigation spine |
| Shared field catalog | `costflow/field_catalog.py`, `costflow/views/grid_columns.py` | Define the frozen UI redesign field keys, prefixes, source-column mappings and legacy grid-column bridge so presenters, grids, imports, filters, formulas and reports can share one dictionary. Cloud Flow rows resolve the visible legacy `flow_detail` column through stable `flow_details`, then `desc_details`, only when the server did not already publish the visible key. This display-only aliasing preserves the original raw payload for mutations and header filtering. |
| Legacy master-data migration helpers | `costflow/master_data_sync.py`, `costflow/project_map.py`, `costflow/db.py` | Read-only migration/test support for historical Project/Vendor mirrors and recognition caches. Shipping 2.2.2 imports and recognizes masters in PostgreSQL through server jobs; local `flow_transactions.recognized_*` columns are not read, written or used as fallback authority. |
| Project cost summary / project info redesign services | `business_api/project_rollup_jobs.py`, `business_api/postgres_read_models.py`, `costflow/services/cloud_financial_display.py`, `costflow/app/controllers/cloud_authority.py`, `costflow/views/grid_columns.py` | The 2.2.2 cost-summary runtime is PostgreSQL-authoritative: migration 036 stores immutable complete rollup revisions, the read model verifies row count and content hash, and the cloud controller publishes one complete revision off the UI thread. Footer, current-display text, metric cards and export reuse the same filtered authoritative row collection. Project profile and pending-cost edits remain typed cloud mutations; normal runtime neither reads nor writes the legacy SQLite presenter path. |
| Unified analysis redesign presenters | `business_api/analysis_projections.py`, `business_api/vendor_supplier_jobs.py`, `business_api/widget_projections.py`, `costflow/services/business_api_read_models.py`, `costflow/app/controllers/analysis.py`, `costflow/app/controllers/grid_controller.py` | Server jobs resolve vendor identities and materialize supplier rollups, while the scoped analysis API publishes cost-code, fee-category, supplier and metrics projections. Supplier rollups select a source record when any of its leaves is in scope, include that record's leaves once, and apply the same P1 dynamic-cost predicate as the desktop; the supplier cursor adds the stable group identity after the display sort key so collation ties cannot omit or duplicate rows. Cost-code and fee-category scope includes the displayed parent hierarchy required by the exact P1 view; a standard Cost Code row binds only to its immediate imported parent, so a missing intermediate level stays unbound instead of attaching to a more distant ancestor. These FLOW-driven views do not require a project-rollup row for every readable organization-directory project; their separately attached financial contract remains revision/hash validated. An unmatched non-empty raw Cost Code retains its own scope identity instead of collapsing into the blank/unrecognized bucket. Payment binds its amounts and totals to the persisted P1 per-code financial authority, keeps the dictionary as the only full Cost Code row set, and preserves raw nonstandard codes only in the payment timeline; complete runtime pagination attaches and hashes its revision-bound widget once while the public analysis-page contract remains unchanged. Cost-code and payment runtime responses use view-specific compact wire shapes only after the full server contract is validated; the desktop restores display aliases and rejects missing payment identity/widget facts fail-closed. Metrics consumes that same bound payload through the mature pure building, benchmark and contract-table builders. The desktop loads those projections through the validated encrypted read cache and wires them into the existing analysis grid modes; it does not recompute shared analysis from local flow rows when cloud data is unavailable. Metrics jump-to-project filters retain project type and cost-owner metadata. |
| Report versions and snapshots | `costflow/services/reports.py`, `costflow/views/report_browser.py`, `costflow/app/controllers/analysis.py` | Generate Phase 9 weekly/monthly report versions, immutable revisions and snapshot payloads for global, project, cost-owner and project-type scopes using the local report mirror tables; expose a real PyQt report browser with scoped generation, time-version/revision browsing, formatted snapshot sections, an editable final report surface, Word/PDF export and automatic generation rule settings. |
| Auth, permissions and scoped windows | `business_api/auth.py`, `costflow/services/permission_contract.py`, `costflow/services/cloud_runtime.py`, `costflow/services/scoped_views.py`, `costflow/views/scoped_workbench_dialog.py` | Supabase Auth and PostgreSQL RLS are authoritative. The only assignable roles are `super_admin`, `editor` and `guest`; legacy `admin` and `special_editor` values canonicalize to `super_admin` and `editor`. Every active user can read all non-hidden business data. Project/edit scope limits writes only, not reads; a guest is read-only by default but an explicit per-user rule may grant a normal business operation. The frozen PRODUCT manifest determines action visibility/disablement and server rejection, and every denial is visible rather than a silent no-op. Admin-service mutations require a recent `aal2` token. Scoped windows render only verified cloud snapshots; historical local permission mirrors are migration/test-only. |
| Source acquisition metadata | `costflow/services/source_versioning.py` | Retained only for local acquisition metadata, migration diagnostics and tests. It must not publish authoritative source rows or replace cloud source state; production source imports go through `business_api /imports/files`. |
| Special business modules | `business_api/postgres_repository.py`, `business_api/postgres_read_models.py`, `costflow/views/contract_ledger_dialog.py`, `costflow/views/supplier_maintenance_dialog.py`, `costflow/app/controllers/analysis.py` | Contract-ledger, supplier and labor operations use typed Business API mutations/imports, PostgreSQL revision/audit and verified snapshots. The separate worker roster is retired. Contract-ledger import generates detail lines only when required source facts are present; incomplete facts retain user-owned rows without invented recognition. Add/delete actions use stable UUIDs and surface stale-row/OCC failures. Legacy local audit/sync implementations are not shipping authority. |
| Unified right-click actions | `costflow/services/right_click_actions.py`, `costflow/views/grid_context_menu.py`, `costflow/app/controllers/grid_interaction.py` | Phase 14 selection normalization and shared download/AI/modify-details actions; `grid_context_menu.py` renders the standard PyQt menu layout and `GridInteractionMixin` wires it into the main grid and scoped workbench with multi-cell selection support. Extra view-specific actions explicitly ignore Qt's `checked` argument so no-argument handlers such as contract detail-line deletion run reliably. |
| Plan consistency acceptance | `costflow/services/plan_acceptance.py`, `costflow/views/plan_acceptance_dialog.py`, `costflow/app/controllers/plan_acceptance.py`, `costflow/views/toolbar.py` | Final redesign acceptance workbench: registry of plan/UI_ARCHITECTURE requirements, runtime MainWindow probes classifying each item as UI-operable vs service-only vs missing, filterable PyQt checklist with refresh/copy/open-shortcut, toolbar **计划验收** entry. |
| Legacy auto-cache & recovery | `costflow/services/cache.py` | Migration/test-only snapshot tooling. It cannot restore, publish or compute shared business state in the shipping 2.2.2 runtime. |
| Legacy split-row cache | `costflow/services/split_cache.py` | Migration/test-only `SplitEngine` cache. Shipping runtime call count must be zero. |
| Verified snapshot cache | `costflow/services/cloud_view_authority.py` | Account/org/project/view/revision/hash-scoped display bytes may be retained only after online validation. Session-ready, reconnect, SSE gaps or revision changes require validation; offline or unverified bytes are never displayed. |
| Filter debounce | `costflow/app/controllers/filtering.py` | `FilteringMixin` debounces `_v2_apply_filters` with a 200 ms `QTimer` so rapid filter changes coalesce before grid refresh. |
| View session cache (L3) | — | Removed in the architecture-prep window instead of carrying an unwired stub. Filter debouncing remains separate (see row above). |
| Retired local sync | `test_sync_engine.py`, `test_sync_entity_flow.py`, `test_sync_driver.py`, `test_audit_sync.py`, `test_invariants.py` | Historical test coverage only. Production shipping reachability and runtime counters for `SyncEngine`, `sync_queue`, dead queue and conflict inbox must be zero. |
| Desktop cloud authority runtime | `costflow/services/cloud_runtime.py`, `costflow/workers/cloud_session.py`, `costflow/views/cloud_login_dialog.py`, `costflow/views/cloud_revision_conflict_dialog.py` | Exposes the five shared-business capabilities behind one production HTTP/SSE adapter and one in-memory test adapter. Login publishes identity only after an active heartbeat whose account and organization match the server response; legacy token project ids are edit-scope hints, so an active organization member with an empty edit scope still starts in organization scope and receives the readable project directory from the first verified organization snapshot. Startup opens the non-empty cost-summary view rather than organization FLOW. Same-scope requests in one active generation share the in-flight snapshot worker, and a completed permission snapshot republishes the current verified view locally without restarting business HTTP. Re-selecting the active local Cost Summary reloads its persisted column preferences before repaint, while other local same-view selections remain no-ops. All 14 views require scope-matching `cloud_ui_snapshot.v1` manifests, canonical business hashes and the shared `costflow.view_presentation.v1` contract. That contract defines canonical fields and aliases, required/non-empty/computed/link fields, row-kind identity and one explicit state: `ready`, `verified_empty`, `building`, `incomplete` or `failed`. Only `verified_empty` may publish a genuine empty table; loading shows a visible in-card status banner plus indeterminate progress bar, while verified-empty, incomplete and failed states use the same in-card surface instead of relying on a clipped status-bar hint. Non-terminal or failed states clear stale rows/widgets and expose an actionable reason. Unknown/deleted project scopes, missing project coverage, absent required projection tables, page/footer drift or non-zero FLOW totals with an empty first page fail closed instead of becoming empty success. Authoritative numeric cells retain their raw business values but format display-only amount columns with grouped two-decimal currency numbers and ratio columns as two-decimal percentages according to `GridColumn` metadata. Account-specific preferences carry their own revision and content hash. FLOW publishes a 200-row first page, binds every page and the single PostgreSQL-computed footer to one scope/query/revision/full-content hash, and stores encrypted pages by stable row owner so overlapping queries do not duplicate payloads. Cloud export synchronously binds the requested verified scope and, for FLOW, exhausts the validated continuation pages before writing; it never snapshots a prior view while an asynchronous refresh is still running. Project and incomplete query worksets continue through the existing cursor in the background; incomplete search/filter/sort stays on the PostgreSQL full set, while a count/hash-closed cache runs search/filter/sort/Ctrl+F locally and reopens with manifest/SSE identity traffic only. Footer metadata is signed and delivered by the manifest but excluded from the page payload hash, so adding or refreshing totals cannot force same-revision business-page retransmission. Successful mutations and SSE events update only the target row, affected cached page and footer; stream gaps, session boundaries and unprovable deltas invalidate before publication. Readers accept tagged compressed and legacy raw encrypted rows, canonical-hash-check decoded bytes before reuse, reject an incomplete cached envelope before page assembly, and remove corrupt rows without fallback. A failed cross-view load cannot publish prior rows, and mutations fail closed while the requested view lacks a verified snapshot. Before authenticated HTTP/SSE use, the desktop proactively renews expiring JWTs through the official SDK under one shared rotation lock; the SDK background refresh timer is disabled because heartbeat and request callers own renewal. A server `401 invalid_token` or `token_expired` triggers one same-user renewal and one replay with the original body, scope and idempotency key, even when the desktop clock considers the token current. This applies to Admin heartbeat, Business API calls, complete FLOW streams, SSE (retaining Last-Event-ID) and raw file uploads; ordinary token renewal does not announce a session boundary or invalidate the complete local FLOW cache. Concurrent stale rejections reuse the rotated credentials. A transient refresh outage retains credentials and the verified read-only surface for later recovery. Explicit revocation, rejection of the renewed token, or an invalid refresh credential still fails closed; pinned privileged step-up tokens are never silently replaced by ordinary login credentials. Cost Summary's display-only project selector reads the current verified cloud project catalog, renders project names as business values, and keeps project IDs only as opaque selection identity. Language changes re-render cached system warnings from stable semantics without reloading cloud data. HTTP/SSE sends the mandatory client-version header, re-registers once for an exact `session_unknown`, renews access once for an explicit token rejection, resumes from `Last-Event-ID`, and fails closed on malformed jobs, events, hashes or unknown view keys. The SSE read timeout remains beyond the server's 15-second idle heartbeat. |
| Cloud business API | `business_api/app.py`, `business_api/analysis_projections.py`, `business_api/runtime_snapshots.py`, `business_api/project_rollup_jobs.py`, `business_api/file_imports.py`, `business_api/postgres_repository.py`, `business_api/postgres_pool.py`, `costflow/services/business_api_client.py`, `costflow/services/business_api_read_models.py`, `costflow/services/runtime_presentation.py`, `costflow/services/business_api_source_imports.py`, `costflow/views/cloud_jobs_dialog.py` | Full-cloud service boundary for business writes, read models, diagnostics, compute jobs, reports and file imports. The server image remains headless: presenter output uses the transport-neutral `GridRow` contract without importing or installing PyQt6. Production async database paths share one bounded PostgreSQL pool, and the compose topology runs `business_api.compute_projection_jobs --loop` as a restartable continuous executor over the existing PostgreSQL lease, heartbeat, cancellation, retry and dependency-order contracts; same-operation downstream work cannot be claimed before earlier projection stages succeed. Startup opens the provider and captures the durable organization event cursor before reporting health, while the complete FLOW inventory warms in one background task; FLOW manifest/page/SSE readers await that same task before publishing, so health never waits for a 43,895-row canonical scan and business reads still fail closed on an unverified count/hash/revision. Every runtime view carries the same persisted, scope-bound `financial_contract.v1`; duplicate project identity or cross-view detail/summary/hash drift fails closed. `runtime_presentation.v1` preserves row/source/entity identity, hierarchy, merge/span and footer ownership from provider through Qt/Gate. Payment and Metrics publish native runtime rows; Project Budget and Cost Report publish their distinct widget payloads. The formal comparable surface canonicalizes Project Budget's PostgreSQL JSON aliases without dropping business fields and selects one deterministic Cost Report capture per project while recomputing its mature P1 totals from the bound snapshot facts; volatile run IDs and timestamps cannot create parity differences. Scoped project-rollup jobs copy forward immutable snapshot rows and replace only the affected projects in the current table; an explicit persisted empty record scope copy-forwards the verified complete prior output without a business recompute, while only a legacy unscoped request retains the full-rebuild path. Both paths preserve one global revision, row count and canonical content hash. Their source-token and financial readers materialize the affected-project projection rows before joining source authority, preventing an incremental job from probing every active source row. Runtime materialization is reused only for the exact user/request identity, durable event cursor and resolved organization-membership scope; source-version metadata events advance a verified FLOW inventory's durable cursor without rescanning its business rows, while a changed scope-key set or unprovable business event forces fresh validation. The complete internal FLOW projection may read up to 5,000 rows for runtime materialization while the external `flow_projection` contract remains capped at 200. Derived analysis rows are reused only for one exact org/view/revision/scope identity after metadata validation. Cost-code contract links, flow attribution, AI apply jobs and all `/imports/files` parsers remain PostgreSQL-authoritative. External dynamic-cost, standalone Vendor/Contract Scope and normalized-row `/source/import` surfaces remain retired. |
| Cloud migration readiness/export | `costflow/services/cloud_migration_readiness.py`, `costflow/services/cloud_migration_export.py`, `costflow/services/cloud_migration_compare.py`, `costflow/services/cloud_migration_bundle_verify.py`, `costflow/services/cloud_migration_cutover_evidence.py`, `costflow/services/cloud_migration_cutover_packet.py`, `scripts/cloud_migration_readiness.py`, `scripts/cloud_migration_export_bundle.py`, `scripts/cloud_migration_compare_bundles.py`, `scripts/cloud_migration_verify_bundle.py`, `scripts/cloud_migration_cutover_evidence.py`, `scripts/cloud_migration_cutover_packet.py` | Read-only local SQLite migration tooling for the full-cloud cutover. Readiness classifies tables, blockers, duplicates, orphans, pending sync and conflicts, and now also summarizes blocker tables by severity plus the specific tables still carrying pending sync or unresolved conflicts for cutover triage. Export writes a manifest plus per-table JSONL files only for exportable cloud/user-data classes, skipping local-only caches such as translation/download state; the manifest now also records whether the bundle is the main-machine `inventory` bundle or a `comparison` bundle, the operator-provided machine label, and the embedded readiness summary needed for first-release cutover review. A bundle-verification tool now checks that every table file referenced by a manifest exists and still matches the manifest row count and SHA-256 digest. A separate compare tool now diff-checks the authority inventory manifest against a comparison manifest and emits JSON/Markdown table-diff reports for manual cutover review before import. A cutover-evidence wrapper now consumes the readiness JSON plus the authority/comparison manifests, runs bundle verification, and emits one JSON/Markdown verdict artifact that flags blocking readiness issues, broken bundle artifacts, required manual comparison review, and whether the current evidence set is actually ready for cutover. A final cutover-packet tool then combines that verdict with operator-recorded backup and release references so one JSON/Markdown artifact can prove both go/no-go status and rollback anchors for the exact release attempt. |
| 2.2.2 authority-cutover plan | `costflow/services/full_cloud_cutover.py`, `costflow/services/full_cloud_cutover_apply.py`, `costflow/services/postgres_cutover_target.py`, `scripts/phase9_full_cloud_cutover_plan.py`, `scripts/phase9_full_cloud_cutover_apply.py`, `scripts/phase9_full_cloud_cutover_rollback.py`, `config/full_cloud_cutover_policy_v1.json` | Builds the fail-closed, SHA-256-bound plan and streaming JSONL bundle for the one-time local-to-PostgreSQL authority cutover. Every live SQLite table needs an explicit durable/history/cache/runtime/derived/sync-control disposition; a non-empty WAL, an unknown table, unresolved sync/conflict control row without the approved source-authority discard decision, ambiguous target mapping, invalid history timestamp or protected platform-table tombstone prevents target authorization. The policy records that retired sync/conflict rows are control state superseded only after this computer's durable facts are captured; it does not upload those rows as business data. Source and canonical policy hashes bind the manifest; each exported count/hash must equal the plan, a verifier rechecks all JSONL paths/content, and the source hash/WAL boundary is checked again before publishing the bundle directory. Before target I/O, the apply planner binds every source column to an introspected target column, requires a complete primary key and reversible tombstone columns, requires an explicit authoritative organization identity, and rejects any skipped field. The PostgreSQL adapter COPY-stages one table at a time, journals before and applied row SHA-256 hashes, applies scoped upserts/tombstones, and can commit only after persisted row-set hash plus source-active count match. A committed rollback first proves every target row still equals its applied hash, then restores the before-images in reverse journal order and verifies each restored hash; any intervening mutation fails closed. Runtime reads from the quarantined source are forbidden; deletion remains gated on cloud parity plus the 30-day quarantine period. |
| Retired local data rescue | `costflow/services/local_rescue_service.py`, `costflow/views/local_rescue_dialog.py` | Historical migration/test surface; unreachable from the shipping UI and never re-enqueues shared data. |
| Retired local save | `costflow/services/local_save.py` | Historical workbook helper; production edits use typed cloud mutations only. |
| Auto update / Velopack | `CostFlow.py`, `costflow/services/update_checker.py`, `costflow/services/velopack_bridge.py`, `costflow/app/main_window.py` | Checks software versions against the remote Velopack feed, downloads full/delta packages, and applies them through `Update.exe`. Velopack lifecycle hook arguments exit in `CostFlow.py` before app bootstrap; manual and forced update apply paths stop presence, sync, caches, timers and background workers before spawning Velopack apply so old processes do not keep package files locked and prompt for the same software version again. Normal window close reuses the same bounded worker-stop discipline for download/import/refresh/grid-build QThreads before WAL checkpoint, preventing `QThread: Destroyed while thread is still running` exits. A blocked import receives only a non-blocking cancellation request on the Qt thread; server preview cleanup stays on its worker, queued terminal signals cannot reopen a modal dialog, and a cancelled multi-file batch cannot start the next worker while close retries remain pending. Installs under `Program Files` or other non-user-writable roots launch `Update.exe apply` through UAC elevation and pass the downloaded package path directly instead of first copying into protected `packages/`. |
| Crash guard | `costflow/services/error_guard.py` | Global excepthook + per-thread guard logging to `data/logs`. |
| UI/data redesign contract | `docs/ui_redesign/` | Frozen design documents for the next CostFlow interface, Supabase data model, formulas, permissions, source versioning and rollout phases. |

Flow-leaf projection performance uses deterministic persistent single-worker
lanes with balanced continuous source buffers; workers publish real progress and
observe cancellation at bounded source intervals. Automatic projection runs
before reusable manual projection while the original leaf-row delete proceeds in
parallel; both phases stream through the same persistence queue in canonical
automatic-then-manual COPY order and bytes. Exactly one publisher emits compute
progress or same-current heartbeats at a time. Production job evidence requires
numeric progress checkpoints no more than 500 ms apart and stable `cancelled`
readback within 1,000 ms of the cancellation request. Cancellation cooperatively
drains submitted work for at most 500 ms, then hard-terminates and joins the exact
owned workers if needed. A successful hard termination preserves the primary
cancellation so the outer job transaction rolls back and finalizes `cancelled`;
only a real termination failure overrides it, and no partial COPY output is published.

Phase 9A production cloud-client note: when the desktop is running with the
business API read-model flag enabled, the user-facing shell no longer wires the
legacy local sync conflict inbox, sync-failed queue, local data rescue, local
data restore/reconcile actions, or the pause-recompute escape controls. The old
pause-recompute state, menu action and refresh short-circuit path are removed
from the normal client code instead of only being hidden. The remaining legacy
local paths are limited to lower-level migration, rollback, or test utilities;
they are not part of the normal cloud client surface.
Phase 9A desktop-startup note: `main()` keeps the business window hidden until
`_run_startup_login_gate()` has completed DB-only bootstrap, active login/runtime
attachment, permanent SQLite shared-business write protection and dispatch of
the first authoritative view request. A failure at any synchronous step exits
before `window.show()`. Heartbeat loss and normal window close share the same
authority cleanup, which invalidates every cloud worker generation and clears
all business publications without re-enabling a local fallback.
The 2.2.2 UI authority composition is explicit and fail-closed. Startup passes
the server-authoritative account, organization and selected project scope to
`MainWindow._v2_configure_cloud_runtime()`; organization-wide views use the
literal `__org__`, while Project Budget remains empty and read-only until the
user selects an authorized project. The client never substitutes a local
organization or chooses a project by list position. All fourteen `ViewMode`
entries share one generation-guarded runtime boundary: view switching cancels
stale publication, verified rows publish atomically, and local presenter/DAO
gathering is unreachable while cloud authority is active.
After publication, one cancellable scope listener resumes from the snapshot's
event sequence. Qt receives only a generation-bound invalidation and reloads a
fresh verified snapshot; it never renders event payloads. Scope, project,
session and close transitions cancel the former listener. Mutations are queued
exactly once and durable jobs allow one visible active job per scope; stopping a
local poller never marks the server job cancelled. Composite payload rejection
clears all retained rows, widgets and action descriptors so an older revision
cannot remain readable behind an empty view.
Synchronous desktop Business API calls and all live-staging HTTP,
authentication and SSE samples use the configured timeout as a hard wall-clock
deadline. The deadline does not renew when an HTTPS CONNECT tunnel or origin
keeps producing small chunks; timeout returns a diagnosable error to the caller,
closes the response
or HTTPX client through a separately bounded best-effort close, and never falls
back to local business data. The staging sampler fsyncs secret-free monotonic
phase markers through client construction, jobs, desktop construction,
authentication and cleanup; cleanup cancels queued executor work without joining
a blocked network task. Its offscreen teardown accepts only the harness-owned
close confirmation and records separate desktop, Qt, executor and HTTP-client
close boundaries; the product's normal user close confirmation is unchanged.
The measured login sends the same committed client-version header as the desktop,
so the server's minimum-client gate remains part of the live acceptance path. TLS
hostname verification, active-session enforcement and the measured CONNECT
profile remain unchanged. The live filter probe follows current row order to use
the first non-empty value for its configured column and fails closed only when
the entire published view has no usable sample.
AI cost analysis follows the same authority boundary. Single and batch results
become typed cloud mutations, the summary is populated from the verified
internal `ai_cost_analysis` snapshot, and apply delegates the split rebuild to
the server job. Project and Cost Code picklists come from verified snapshots;
`AICostAnalysisDAO`, local record reload, SQLite Cost Code data, `SplitEngine`
and local split-row replacement are unreachable in the configured cloud mode.
Phase 9A cloud diagnostics note: production clients upload redacted structured
diagnostic events instead of raw local log files. The business API records
server-side `/auth/login` success/failure/lockout events, authenticated desktop
clients upload API request metadata, login-success, exception and performance
events with machine id, app version and operation/diagnostic ids, and failed
uploads are kept in a short-term local JSONL queue. Admin users can query
`GET /diagnostics/client-events`; ordinary users cannot. Passwords, tokens,
service keys, DSNs, PFX material and full local paths are redacted before
upload. Emitting the user-visible terminal business status does not wait for
diagnostic I/O. Ordinary spool append is O(1); bounded compaction/pruning runs
only when the configured queue capacity is reached, so a diagnostic backlog
cannot stall Qt authority workers.
Phase 9A PostgreSQL runtime contract note: the `costflow_business` runtime role
can select, insert and update the typed mutation, compute-job, flow-output,
diagnostics and durable-history relations needed by the API and workers, but
cannot create schema objects or directly delete those rows. Migration/admin
identities remain separate for schema setup, migration metadata and cleanup;
diagnostic pruning runs through its security-definer function rather than a
runtime DELETE grant.
The active-session boundary grants that role only `SELECT` on
`cloud_sessions(session_id, user_id, revoked_at, login_at)` and `UPDATE` on
`revoked_at`, with role-scoped RLS policies. Typed project/vendor master
creation and soft deletion use explicit role-scoped INSERT/UPDATE RLS policies;
neither path grants runtime DELETE. Migration 032 also closes the measured
typed-mutation ACL gaps for budget rows, contracts and contract lines, contract
row overrides, Cost Codes, off-process costs and workers. Direct DELETE remains
revoked there except for the three budget tables used by the explicit
project-budget permanent-delete operation and the two authoritative job row
tables whose refresh handlers replace only their scoped fingerprint or
contract-rollup output before inserting the next revision. Their append-only
output ledgers remain non-deletable by the runtime role.
Migration 037 gives each off-process parent a stable UUID and adds the
RLS-protected `cloud_off_process_payments` child relation. Runtime mutations can
insert, update or soft-delete only project-authorized payments. The parent
shape migration fails closed when any active or deleted legacy parent exists,
until the batch preflight provides explicit count and batch evidence.
Migration 042 adds Ramp identity v2 to `source_transactions` and import
receipts: form provenance, identity version, receipt-Link parent hash,
nine-field canonical fingerprint, persistent occurrence ordinal, separate raw
and canonical-content hashes, retirement reason, form/file/multiset hashes,
business-changed flag and receipt status. Its unique/index contracts support
complete-form reconciliation without deleting manual overlay history.
For the 2.2.2 cutover this existing runtime identity remains `LOGIN`; the
application-restore gate proves it is simultaneously `NOSUPERUSER`,
`NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION` and `NOBYPASSRLS`, together with
its exact RLS, object-permission and dynamically enumerated complete CostFlow
business-relation count/content-hash contracts through migration 043.
The shipping permission contract has exactly three assignable roles:
`super_admin`, `editor` and `guest`. Legacy stored values `admin` and
`special_editor` canonicalize to `super_admin` and `editor`; they are not
separate assignable roles. Every active user reads all non-hidden business
data. Project and operation scope restrict editing only. Guests are read-only
by default, but an explicit per-user rule may grant a normal business
operation. The server and frozen PRODUCT manifest remain authoritative for
allow/deny behavior, and a rejection must always surface a reason.
Splitting it into a separate LOGIN service identity plus a
`costflow_business NOLOGIN` group role belongs to the deferred full-platform DR
exercise and is not performed during this release.
Authoritative PostgreSQL mutation snapshots normalize database time, decimal and
UUID scalars before they are written to JSONB audit history, so the committed
audit row remains replayable across typed project/profile and master writes.
Phase 9A write-contract note: business API mutation commits, file imports and report-snapshot creation now require an actor session and an idempotency key. Mutation commits carry guarded revisions; source file imports use the authorization-first `/imports/files` router plus server-side import revision checks for source replacement; report snapshots are append-only, so their retry contract is duplicate prevention rather than stale-overwrite prevention. File-import retries retain the raw-file hash for audit while comparing a canonical server-parsed import fingerprint and the full request metadata, so semantically identical workbook re-serializations replay safely but changed import content or request identifiers remain conflicts. `BusinessApiClient` sends `X-CostFlow-Actor-Session-Id` and `Idempotency-Key` for `/mutations`, `/imports/files` and `/reports/generate-snapshot`, and the API stores the cleaned actor/idempotency values before repository execution. Release-sanity verifies the mounted router, its authorization-before-stream boundary, and the persisted server-side compute-projection registry rather than retired desktop worker names.

Compute-job receipt evidence owns an advisory worker gate and claims only its
exact target jobs, so a concurrently running shipping worker cannot consume a
fault probe. The runner first performs one read-only eligibility check for the
complete requested set, then claims each exact `job_id` only immediately before
executing it; it never pre-leases the full serial set and never falls back to a
global claim. A claim race therefore produces an incomplete RED receipt while
the remaining exact ids are still observed. Source-fingerprint outputs use
`job_id` identity and a
`(source_key, output_revision)` uniqueness boundary, allowing independent
source projections to advance from the same revision without collision.
The full-cloud authority terminal consumes that exact ten-job receipt matrix,
including lease, retry, dead-letter, audit and output-revision proof, rather
than synthesizing unresolved job results from success-only polling.
Its evidence-runner CLI accepts `--job-timeout-seconds`, defaults that watchdog
to 120 seconds, and forwards an explicit override through the complete terminal
path to the ten-job collector without changing the 11-import, 67-mutation,
10-job or 14-view evidence cardinalities. Focused runner coverage proves both
the default and an explicit 300-second formal-run override; this evidence
watchdog does not change production job semantics or Phase 7 performance
thresholds.

Phase 8 Candidate execution derives qualification only from the exact current-H
operation/N/A manifest, runs its real UI against one task-owned clone, and
requires ordered driver, API, listener, clone and release-baseline cleanup
before accepting the lifecycle receipt. FULL-CLOUD queue recovery validates the
complete status partition and treats only a durable terminal-count increase as
progress; a timed-out transport call cannot extend the 120-second business
budget or make missing/deleted queue rows look GREEN. The staging task sampler
uses a dedicated one-worker execution boundary for its exact `job_id`, then
fans in cancellation and the worker receipt before returning.

CostFlow 2.2.2 server authority adds a complete `cloud_ui_snapshot.v1`
runtime boundary for all 14 desktop views, including `__org__` snapshots that
retain exact project identity in project-budget rows and widget payloads.
Provider keyset pages and their HTTP envelopes retain one unchanged projection
revision across the complete cursor chain, are hashed only after completion, and publish entity identity, editable
fields, typed mutation descriptors, row actions and cloud preferences.
Every provider page is normalized through the single
`runtime_presentation.v1` contract before merge and again before Qt
publication. FLOW's leaf-only rows retain `parent_row_id` as source lineage for
split editing, while `parent_row_key` is empty because source parents are not
visible rows. The source parent remains part of the canonical content hash.
FLOW hashing uses the provider's complete `flow_cost_code_display` when present,
so compound source codes retain PostgreSQL's token-by-token display identity
without a second concatenation of the description list.
Duplicate or drifting row identity, cursor overlap, orphaned or
cyclic hierarchy, invalid merge/span ownership and malformed footer-own facts
fail closed; the Cost Code surface retains its complete 38-field display
contract instead of reducing rows to generic markers. Derived analysis pages
are cached only by exact organization, view, projection revision and authorized
scope hash. Revision metadata is re-read for every page, while the bounded
provider-owned row cache avoids repeating the expensive full-scope query within
the same verified revision and is discarded when any key changes.
An integer preference revision of zero is the authoritative empty-preference
state; missing, blank or malformed revisions still fail before publication.
Contract-ledger contract and detail rows publish their editable `led_*` display
keys, including award status, from the same canonical PostgreSQL values used by
their typed mutations,
so desktop authority validation never has to infer or locally rebuild them.
The Cost Code dictionary, project information, supplier and off-process cost
views project their editable display keys from the exact canonical PostgreSQL
values used by typed mutations. Supplier names, scopes, multi-code defaults,
aliases and retirement conflicts have one master identity shared by organization
and project views. Worker roster UI, imports, mutations and runtime recognition
have been retired; migration 056 retains original rows as a read-only archive and
merges active people into suppliers once. Historical audit labels remain readable.
See [supplier unification](supplier-unification/implementation.md) for migration,
explicit recoding, paste, independent windows and cost-summary detail behavior.

Project Cost Code financial facts use the organization/project-scoped
`costflow.project_cost_code_financial_fact.v16` override contract. Automatic
incurred remains separate from the explicit `incurred_manual` lock. Only L1/L2
pending cells are editable sticky locks; L3 pending/overrun/surplus are blank,
and historical L3 pending locks remain stored but inactive. An L2 delta
propagates only through an unlocked L1,
clearing a pending cell persists an explicit zero lock (rendered blank), and no
parent edit is allocated downward. A locked L1/L2 whose value differs from its
remaining non-zero active direct-child pending total is visibly warned without
blocking the write; all-zero children suppress that warning. Overrun/surplus are the positive and negative parts of each level's own
dynamic-minus-budget net difference. Financial cells span their subject group;
additive pending/variance footer ownership remains L1-only. L1/L2 show their
own scope variances; overlapping levels are never added together. Source budget
summaries and entered parent/child amounts, including zero, remain authoritative.
Missing scopes may derive a display from nearest entered descendants; separate
non-overlapping own contributions do not replace these source displays or the
project total. Quantity/price cells cannot authorize adding uncoded breakdowns
to an entered anchor a second time. See `FORECAST_LEVELS.md` and
`BUDGET_SOURCE_AUTHORITY.md` for the current rules and historical boundaries.
Fee Category keeps only directly classifiable, non-overlapping own budget and
own incurred facts. Its header, detail and footer leave pending, dynamic,
overrun and surplus blank because the Cost Code hierarchy provides no
authoritative category allocation; blank means unavailable here, not a numeric
zero lock. Cost-report fee-category tables and charts likewise compare budget
with incurred, and mark category pending/dynamic/variance unavailable; project
totals and Cost Code L1 dynamic reporting remain authoritative. No synthetic
unallocated category is created.
The off-process paid amount is read-only in the grid and is derived from active
authoritative child payments. Double-clicking that paid cell, or choosing its
context-menu action, opens the bilingual child-payment dialog; add, edit and
delete actions use typed cloud mutations and refresh the authoritative view,
with no SQLite shared-business write or local paid-total fallback.
Server flow-leaf projection also gives an exact active project master name or
number match precedence over an ambiguous token-only split result, keeping the
leaf scope aligned with the authoritative flow detail projection.
Payment, metrics, project-budget and cost-report views additionally receive
explicit server-built widget payloads. Payment and metrics also publish and
validate their own canonical runtime rows; BUSINESS evidence binds both rows
and widgets and may never substitute a shared `cost_summary` record even when
their aggregate totals happen to agree. Metrics benchmark choices and contract
remarks are shared typed PostgreSQL writes, while cost-report capture is a
persisted server job. A successful non-AI projection job appends its
`projection_job_completed` event in the same guarded completion transaction,
using a deterministic immutable event id. An exact replay only verifies every
deterministic field and does not notify again; a conflicting replay fails
closed. Cancelled, failed, lease-lost and no-op projection work emits no
completion event. Source/vendor/global projections publish at organization
scope, while project-only projections publish only the affected project
scopes. Runtime manifest and snapshot endpoints capture their event cursor
before reading the payload, so a concurrent completion is replayed rather than
silently skipped. The desktop SSE envelope retains the server's actual event
id, scope key, content hash, audit/operation/diagnostics ids, entity metadata,
revision scope and actor fields. Phase 3 recomputes the canonical payload,
content hash and deterministic id and requires all five Ramp projection events
to carry the actual `__org__` scope; request scope or caller-filled metadata
cannot satisfy that receipt. Durable change events use SSE replay plus
`LISTEN/NOTIFY`; an
organization subscription combines `__org__` events with only the caller's
authorized project events. Mutation-backed events expose the persisted
`client_mutation_id` through one indexed audit join, while non-mutation events
retain an explicit empty value, so clients can correlate an exact write without
accepting an adjacent event. PostgreSQL notification waits use bounded native
`notifies(timeout=..., stop_after=1)` intervals, and cancellation finishes the
active interval, stops before the original heartbeat timeout, and then returns
the shared pool lease, so a closed SSE client cannot hand an `ACTIVE`
connection to the next mutation or retain scarce pool capacity. Sessions retain
token validation and explicit revocation, without an absolute login-age timeout,
and every async database component shares one bounded PostgreSQL pool with
pool-wait metrics. Full flow-leaf rebuilds partition the stable source order
  across at most four spawn-isolated compute processes and retain the established
  recognition oracle. Each stable logical lane is split into bounded tasks with at
  most one shard per lane in flight. After the scoped delete succeeds, deterministic
  part-major shard results feed one PostgreSQL `COPY` while later shards continue to
  compute; the enclosing transaction still publishes only the complete leaf set and
  rolls back every partial COPY on failure. A bounded persistent pool is reused only
  for the same worker count. Workers return compact preformatted COPY chunks, and a
  failed shard cancels the remaining pipeline. Small scoped jobs remain
inline so ordinary edits do not pay process-startup cost. The staging
performance collector runs the real rebuild in an exact 4-core/4-GiB cgroup,
uses one warm-up plus three measured runs for both 30,685 active sources
(`speed_lark=24,295`, `payment_lark=2,770`, `ramp=3,620`) and a
distribution-preserving independent-key 2x set. The existing split inventory is
derived from that exact runtime snapshot and bound by count plus SHA-256 instead
of carrying the superseded 43,315-row value forward as a release fact. The
collector fails closed on an incomplete binding, absolute hard limits, the exact
unrounded median ratio, or any full-field difference from the same-H
unoptimized recognition oracle. The
collector and its tracked credential-sanitization dependency are copied into
the Business API image so formal measurements execute self-contained immutable
image bytes without a host source bind; only the evidence output directory is
mounted. Build-time commit/tree/archive labels must match the
requested evidence binding, mountinfo must prove the image source root is not
covered, planner statistics are refreshed after constructing the independent-key
2x set, and every one of the three measured count/hash results must match the
oracle rather than only the first sample.
Source-transaction
manifests and rows come from one
repeatable-read snapshot, reject the retired nonzero offset, and publish only
revision-bound keyset cursors. The `apply_ai_cost_analysis` job accepts only an
analysis id and expected revision, derives authorization from the authenticated
user context, locks the analysis, rebuilds the authoritative split hierarchy
and projections on the server, and emits one durable event for each affected
project. The operator cutover journal is not a runtime API: it records both the
before-image hash and the applied-row hash so a committed rollback fails closed
if a later writer changed the row.

The 2.2.2 SQL remains a backward-compatible increment over the approved
production business-schema baseline. Migration 031 creates only the measured
missing authority targets: source metadata, knowledge/reconciliation/AI
analysis, source version/import history, report definition/revision/snapshots,
and labor rules/entries. It also adds organization scope and tombstones to the
source/import/split bridges and backfills source snapshot manifests. API startup
then machine-checks the exact 25-table
authority baseline contract instead of assuming that an accidentally present
or similarly named table is sufficient. The conditional real-Postgres cutover
test expands the server-contained 66-policy contract into a 39/39 PK,
required-column and tombstone-capability matrix. Release validation restores the
exact production dump into an isolated database, accounts for each of its 43
`TABLE DATA public` entries, applies all candidate migrations, and runs focused
runtime-role tests without connecting to production. Vanilla PostgreSQL without
the approved baseline is expected to fail this precondition rather than receive
invented reduced tables. Change-event and diagnostic retention is 180 days and
runs once daily through the resource-bounded compose worker.

The application-level restore hard gate uses
`scripts/phase9_local_dump_restore.py`. Its default plan mode hashes an
explicitly supplied local `pg_dump`, binds the exact source commit/tree/archive,
and requires an exact `repository@sha256:<digest>` image reference without
calling Docker. `--apply` first verifies that the local image ID is immutable
and that the requested RepoDigest is present, then starts one uniquely labelled
disposable container on a dynamically allocated `127.0.0.1` port. Owner and ACL
restoration remain enabled unless the operator explicitly passes `--no-owner`
and/or `--no-acl`. When an exact dump TOC names platform object owners that the
pinned image does not initialize, repeatable `--ensure-nologin-owner-role`
arguments create or converge only those named roles to `NOLOGIN`,
`NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION` and
`NOBYPASSRLS` before restore. These isolated owner/ACL placeholders neither
grant platform capability nor alter the separate `costflow_business LOGIN`
runtime-role contract. A schema-filtered restore may explicitly repeat
`--ensure-restore-schema` for a missing selected schema such as `auth`; after
creating the disposable target database, the runner creates only that validated
identifier with `supabase_admin` ownership and verifies its `pg_namespace`
owner before `pg_restore`. It does not infer or initialize other platform
schemas. The native verifier argument array must publish the same
immutable `costflow.application_restore_gate.v1` bytes that it writes to disk;
before either restore child can connect, that gate re-hashes the formal BUSINESS
scenario, GREEN Gate and producer inputs through the shared release-binding
validator. Its own evidence carries the exact eleven-field release identity,
BUSINESS descriptors and host-validation receipt; a later promotion manifest
cannot add a missing binding on its behalf, and both child restore artifacts are
re-hashed before the release consumes the gate. The gate also binds the
independently captured expected authority, every CostFlow business/history/
projection relation present in the bound schema, CostFlow role/RLS/permission
and account UUID/MFA hashes, migration ledger through 043, and rollback/reapply
state hashes. No frozen table count may exclude a later application relation.
Expected-authority capture remains DSN-based by default; its explicit
`ssh_admin` mode validates the Phase 9 SSH host/port/user/key inputs, then keeps
one `REPEATABLE READ READ ONLY` session through fixed
`sudo -n docker exec -i supabase-db psql --username=postgres
--dbname=postgres` argv. It never reads `POSTGRES_PASSWORD`, invokes a local
shell, prints raw rows/account identifiers/policy text, or persists remote
stderr; framed CSV stays in process and failures expose only a sanitized code
or SQLSTATE category. The bounded 64 MiB CSV field ceiling accommodates the
measured production authority rows without removing a memory safety limit. The runner
passes the temporary DSN/password only through its environment and records only
artifact sizes/hashes. It never lists or inspects unrelated containers and
removes only the exact container ID whose generated name, image ID, run label
and dump-hash label all match this run. Identity mismatch therefore fails
closed without targeting staging or production. Full Supabase platform
bare-metal reconstruction is a separate post-release DR exercise and does not
replace or weaken this release hard gate.

The disposable verifier connects as the validated restore executor
`supabase_admin`, rather than assuming that the platform `postgres` role can
initialize the application migration ledger. Migration failures retain only a
sanitized migration basename/version, SQLSTATE class and operation category in
child evidence; SQL text, DSNs and credentials are never persisted.

The production deploy entry likewise executes its 042–044 migration transaction
as the existing `supabase_admin` role: Supabase's `postgres` role is not a
superuser and cannot alter `supabase_admin`-owned projection tables. This does
not change application DSNs, table ownership, or role grants; ledger and schema
readback continue under `postgres`. Release rehearsal must exercise the deploy
command's selected role, not only the same SQL through an administrator DSN.

The committed `tests/fixtures/phase9_nonproduction_authority/` baseline is the deterministic non-production parity fixture: existing bundle verification, comparison and authority-audit tools validate its five authority layers. JSON/JSONL fixture hashes use canonical LF-normalized bytes so a Git LF/CRLF checkout has one identity, while SQLite remains raw-binary hashed. `phase9_durable_delta.py --baseline-manifest` binds its SQLite source, necessary-conflict input and target to frozen SHA-256 values before any target connection is opened; it is not a substitute for actual production counts or migration evidence.
imports and report-snapshot creation now require an actor session and an
idempotency key. Mutation and source-import writes also carry `base_revision`;
report snapshots are append-only, so their retry contract is duplicate
prevention rather than stale-overwrite prevention. `BusinessApiClient` sends
`X-CostFlow-Actor-Session-Id` and `Idempotency-Key` for `/mutations`,
Postgres repositories return the original audit/revision, source-batch or report
snapshot response for duplicate idempotency keys instead of incrementing
revisions, enqueuing compute jobs again or creating duplicate reports. Mutation
and import responses preserve each persisted compute job's live queue,
lease, running or terminal status when an idempotent replay races the worker.
Migration 033 makes compute-job cancellation and progress durable. Authorized
owners (or admins within the same scope) can cancel queued work atomically or
request cancellation of leased/running work through `POST /jobs/{job_id}/cancel`.
The worker observes active cancellation on a separate control connection every
250 ms, persists real handler stages and counters, rolls back uncommitted domain
output at the next safe checkpoint, and cannot publish a stale output revision
after cancellation. The same small `job_control.checkpoint_job` boundary is used
by sequential and bounded-parallel projection implementations.
After an ordinary native import, an administrator with a current session and import permission
can request split compensation through `POST /jobs` for a subset of the original records.
The request binds the completed split job, its output revision, and the exact source records.
A retry uses the same idempotency key. Scheduled SFH work resumes through its original
authorized run. Import timeouts are resolved through the original import receipt.
Migration 034 adds a partial composite index over immutable leaf projection rows
for the real project-scoped flow, metrics, payment and cost-summary read path.
The query-plan collector chooses one deterministic, populated project scope (the
largest real project by leaf count) instead of treating a 250-project majority of
the table as a selective UI request; production acceptance still requires
`EXPLAIN (ANALYZE, BUFFERS)` to use the migration 034 index rather than merely
shrinking the sample below the full-scan threshold. Cost-summary helper queries
push the requested project IDs into PostgreSQL instead of filtering an
organization-wide aggregate in Python.
Migration 035 records revision-fenced Cost Code dictionary projection scans.
Dictionary changes enqueue one background scan bound to the Cost Code, project
master/mapping and recognition-rule identities. The scan reuses the existing
SplitEngine and publishes only records whose canonical leaf projection changed;
it locks only those changed source rows for the final revision check, so a newer
source or authority revision supersedes stale work instead of being overwritten.
Startup, login, navigation, sorting and filtering never enqueue this scan.
Migration 036 records immutable project-rollup snapshot rows and a manifest
row count/content hash. Every output covers the complete authorized project set
at one revision; scoped jobs recompute only impacted projects, copy unchanged
projects forward and advance the current pointer only after the complete
snapshot is durable. A stale worker cannot publish over a newer revision.
Existing Postgres databases are upgraded by
`business_api/sql/010_business_mutation_write_contract.sql` and
`business_api/sql/011_report_snapshot_write_contract.sql`.
## 3. High-level architecture
```mermaid
flowchart TD
  launcher["CostFlow.py / python -m costflow"] --> bootstrap["costflow.app.bootstrap.install_requirements"]
  bootstrap --> mw["costflow.app.main_window.MainWindow"]
  mw --> mixins["controller mixins (costflow/app/controllers)"]
  mixins --> runtime["CloudRuntime (HTTP/SSE)"]
  runtime --> api["Business API + worker"]
  api --> pg[("PostgreSQL shared authority")]
  mixins --> workers["QThread wrappers (snapshot / mutation / job / acquisition)"]
  mixins --> integrations["Playwright source acquisition / file upload"]
  mixins --> views["views (grid, dialogs, presenter)"]
  mixins --> private["Allowlisted device-private state"]
  api --> jobs["Recognition / split / attribution / financial jobs"]
  jobs --> pg
```
`MainWindow` is a thin shell: it owns Qt widgets and wiring, but its behavior is
composed from single-responsibility **controller mixins**. Shared parsing,
recognition, splitting, attribution and rollups execute behind the Business API
and persist in PostgreSQL. Pure logic remains Qt-free and testable; the desktop
contains snapshot validation, presentation and user-operation orchestration.
Financial ledger file parsing and comparison are a deliberate local exception:
they use verified display data and private drafts until explicit accounting.

### Cloud/client repair contracts

Current FLOW clients request a complete snapshot through the existing runtime
endpoint. The server reads bounded internal blocks from one version and checks
the final unique leaf count and semantic digest before publishing a compressed
response. Cursor, generation and byte limits fail visibly; older clients retain
the 200-row paging protocol. This data loading path does not transfer attachments.

After the current project view is installed, its existing snapshot worker
prepares the five project fact views from the same verified local facts without
additional network reads. Navigation, session changes and invalidation cancel
or reject stale preparation. Progress does not replace user selection feedback
or a current-view failure. The derived cache holds up to four sets of five
views within the unchanged 128 MiB byte limit; capacity failures retain the
current view and show that other views will retry when opened.

Migration 060 stores explicit per-leaf remark, dynamic inclusion and recognized
supplier overrides in `split_rows.leaf_overrides_json`. Key presence takes
precedence over historical flow overrides and source values, including empty
text and false. The original source record remains unchanged. Current Flow edit
descriptors address stable leaf IDs with row revisions; unconfirmed legacy
multi-leaf cell-state writes are rejected. Exact input undo restores the absence
of an override as well as its value. Project facts v2 keeps these effective
values per leaf rather than sharing the first leaf's values across the record;
the current reader also accepts stored v1 facts. Immutable source fields still
must agree across siblings.

Current clients negotiate `X-CostFlow-Project-Facts: project_facts.v2`.
Clients without the capability header receive a separately hashed and cached
v1 representation when effective values remain common to each source record.
The old assembler cannot display differing sibling overrides or a manually
cleared supplier reliably: those projects return `client_update_required` with
an explicit upgrade message, never fabricated record identities or a silently
incorrect view. Reading new per-leaf semantics therefore requires the new
desktop client. Project analyses exclude individual leaves before record-level
presentation, so an excluded leaf cannot hide an included sibling.

The administrator-only FLOW amount override remains a whole-source operation.
Its descriptor includes all affected leaf identities. When more than one leaf
is affected, the desktop shows the project scope and expandable complete leaf
list before submission; cancellation restores the displayed value. Bulk paste
cannot silently confirm this wider operation. PostgreSQL checks the exact leaf
set again, as well as the existing project permissions and revision. The source
amount is preserved; a separate override stores the edited total.

Contract choices in Flow and project Cost Code views identify valid allocation
lines across the current project, independent of the selected leaf's cost code.
They show contract total, line allocation and the difference against allocations
in all projects. Empty placeholders are excluded; an explicit zero remains a
valid line. One typed leaf mutation binds both allocation and assignment
revisions and atomically saves the contract, allocation identity and recognized
dictionary code. Unknown allocation codes remain unclassified. Original code
and amounts stay unchanged; clearing attribution retains the recognized code.
One undo restores the complete prior assignment and recognition input mode.
Off-process contract choices retain their existing scope rules.

Budget contribution diagnostics travel with the same persisted financial rollup
and current budget version. They expose source version, worksheet and original
row position, the shared contribution selector's included/excluded rows, and
explicit parent/detail differences even when differences cancel at project
level. The budget sheet can expand these sources and jump to the original
amount cell. A grand-total mismatch alone never identifies a supposedly wrong
detail. Diagnostics from another version are not attached, and editing a local
sheet invalidates its old diagnostic payload until authoritative refresh.

Permission-only repaint does not count as a user selection change; identity,
scope, snapshot and final cell selection still bind any queued edit. Same-version
preload preserves explicitly checked download rows. A download batch keeps its
complete task registry across network and local-copy retry attempts, so retrying
one failure type cannot lose the other recovery queue.

Project subject, supplier, fee and payment views publish together from the same
financial facts. Migration 052 / project analysis v4 also stores compressed
desktop JSON. Manifest reads stay small; complete reads share bounded compressed
bytes and stream request-specific preferences, without rebuilding or decoding
project rows in the API. Only changed source records schedule their dependent
work. Current and previous publications are retained; incomplete or superseded
generations remain visibly pending. Publication JSON/transfer limits are 512/64
MiB, and the shared response cache is 128 MiB with bounded admission/construction.

Personal edit history belongs to the authenticated organization/user across
projects and views, with ten successful business actions. Cumulative undo/redo
uses typed inverses and exact current permission/input/version guards in one
transaction. No-op/failure preserves redo; a new edit clears redo. Imports,
financial accounting, permission administration and permanent budget deletion
use their own explicit workflows rather than personal history. Source fields
remain unchanged by recognized-field edits. Each subject level owns its merged
pending cost and net overrun/surplus; overlapping levels never multiply totals.

Flow links are readonly/exportable cached values, opened by the desktop.
Download mode exposes temporary checkboxes for currently filtered and expanded
detail rows, including offscreen rows but excluding unloaded or hidden rows.
Filtering resets the selection, sorting preserves it, and stale source changes
invalidate it. Downloads use the desktop browser, deduplicate URLs, and copy a
single collected result into selected supplier folders when necessary. Supplier
and payee are one concept; recipients within one flow retain separate identity.

The project subject toolbar imports financial ledger Excel files using explicit
sheet, column and detail-range mappings. Payment negatives become positive cost;
refund positives reduce cost. Comparisons group by flow number and recipient;
Ramp uses amount and a uniquely resolved fuzzy recipient match. Ambiguities need
explicit choices. Complete/partial reimports retain user modifications/deletions,
and accounting atomically updates ledger links, annotations and off-process
costs. Deleting an off-process source removes its derived subject cost. The
comparison column participates in export. Limits are 20,000 retained payments,
200,000 scanned source rows, 64 ranges and 16 MiB accounting requests.

Off-process costs expose an editable, exportable Attributed Contract column
immediately after Project Name. Each cost selects zero or one applicable contract
from its project and registered child-code scope. The existing source JSON retains
the identity through full-row saves, reimports and personal undo/redo. The subject
view's synthetic off-process contract editor routes edits to that same cost
identity and mutation; real flow leaves retain their shared flow contract override.
Read models publish the business edit revision so an undo followed by a fresh edit uses the
same concurrency guard. Ledger accounting fills the project, recognized subject,
signed cost, item/description, payee, payment date and payment child; original
flow number, bank card, signed source amount, worksheet and row stay in the ledger
source record. It does not invent missing fields or a contract assignment.

The navigation rail and its visible project/type panels share one hover area,
including the small gaps between panels. Leaving that area retracts hover-opened
panels together; deliberate pinned expansion retains its existing behavior.

Content translation models, workers, provisioning, gateway and packaging have
been removed; static Chinese/English UI and cloud AI cost analysis remain.
Desktop Save/Backup and workbook autosave are removed, while private preferences,
verified caches and existing server backup controls remain. Import previews have
scrollable details and bounded buttons. The source footer contains only Speed
Lark, Payment Lark and Ramp's persisted latest successful refresh times, including
unchanged successful refreshes. Freeze rendering uses shared pixel geometry and
span lookup; all four scrollbar arrows act on the same scroll positions.

Exact development evidence and remaining native/deployment acceptance are in
[`approved-cloud-client-repair/implementation.md`](approved-cloud-client-repair/implementation.md).
### 3.1 Layering and dependency rules
```
CostFlow.py                    # launcher only — no feature logic
  costflow/app/                # Qt shell + controller mixins
    controllers/               # MainWindow behavior (one concern each)
  costflow/views/              # reusable PyQt widgets and dialogs
  costflow/workers/            # QThread wrappers (snapshots, edits, acquisition, AI, ledger)
  costflow/integrations/       # Playwright / network (lazy-import in run())
  costflow/services/           # presenters, cache, permissions, reports
  costflow/*.py                # Qt-free domain (loader, split_engine, schema, …)
    db.py, paths.py            # persistence and path anchors
```
- Domain modules at package root must **not** import PyQt6.
- `costflow` must **never** import `CostFlow.py` (one-way dependency).
- Playwright and network I/O live only under `integrations/` with lazy imports
  inside worker `run()` methods.
- Redesign **presenters** build `PresentedView` in `services/`; `views/presenter.py`
  adapts them to `GridRow` for PyQt — do not put business formulas in views.
### 3.2 MainWindow mixin composition
Inheritance order (leftmost wins on method name conflicts):
| Order | Mixin | Module | Primary responsibility |
| --- | --- | --- | --- |
| 1 | `CloudAuthorityMixin` | `cloud_authority.py` | Verified snapshots, typed mutations/jobs, SSE and fail-closed publication |
| 2 | `ProjectResolutionMixin` | `project_resolution.py` | Display/filter orchestration; server recognition is authoritative |
| 3 | `PersistenceMixin` | `persistence.py` | Device-private state and migration-only legacy seams |
| 4 | `EditingMixin` | `editing.py` | UI edit routing; cloud mode delegates typed mutations |
| 5 | `FilteringMixin` | `filtering.py` | Filter chain, debounce and snapshot-local search |
| 6 | `GridInteractionMixin` | `grid_interaction.py` | Right-click, selection and header channels |
| 7 | `GridMixin` | `grid_controller.py` | Grid publication and column/view state |
| 8 | `AnalysisMixin` | `analysis.py` | Snapshot-backed summaries, imports, AI and reports |
| 9 | `WorkbookMixin` | `workbook.py` | Startup wiring; legacy load pipeline is migration/test-only |
| 10 | `RefreshMixin` | `refresh.py` | Source acquisition and server import orchestration |
| 11 | `SourceDataMixin` | `source_data.py` | Authoritative raw/canonical source inspection |
| 12 | `DownloadMixin` | `download_controller.py` | Authoritative attachment/link actions |
| 13 | `NavigationMixin` | `navigation.py` | Stable ViewMode navigation |
The shell in `main_window.py` still owns widget creation (`initUI`), shared
attributes (`_costflow_*`, `_v2_*`), the hidden legacy `QTableView`, and startup
timers.
### 3.3 Runtime load sequence
```mermaid
sequenceDiagram
  participant UI as MainWindow
  participant RT as CloudRuntime
  participant API as Business API
  participant PG as PostgreSQL
  UI->>RT: authenticated scope + ViewMode
  RT->>API: manifest and snapshot request
  API->>PG: one revision-bound read
  PG-->>API: rows, presentation, revision
  API-->>RT: complete snapshot + canonical hash
  RT->>RT: validate scope/revision/hash/preferences
  RT-->>UI: atomically publish verified snapshot
  API-->>RT: SSE invalidation
  RT->>API: fetch and validate replacement revision
```
There is no shipping fallback to an Excel loader, local presenter or business
SQLite table. With no verified revision the business surface is blank and
editing is disabled.
### 3.4 Cache tiers
| Tier | Module | Status | Invalidation |
| --- | --- | --- | --- |
| Process publication | `services/cloud_view_authority.py` | Active | scope, revision, SSE gap, session generation |
| Encrypted verified display bytes | cloud read cache | Conditional | online validation required at session-ready/reconnect/revision change |
| Device-private settings | allowlisted SQLite/settings store | Active | normal setting update |
| Legacy split/presenter/auto-cache | legacy services | Migration/test only | unreachable in shipping runtime |

Within one already verified revision, view filtering, sorting and formatting do
not issue another manifest request. A reconnect, SSE gap or changed revision
requires online revalidation. Unverified/offline business bytes are not shown.
### 3.5 Dual record model and legacy bridge
- **Shipping 2.2.2 path:** `cloud_ui_snapshot.v1` rows and presentation payloads
  obtained from PostgreSQL through `CloudRuntime`.
- **Legacy record model:** `List[Record]`, `all_records`, `SplitEngine` and
  `legacy_adapter.py` are retained only for immutable reference, migration and
  tests.
- **No safety-net calculation:** missing cloud projection evidence is a visible
  fail-closed state; the presenter must never call `auto_split` or read SQLite
  to fill it.
- **Matrix mode:** when two or more projects are selected in supported view
  modes, `GridMixin` uses `build_matrix_rows` instead of flat `build_rows`.
## 4. Data analysis logic
```mermaid
flowchart LR
  online["Speed Lark / Payment Lark / Ramp"] --> exports["downloaded source files"]
  exports --> upload["POST /imports/files preview + confirm"]
  upload --> source[("PostgreSQL source_transactions")]
  source --> recognize["2.1.27 project/vendor/Cost Code recognition"]
  recognize --> calculate["2.2.0 P1 split/contract/financial logic"]
  calculate --> projections[("revisioned PostgreSQL projections")]
  projections --> snapshot["14-view manifest + snapshot"]
  snapshot --> runtime["CloudRuntime validation"]
  runtime --> grid["Qt grid/widgets/export"]
```
1. **Acquire and upload**: integration workers or toolbar actions acquire the
   original Speed Lark, Payment Lark or Ramp artifact on the desktop and upload
   it to `POST /imports/files`. Cloud authority does not replace the automatic
   Data-menu action with a file picker: the desktop Playwright worker keeps the
   user's persistent browser profile, while its source adapter sends only the
   downloaded raw artifact to the Business API. The server therefore never
   imports Playwright/PyQt or owns website credentials. A separately labelled
   manual-file entry remains available when site login, MFA or risk controls
   prevent automatic acquisition. The client never publishes parsed rows as
   authority.
   Speed Lark browser export must open the "下载的数据范围" dropdown and select
   `Construction Cost Request / 全部数据表`, producing a workbook with all three
   Construction Cost Request sheets.
2. **Server preview and confirm**: the Business API selects the registered
   parser, validates headers and produces a revision-bound preview. The manual
   desktop entry defers lifecycle construction, including the authoritative base
   revision read, plus preview/confirm/cancel to
   `BusinessApiSourceImportWorker`; only the confirmation prompt and the
   authoritative repaint run on the UI thread. Lifecycle-construction failures
   use the same visible worker failure signal. Each callback is bound to its
   originating worker so a stale terminal callback cannot affect a later import.
   `source_ingestion.find_suspicious_amounts` flags rows whose 流程金额 is
   implausibly large (door/zip digits concatenated into the amount by the frozen
   transformer, > `SUSPICIOUS_AMOUNT_THRESHOLD`) into `SourceIngestionReport`; the
   import handler **warns for manual review only** — it never rewrites the value
   and never edits the frozen transformer (owner 2026-06-08).
3. **Persist source authority**: confirm locks the collection revision and
   writes source rows, import receipt, revision/audit and compute-job requests in
   PostgreSQL. A duplicate idempotency key returns the persisted receipt.
4. **Recognize**: server jobs apply exact 2.1.27 project-name/address,
   vendor-name and Cost Code recognition. Project/vendor numbers remain
   display-only and stable UUIDs remain internal identities.
5. **Split and calculate**: after recognition, server jobs apply exact 2.2.0 P1
   parsing, split hierarchy, Decimal amount allocation, contract attribution,
   lifecycle, manual priority and financial projection rules.
6. **Publish**: projection outputs advance only after complete row-count and
   canonical-hash evidence is durable. All fourteen views are materialized from
   the same revisioned PostgreSQL facts.
7. **Validate and display**: the client verifies manifest, scope, revision,
   preferences and content hash before atomically publishing grid rows, footer,
   summary, widgets and export. Failure never activates a local fallback.
8. **Invalidate**: typed mutations and server jobs emit durable revision/SSE
   events; the client fetches a replacement snapshot and never renders event
   payloads directly.

9. **2.2.0 P1 oracle provenance:** the following detailed split notes describe
   the frozen calculation semantics and legacy implementation provenance.
   They are oracle/reference material; mentions of local cache or SQLite
   persistence are not a shipping 2.2.2 runtime path.

   - **Stable `record_id`**: a globally-unique 63-bit hash of the business
     `record_key` via `schema.record_id_for_key` — **not** `source_row`, which
     drifted on re-import and collided across sources (payment_lark and speed_lark
     share `source_row` ranges, so a payment row and a speed row could map to the
     same id). Every flow→record_id derivation routes through that one helper.
     `split_rows.record_key` (schema v15+) anchors targeted invalidation and
     `SplitCacheService.try_hydrate` re-alignment; **schema v16 now only backfills
     `split_rows.record_key`** — its earlier `record_id`→`source_row` remap was
     removed because `_ensure_current_schema` re-runs it on every open and it
     clobbered the freshly-rebuilt hash ids.
   - **二级行项目名 (1C)**: come from `sw_project_addr` (L1 — the frozen
     transformer's authoritative clean project list), never re-parsed from
     `desc_details`. `split_engine.project_name_from_detail` strips labour wording
     from each `desc_details` segment — **both** the leading "N days/hours…at"
     prefix (`"6 days at 1585"` → `"1585"`) **and the trailing "N hrs/days" suffix**
     (`"1049 Woodland Ave 9 hrs"` → `"1049 Woodland Ave"`, owner 2026-06-08) — and
     maps the remainder back to its matching L1 token (so a 二级行 shows the clean
     address, not the raw labour text, which also broke the 项目筛选 exact-match and
     could hide a whole flow from the main grid). 金额/成本码按 `desc_details` 内容归到对应项目。
   - **二级行金额**: `amount_classifier.classify_and_split` distributes the flow
     amount by per-project 工天 (workdays; **8h = 1 workday**; days + hours/8
     combined, incl. 个工作日/工作日/half day/半天). The per-project breakdown is read
     from `desc_details` or, when insufficient, falls back to `desc_reason`
     (breakdowns often live in the reason newlines); delimiters `|`/newline/`/`.
     A rate from the reason (`*N` / `每天N`) yields exact "计算拆分"; otherwise the
     total is split proportionally ("比例拆分"). When the source gives no
     per-project quantity (~45% of multi-project rows: 材料采购/加油/客服补录 etc.)
     it splits evenly, marks `amount_assumed_average`, and the presenter reds the
     split_amount cell for confirmation. 拆分金额依据 surfaces 3 classes:
     **分析计算拆分** (any code-derived split) / **平均拆分** / **人工拆分** (user edit).
   - **User edits are protected per-record**: once any split row of a record is
     `is_user_modified` (edit/insert/delete — `delete_row` marks the survivors),
     `clear_auto_rows`/`store_all` skip that whole record (`_DELETE_AUTO_ROWS_SQL`)
     and it is not re-split, so manual corrections survive re-import / version-bump
     rebuilds (user-priority, matching `cell_state`).
   - **Open parent-row dialogs refresh locally**: split insert/delete and split
     amount/project/code edits refresh the open rowset dialog immediately while
     deferring the heavy main-grid rebuild until the dialog closes. Inserted split
     rows are blank manual leaf rows for recognized project, recognized Cost Code
     and recognized split amount; leaf split rows use single-select Cost Code
     editing and never create grandchild rows.
   The shipping server persists equivalent identities and projections in
   PostgreSQL; it does not hydrate or incrementally precompute a local split
   cache before the UI paints.
Manual source import accepts Speed/Payment `.xlsx/.xlsm/.csv` exports and Ramp
`.xlsx/.xlsm/.csv/.zip` exports. Excel workbooks with expected source sheets are
passed directly to the analyzer. Speed Lark Excel workbooks are rejected unless
they contain `Construction Cost Request`, `Construction Cost Request（1）` and
`Construction Cost Request（1）（2）`, preventing a single-table export from being
silently analyzed as complete data. Ramp ZIP files are unpacked safely, and CSV
or renamed single-sheet inputs use a small temporary workbook only when the raw
artifact is not already a readable source workbook.
Each Ramp file/table is read against its own actual header row under an explicit
`other_ramp` or `construction_ramp` form profile. The first requires `Cost Code
ID` / `Cost Code`; the second requires their `Sage Intacct ...` variants. Both
allow extra columns, require a non-empty `Receipts Link`, and reject a non-empty
`Transaction Link` unless it is exactly equal after trimming. Duplicate headers,
missing common columns or conflicting simultaneous aliases fail the preview.
Identity v2 hashes the approved nine canonical fields (date, project, merchant,
user, card, memo, category and both cost-code fields) without amount, Link or
External ID. Its compact UTF-8 JSON preimage preserves that declared business
field order rather than alphabetically sorting object keys.
`transaction_parent_hash` hashes only the trimmed receipt Link;
`canonical_content_hash` tracks normalized business content and its identity
version. External ID and the redundant Transaction Link remain raw
provenance/audit evidence and do not create a business revision; and
`raw_row_hash` uses `ramp.raw-row.v1` plus every original header/value pair in
upload order, including unknown columns and whitespace. Link text is never
parsed for a UUID. The parser exposes canonical fields to reconciliation but
marks its within-file occurrence and record key as provisional; only the
form-scoped PostgreSQL confirm path may allocate persistent ordinals and keys.
Speed and Payment Lark imports additionally scan the source workbook attachment
columns for external hyperlinks, `HYPERLINK(...)` formulas, internal
`#'Sheet'!$AP512`-style references and `N attachment(s)` display text by request
number. They backfill `url`, normalize `N attachment(s)` into numeric
`attachment_count`, and force `has_attachment=Yes` whenever a positive count is
known, including rows where the unchanged legacy transformer returned `无`.
Display code also parses historical `N attachment(s)` values, so authoritative
imports render `有/N`; rows with only an attachment flag render `有`, and rows
without an attachment render `无`. Ramp remains `有/无` because its source does
not expose a reliable count. Historical SQLite URL recovery is migration/test
logic only; the shipping open-link path uses the normalized Link already
published by PostgreSQL and never persists a local business correction.

For migration/reference purposes, legacy `flow_transactions` columns are split
into business fields, recognition-cache fields and sync/audit fields. Business
fields mirror `schema.COLUMN_KEYS`: `flow_type`, `request_no`,
`status`, `desc_project`, `has_attachment`, `url`, `attachment_count`,
`desc_reason`, `desc_details`, `desc_cost_code`, `sw_cost_code`, `payer`,
`payee`, `amount`, `flow_split_amount`, `sw_split_amount`, `d_door_numbers`,
`fg_door_numbers`, `desc_project_addr`, `sw_project_addr`, `split_row_type`,
`split_basis`, and `remark`. Recognition cache fields are
`recognized_project_id`, `recognized_project_name`, `recognized_project_state`,
`recognized_project_method`, `recognized_project_score`,
`recognized_vendor_id`, `recognized_vendor_name`, `recognized_vendor_state`,
`recognized_vendor_method`, and `recognized_vendor_score`. Sync/audit fields
are `record_key`, `source_key`, `source_artifact_path`, `source_sheet`,
`source_row`, `source_record_id`, `imported_at`, `updated_at`, and `raw_json`.
SQLite **schema version 34** (`SCHEMA_VERSION` in `costflow/db.py`) is retained
for device-private state and migration/test compatibility; it is not the
current shared-business foundation. Version 12 introduced historical
`cloud_*` mirror tables for the Supabase business tables defined in
`docs/ui_redesign/SUPABASE_SCHEMA.md`, plus `sync_queue`, `audit_log` and
`conflict_log`. Later migrations added recognition cache columns, split-row
`record_key` (v15+), a `split_rows.record_key` backfill (v16 — its earlier
`record_id`→`source_row` remap was removed once `record_id` became a
`record_key` hash), idempotent repair indexes (v14–v15 release hardening), and
v32 project-profile columns `show_in_cost_summary`, `adu_exterior_wall_area`
and `adu_roof_area`, and v34 display-only `project_number` / `vendor_number`
columns on master rows. v34 backfills null number fields from legacy ids but
preserves explicit blank strings, so clearing a number remains a real user state.
See [§7.5](#75-domain-model-reference) for table groups.

CostFlow 2.2.2 adds a connection-level, fail-closed SQLite authority guard. It
is enabled only after the authenticated cloud-session barrier and local schema
startup have completed. From that point onward SQLite rejects every data or
schema mutation outside the explicit device-only field/table allowlist,
including writes issued through
legacy DAOs, raw transaction connections, triggers, outbox suppression, and
future tables. The guard is permanent for that connection and its allowlist
cannot be expanded at runtime; shared business mutations must use the cloud
runtime instead. Device settings, language, window layout, credential
references, encrypted validation metadata, redacted diagnostics, update
metadata and user exports may be allowlisted. `translation_cache` and
`downloads_index` are allowed only after field-level proof that they contain no
shared business content; otherwise their persistent use is disabled.

The pre-login device-settings open propagates its original exception to the
startup gate's sanitized diagnostic path. SQLite lock, path, permission and
format failures must not be replaced with a generic database-unavailable error.
An unsuccessful open does not admit login or reset the existing database/WAL;
after a transient lock is released, a subsequent normal start reuses that file.

`field_catalog.FIELD_CATALOG` is the shared field dictionary for the redesign.
It registers the frozen `flow`, `source`, `recognized`, `project`, `vendor`,
`scope`, `budget`, `contract`, `labor`, `report`, `override` and `audit`
prefixes from `docs/ui_redesign/DATA_DICTIONARY.md`, and stores source-column
mappings for downstream presenters, grid columns, imports/exports,
filters/sorts, formulas and reports. It deliberately keeps `scope_cost_code`
and `flow_cost_code` as separate keys: `scope_cost_code` is the canonical
Explanation-of-Scope/category code, while `flow_cost_code` traces source flow
codes from `flow_transactions.sw_cost_code`, `flow_transactions.desc_cost_code`
or split rows. `views/grid_columns.py` now exposes an optional `field_key`
metadata bridge so existing column keys can migrate to the shared catalog
gradually without changing current rendering behavior.
The standard cost-code dictionary loader orders active rows by normalized Cost
Code before `sort_index`, so manually added subjects appear in their code
position instead of at append order.
The 2.2.2 project views are PostgreSQL-first. `project_rollup_jobs` starts from
the authoritative project master, source leaves, contracts, off-process
parents/children, budget versions and manual overlays, then persists immutable
rollup rows plus a complete manifest. Blank, unmatched or ambiguous recognition
states remain explicit; they are never repaired by a desktop cache.

The mature 2.2.0 P1 financial contract is evaluated per project and Cost Code:

- at most one active current budget version is allowed; multiple versions are
  ambiguous and fail closed.  A missing workbook version falls back to active
  legacy budget rows, then to a zero budget.  A current workbook total with no
  recognized cost-code rows remains a project-level authority: its P1 pending,
  dynamic, remaining-payment, overrun and surplus facts use that total without
  inventing a cost-code allocation;
- incurred compares each signed contract's registered project/Cost Code
  allocation separately: `max(commitment, linked eligible flow splits + linked
  off-process costs)`, plus all unassigned eligible flow splits and off-process
  costs. Actual costs remain on their own subject once; only the uncovered
  commitment is added at the contract's registered scope. A child subject uses
  its most specific applicable contract scope, and other contracts or
  unassigned costs cannot absorb that commitment. Blank or unrecognized signed
  scopes retain their amount in the visible unmatched-cost bucket without
  rewriting the ledger's source text or inventing a recognized code;
- no allocation lines or an empty placeholder contribute no contract commitment.
  Persisted allocation amounts are used without filling or capping against the
  header, including mixed manual/automatic rows. An explicit amount with an
  unknown or empty code remains unclassified; names and code prefixes do not
  supply a dictionary match;
- single-project L1/L2/L3 headers support an explicit `incurred_manual` lock.
  Historical `incurred` overrides remain inactive. The new lock accepts positive,
  zero and negative values, including below actual paid; automatic incurred,
  actual payments and contract amounts remain separately observable. Children
  recalculate only unlocked ancestors; parent locks never allocate downward.
  Clearing sets manual zero, and the context menu restores automatic calculation
  separately. Effective incurred drives dynamic, variance and project totals;
- pending is `max(budget - incurred, 0)` per Cost Code before aggregation;
- L1/L2 pending values may each be a Cost Code-scoped manual lock. L3 pending,
  overrun and surplus are blank; historical L3 locks remain stored but inactive.
  An L2 delta propagates upward only through an unlocked L1; a locked ancestor
  remains stable, a parent edit is never allocated downward, clearing targets
  that Cost Code with an explicit zero lock rendered as blank. A locked parent
  that differs from its remaining non-zero active direct-child pending total is
  visibly warned but remains authoritative. The
  retired project-level pending override is audit history only. Persisted
  pending amounts accept correctly grouped thousands separators from legacy
  desktop edits (for example, `4,691.63`) without rewriting their stored text
  or revision. Explicit negative manual values remain valid on the edited
  subject; unlocked ancestors retain their existing nonnegative scope rule.
  Malformed grouping and non-finite values still fail closed;
- dynamic cost is `incurred + pending`;
- remaining unpaid is `max(dynamic cost - paid, 0)`;
- overrun/surplus are derived at the same Cost Code level before aggregation;
- a main row whose “include in dynamic cost” value is false, and every payment
  child of that row, remains queryable but is excluded from incurred, paid,
  pending, dynamic, remaining, overrun and report totals;
- rejected/recalled and `Payment - Project Expense (Soft Cost)` facts default
  to “include in dynamic cost = no”, but an explicit user yes/no choice wins.
  Every financial projection uses that same effective eligibility predicate.

The Cost Code `subject_contract_amount` cell remains the approved
`contract amount / paid amount` display string. Its footer is numeric and uses
the server-provided `footer_own` fact. When any row owns that footer fact,
display-only detail copies are not reparsed as amounts; without an
authoritative owner, malformed numeric source values still fail closed. The
semantic cloud adapter preserves the same row structure and `footer_own`
metadata used by the real Qt path.

Business edits stay outside presenters. Profile, mapping, budget, contract,
manual overlay, preference and custom-column changes use typed Business API
mutations with OCC, idempotency, PostgreSQL audit and revisioned readback.
No accepted operation appends a local `sync_queue` row or writes a local
recognition cache.
`ProjectInfoPresenter` builds its rows from the same Project master source as
cost summary and shares the first visible fields (`project_number`,
`project_name`, `project_type`, `cost_owner`, `latest_progress`) while keeping
hidden `project_id` as the technical row key. It also exposes the editable
area-type choice in the Project Info grid; the UI displays `建筑面积` / `生活面积`
while `ProjectProfileService` stores normalized `building_area` / `living_area`
keys. Formula fields compute main/ADU/building/living/garage/porch-balcony-deck/
exterior-wall/roof areas from `cloud_project_profile`, with exterior wall and
roof totals now summing main-house plus ADU inputs. The grid supports direct
draft-row project creation, editable plot area and main-house 3F area, and a
`是否展示` dropdown that drives only the cost-summary display gate. Cost summary
uses the normalized `area_type` key to choose `building_area` or `living_area`
for area and unit metric formulas. The Project Info `面积求和` band shows
`主屋+ADU建筑面积求和`, `主屋建筑面积求和`, `ADU建筑面积求和`, then
`生活面积求和` before the main-house and ADU input bands.
Phase 7 adds `services.project_budget_import` for project-level budget imports.
It reads CSV/Excel workbooks offline, scans candidate header rows instead of
assuming row 1, supports manual header-row override and maps aliases for Cost
Code, item, description, quantity, unit, unit price, budget and remark. Cost Code
is normalized as `scope_cost_code` only. Multi-sheet workbooks match each sheet
through the Project resolver; single-project files require a confirmed
`project_id`. Preview results include project matches, column matches,
`header_row_number`, warnings and errors. Successful commits write
`cloud_budget_import_batches` plus `cloud_budget_rows` with an import batch id,
so the same project/scope code can remain traceable across batches rather than
being silently overwritten. Subject-view reconciliation sums all budget rows
that share the same Cost Code instead of taking only the first matching row.
Phase 8 adds `services.analysis_views` as a service-level bridge toward unified
analysis screens. Flow rows can be grouped by cost owner, project type, project
id, `flow_cost_code` or time. Scope cost-code rows use `scope_cost_code` as the
main dimension while preserving flow cost-code details; flow codes that cannot
resolve through the scope code index are returned in an unmatched scope section.
The cloud runtime now materializes vendor resolution and supplier rollup
projections in PostgreSQL and serves supplier, cost-code, fee-category and
metrics analysis through scoped, revisioned API pages. Desktop analysis modes
consume those pages through the encrypted read cache; the legacy local
presenters remain recovery/test references rather than production authority.
Worker applied amounts fail closed unless every active leaf/source identity has
exactly one vendor resolution whose source-batch id and leaf output revision
match current PostgreSQL state. Migration 043 persists Python-casefold vendor
match keys and bounded identity indexes. Formal deployment quiesces the legacy
writer, upgrades and verifies old keys with the same Python algorithm, then
proves complete current resolution coverage before replacement traffic starts.
The same manifest/revision/content-hash gate also admits the internal
`ai_cost_analysis` authority snapshot used by AI result orchestration. It is
deliberately not a fifteenth visible `ViewMode`: callers must request it through
the shared runtime, and arbitrary internal snapshot keys remain rejected before
cache activation or network-dependent UI publication.
Contract planning rows use linked contract data where available and otherwise
show leaf split amount as uncontracted payment. Supplier rows prefer
`cloud_vendor_mapping` and then `flow_transactions.recognized_vendor_*`.
Fee-category rows classify contract-linked rows as subcontractor cost and use
scope cost-code rules for labor/material/other. Cost metrics reuse
`CostSummaryPresenter`, including Phase 6 area handling and blank metrics for
zero area. The active metrics widget renders 建面单方, 基准单方 and 合同单方 tabs:
建面/基准 rows roll budget columns up with the same hierarchy口径 as dynamic
cost, while 合同单方 is grouped as one row per project + Cost Code. Multiple
contracts on the same project/code are summed, supplier and contract names are
joined with `/`, one contract spanning multiple Cost Codes is split into
separate rows, project names are resolved through 项目信息标准项目名称 (including
short-name aliases to longer parenthetical standard names), duplicate active
contracts with the same canonical business signature are counted once, and the
tab label carries a small dropdown filter for Cost Code + 科目中文描述. Exporting
“当前显示页” from the metrics view uses the active metrics
sub-tab snapshot instead of the main grid.
The following Phase 9–13 paragraphs are a historical redesign/migration record,
not the shipping 2.2.2 authority path. Their SQLite mirrors, local-user
fallbacks and legacy in-memory presenters remain reachable only in
migration/recovery tests; an active shipping session requires a verified cloud
snapshot and otherwise displays no business rows and disables editing.
Phase 9 adds `services.reports` for local report generation. It creates or
reuses report definitions and time versions in `cloud_report_*` tables, then
stores each generation as a new revision (`v1`, `v2`, ...). Snapshots are JSON
payloads containing report metadata, scope, source version info, budget import
batches, cost summary rows, totals, warnings and exceptions. Old snapshots are
read back from `cloud_report_snapshots`, so they remain reproducible after source
data or budgets change. The service now also returns report time-version rows,
revision rows and formatted snapshot sections for the PyQt browser: homepage
summary, project details, revision-to-revision changes, risk/exception rows,
data-source rows and raw JSON. Automatic generation rules are stored on report
definitions so administrators have a visible local configuration surface even
before a background scheduler is enabled.
Phase 10 adds `services.permissions` as a local Supabase Auth/permission
abstraction. It mirrors account requests, profiles, roles and
`user_project_permissions` in SQLite, supports the frozen roles
`super_admin`, `admin`, `special_editor`, `editor` and `guest`, and exposes a
permission-aware action API returning allow/deny plus a human-readable reason.
The service keeps guests blocked until approval, treats approved guests as
read-only by default, lets editors act only on authorized project scopes and
prevents admins from removing super admins or changing protected system
configuration.
Phase 11 adds `services.source_versioning` for local source version metadata and
incremental imports. It records `cloud_source_version_records`,
`cloud_source_row_fingerprints` and `cloud_source_import_versions`, computes
stable row hashes by `record_key`, classifies rows as new/updated/missing
candidate/unchanged, never auto-deletes missing rows, and emits overwrite prompt
payloads when incoming source changes touch cells already marked as user-edited.
Rollback payloads are stored with the import version. Background download is
represented by a mockable adapter that reports session-valid/login-required,
download success/failure and headless-blocked fallback states while redacting
token/cookie/password-like values from messages.
Phase 9A retires `services.source_change_service` and `services.source_sync`: source data is no longer a sync lane. Explicit source import/refresh actions upload files through `business_api /imports/files`, and idle sync ticks must not scan `flow_transactions` to publish source data.
Historical migration note (non-shipping): Phase 11.2 added
`services.business_edit_service` as the first shared
`ChangeEnvelope` builder for business edits. `ProjectProfileService.update_field`,
pending-cost override writes, project mapping changes, user column preferences
and custom-column definitions once updated the local mirror table first, and
their retired `sync_queue` payloads included `_change_envelope` metadata: actor,
action, primary key, patch, base revision, source module and request id. Any
legacy path that calls `SyncQueueDAO.enqueue` is now migration/test-only and
must be unreachable from the shipping runtime. Current edits use typed cloud
mutations directly.

Historical Phase 11.3 added local-data rescue for pre-fix clients whose user edits were left
in local SQLite after old sync queue items reached `dead`. Users submit a
project-scoped rescue request from the account menu; the request syncs as
`cloud_rescue_requests` and contains only the package explicitly selected by
that user. Admin approval applies the package to the admin client and creates
normal business queue entries (`project_master`, `project_profile`, `split_row`,
`cost_code_override`, `project_cost_override`) so the accepted recovery follows
the same cloud write path as current edits.
Production `cloud_source_batches` is now read-only fallback for desktop clients:
authenticated users keep `SELECT`, anon/authenticated write grants are revoked,
and service-role/postgres maintenance remains available. Whole-source client
publishing stays disabled; explicit source imports use `cloud_source_rows`.
Phase 12 adds `services.special_modules` for the first service-layer version of
the labor, worker, contract and supplier modules. Labor recognition parses payee,
reason and detail text into atomic labor entries and returns low-confidence
`pending` rows instead of dropping ambiguous text. Worker master rows allow the
same worker name under different `scope_cost_code` values and effective dates,
and labor parsing uses those rows to fill missing trade, rate and
`scope_cost_code` defaults before the UI confirmation step. Labor Project ID
defaults use the same project contract as the rest of the UI: active
`cloud_project_mapping` rows first, then `flow_transactions.recognized_project_*`
cache values, then Project master name matches from `cloud_project_master`.
The resolver only fills labor confirmation rows and does not create a separate
mapping source, so cost summary and analysis views stay consistent. Contract
ledger import performs flexible column matching/preflight, duplicate
contract-no update/skip decisions and writes contracts plus split lines using
`scope_cost_code`. The service also lists ledger rows with project-name joins so
the PyQt ledger browser does not query SQLite ad hoc. Contract ledger detail
rows are user-owned once edited, inserted or deleted: recognition refresh/import
keeps active user-edited lines, keeps deleted user lines as tombstones, and does
not regenerate over those keys. Automatic flow-to-contract attribution requires
both Cost Code and payee/vendor to match. Supplier mapping writes
`cloud_vendor_mapping`, updates `flow_transactions.recognized_vendor_*` cache
columns, appends audit/sync records and mirrors the mapping into the legacy
vendor-alias setting so the current supplier grid refresh can reflect the
confirmed Vendor ID immediately. The same service now provides supplier
maintenance read models: Vendor master rows, raw-payee mappings, flow counts,
leaf split-amount totals, last editor information and unmapped payees.
Phase 13 adds `services.scoped_views` for independent scoped window data access.
It models `cost_owner`, `project_type` and `project_id` scopes, supports both
single-value and multi-value cost-owner/project-type windows, derives the
matching project set from `cloud_project_profile`, and applies that scope to the
existing cost summary presenter and Phase 8 analysis views instead of copying
formula logic. `ScopedWorkbenchDialog` is the non-modal PyQt shell: it exposes
the same major view navigation as the main grid, keeps local filter/sort/hidden
column state per sub-window (persisted through `ColumnPreferenceService` with
`scoped:{scope_type}:{keys}:{mode}` view keys), opens scoped reports and business
modules, routes cost-summary/project-info edits back through the main edit services
so the writes land in the same SQLite/Supabase mirror tables, and uses the same
right-click menu/actions as the main grid (including `RightClickActionService`).
It also produces matching report scopes and checks edit access through the Phase 10
permission service so scoped windows cannot bypass project permissions. UI labels
use **成本经办人** consistently (see `DATA_DICTIONARY.md`).
Phase 14 adds `services.right_click_actions` as the unified service layer for
right-click actions across future grids and scoped windows. `SelectionResolver`
normalizes single cells, multi-cell ranges, Ctrl-selected cells and selected rows
into cells and affected rows carrying `record_key`, `source_key`, `request_no`,
`row_id`, `field_key`, display text and project/url trace metadata. The action
service exposes one registry for download, AI analyze and modify
details. Content translation has been retired. Download resolves selected rows to URL/record-key
requests and records successful downloads in `downloads_index`; AI payloads carry
trace fields instead of only visible text. Modify-details returns manual audit
history, formula lineage, override default/override values and conflict records.
All actions call the Phase 10 permission service, with local offline use allowed
through the `local` user fallback when Supabase/Auth is not configured.
Phase 15 hardens migrations and release readiness. `Database._ensure_current_schema`
now re-runs idempotent table/column/index creation for current-schema databases
as well as old databases, so missing mirror, audit, conflict, permission, report,
source-version and recognition structures are repaired without dropping data.
Schema version 14 adds safe indexes for source rows, split-row parent lookups,
project profile scope filters, project mappings, source versions, user project
permissions, reports and signed contract lookups. The release tests verify empty
and older DB migration, idempotent re-open, local services without Supabase
configuration, and large synthetic rollups that continue to ignore parent split
rows.
## 5. User-interface display logic
- **Shell**: `costflow/app/main_window.py` builds the toolbar/ribbon, the
  project filter, the data grid and status widgets, then mixes in the
  controllers so each concern stays isolated. The lower-left load status reports
  imported source-row count; the top summary bar reports the current displayed
  flow count after active view/filter scope. The bottom selection statistics
  count visible selected amount cells only; collapsed rows and merged-cell
  covered indexes are excluded from duplicate totals. The pinned footer total is
  rebuilt from the current filtered grid rows on every apply; only row
  construction and expensive footer anchors are cached, so footer totals and the
  subject-view summary bar stay aligned with visible details after startup,
  view switches, filters and edits. In the subject view the summary bar keeps
  flow count and Lark/Ramp counts, but omits flow amount and flow split amount;
  the flow view still shows those two flow amount totals.
- **View modes**: the toolbar switches between project-level views (cost summary
  and project info) and analytical views (supplier, cost code, contract, fee
  category, metrics), each available as a flat table or a matrix where supported.
  Supplier, cost-code, fee-category and metrics selections request their cloud
  analysis projection asynchronously. Live or validated cached rows repaint the
  shared grid; unavailable or invalid projections show an explicit unavailable
  state instead of invoking local flow analysis.
  Metrics jump-to-project dialogs keep project type and cost-owner metadata in
  their selectable project choices so both combo filters remain usable after the
  dialog opens.
- **Cost summary UI**: the `成本汇总` view loads the latest complete immutable
  PostgreSQL project-rollup revision through the session-ready cloud worker. It
  shows progress until row count, revision and content hash validate, then
  atomically publishes the rows into the shared PyQt grid. It shows the planned fixed columns from
  `docs/ui_redesign/UI_ARCHITECTURE.md`, keeps unmatched tokens in a bottom
  unconfirmed section, sorts confirmed Project rows by owner/type/project id,
  and lets users edit project type, cost owner, latest progress, area type,
  pending cost and pending-cost notes through typed `business_api` mutations.
  Missing or invalid projection evidence clears the view; there is no local
  presenter fallback. Confirmed rows now surface their
  mapping status, and the PyQt layer respects
  `ColumnPreferenceService` hidden-column preferences for cost summary columns.
  The grid footer, current-display label, summary cards and export all reuse one
  `CloudFinancialDisplay` derived from the same filtered authoritative rows.
  In PostgreSQL authority mode, incurred and paid totals aggregate the durable
  `business_flow_projection_leaf_rows` leaf projection; the legacy `split_rows`
  table is not a runtime cost-summary authority. The persisted project-rollup
  job derives dynamic cost from eligible authoritative flow leaves plus enabled
  off-process costs rather than from previously captured report snapshots.
  Confirmed project rows are shown only when `show_in_cost_summary` resolves to
  `是` (explicit yes, or the default for projects with a cost owner); the bottom
  unconfirmed section remains available for unmatched source tokens and selection
  statistics.
  The summary menu exposes the planned summary-display filter dialog,
  cost-summary custom-column insertion and a custom-column manager that can
  hide/show, soft-delete and restore cost-summary custom columns while fixed
  columns remain non-deletable. If only an ad-hoc workbook is loaded and no local
  mirror rows exist, the grid falls back to the legacy in-memory presenter so the
  app remains usable; that fallback is explicitly not considered full redesign
  completion.
- **Project info UI**: the `项目信息` view adapts
  `ProjectInfoPresenter` rows into the shared grid. It shows Project master
  display number, Project master name, editable profile fields such as
  type/owner/progress/area type/house type and area inputs, plus formula columns
  for main/ADU/building/living/garage/porch-balcony-deck/exterior-wall/roof
  areas. Edits call
  `ProjectProfileService`, so profile audit and sync queue writes stay in the
  service layer; permission checks run before both UI edit enabling and save.
  The toolbar **新增项目** action appends one editable draft row directly in the
  grid; the row is created with a hidden generated `project_id` after a project
  name is filled, and any entered Project Number is saved only as
  `project_number`. Editing Project Number updates that display column only: it
  does not migrate profile/custom-cell row keys, soft-delete old ids or trigger
  automatic re-recognition. Editing Project Name remains the business-identity
  change path and refreshes recognition-dependent views. The grid includes the
  editable `是否展示` dropdown, editable plot area and main-house 3F fields, hides
  legacy Construction Type / Zone / Occupancy Group columns, and labels the
  visible area summary fields in Chinese.
  The grid now has its own `项目信息列` menu for Project Info custom columns:
  users can insert, edit custom cells, hide/show, soft-delete and restore columns
  scoped to `view_key='project_info'`, independent of cost summary custom
  columns. Project Info hidden-column preferences are persisted through
  `ColumnPreferenceService`, and formula columns carry lineage under their grid
  keys so the right-click details popup can show readable formula sources.
- **Project mapping UI**: the cost-summary Source Project Tokens editor keeps a
  user-preference override for immediate rerouting and refresh, shows mapping
  state/method/confidence/count/amount metadata where available, can filter
  unmatched or low-confidence tokens, previews affected flow rows and commits
  add/remove/restore changes through `ProjectMappingService`. In cloud mode,
  these are typed Business API mutations with a canonical mapping revision and
  affected-source/projection refresh contract; failures remain visible in the
  editor rather than falling back to a local write. The persisted project
  rollup derives `summary_source_project_tokens` from authoritative flow
  recognition plus its source transactions, so cloud row identities do not
  depend on desktop-only `filter_names` or `raw_tokens`. Mapping edit entry
  points require a verified online permission snapshot before opening or saving.
- **Reports UI**: the toolbar exposes `ReportBrowserDialog`, a real PyQt
  weekly/monthly browser. Users can generate weekly or monthly reports for the
  current scope, type a period key, browse time versions, click a time version to
  see its revisions, and select a revision to render homepage summary, project
  details, period changes, risk/exception rows, data-source rows and raw JSON.
  The first tab is the final editable report surface: selecting a revision
  renders the final weekly/monthly report as rich text, users can directly edit
  that visible output, then export the edited result to a Word-compatible `.doc`
  file or to PDF. The same dialog has an automatic generation rule tab for
  enabling a local weekly/monthly rule and setting its run time. The cost-summary
  Weekly Report cell opens this browser already filtered to that project scope.
- **Special module UI**: the `业务模块` toolbar menu remains visible in the main
  workbench and opens PyQt screens for contract ledger, labor analysis, worker
  maintenance and supplier maintenance. The online Lark contract table is labeled
  separately as `在线合同台账` so it is not confused with the local module.
  In cloud-authority mode, `＋新增合同` is available only from an exact
  single-project scope and requires a non-empty contract name before submission;
  global or multi-project scopes show a visible warning and submit nothing. Local
  mode retains the Excel-style blank contract draft row.
  `ContractLedgerDialog` is the local contract-ledger UI: it exposes the full
  manual field set from the redesign plan, a read-only ledger list backed by
  `ContractLedgerService.list_contracts`, double-click-to-edit, Excel/CSV import
  column matching confirmation, project/vendor confirmation, Cost Code warning
  confirmation and duplicate contract-no update/skip choice before commit. The
  dialog checks `ACTION_EDIT_CONTRACTS`; users without edit permission can still
  browse rows but cannot save or import. `LaborAnalysisDialog` is the local
  labor-analysis UI: it parses current records into a full editable labor table
  with worker/trade/hours/cost/project/date/rate/Cost Code/status/confidence
  columns, highlights pending or low-confidence rows, filters pending and
  low-confidence entries, auto-fills Project ID/project name from the shared
  project mapping and recognition cache, confirms selected or visible rows into
  `cloud_labor_entries`, and refreshes a lower confirmed-records table so the
  user can verify the write. Worker maintenance writes `WorkerMasterService`.
  `SupplierMaintenanceDialog` is the local supplier-maintenance UI: it shows the
  Vendor master list, each vendor's mapped Lark/Ramp raw payee names, mapping
  state/method/confidence, flow count, leaf split-amount total, last update/user
  metadata and an unmapped-payee confirmation area. Saving a mapping calls
  `SupplierMappingService`, refreshes the dialog and refreshes the main grid so
  supplier view and related flow rows pick up the confirmed Vendor mapping.
  Supplier rows display `vendor_number` as the visible Vendor ID, keep hidden
  `vendor_id` as the technical key, and resolve/match vendors by vendor/payee
  name rather than by Vendor Number.
- **Metrics UI**: `MetricsViewWidget` owns the 建面单方 / 基准单方 / 合同单方
  sub-tabs. 建面/基准 keep the budget/dynamic/all column toggles, and 合同单方
  uses a compact dropdown triangle on the tab label for Cost Code + 科目中文描述
  filtering. The old visible “指标：单价” toggle is removed. Exporting the current
  visible page from 指标分析 snapshots the active sub-tab only.
- **Grid**: `views/grid.py` provides grouped headers, column visibility,
  copy/paste, sorting and inline editing; `views/grid_columns.py` defines the
  column groups/spans. Clicking a column header opens `ExcelHeaderMenu` for
  per-column sort and filter; active header filters/sorts are highlighted on the
  grouped header and summarized in the grid bar (`筛选` / `排序` labels). The
  English i18n label table is expected to cover all visible grid group/column
  labels, including the contract preview/download link columns.
- **Filter / sort channel (main grid)**: the grid bar shows live filter and sort
  summaries, a **查看筛选** dialog listing project/combo/source/header/summary-display
  conditions, **清空筛选** (clears combo/header/summary-display while keeping the
  mandatory project filter) and **清空排序**. Header filter/sort state persists
  per view mode in `user_prefs.active_filters`.
- **Filter / sort channel (scoped workbench)**: each `ScopedWorkbenchDialog` keeps
  independent text search, Excel-style header sort/filter (via the same
  `ExcelHeaderMenu`), filter/sort status labels, **查看筛选**, **清空筛选** and
  **清空排序** controls per scope/mode.
- **Dialogs/widgets**: search, column filter/mapping, AI settings, cloud login,
  startup prompt, import help and the embedded table viewer live under
  `costflow/views` and `costflow/views/app_widgets.py`. The Data-menu import
  help describes all eleven shipping import types; its Ramp path requires one
  selected complete form, displays existing/new/changed/retired/ambiguous and
  manual-overlay impacts, and uses one confirmation for the complete preview.
  User/admin management,
  account requests, online sessions, conflict inbox and dead-queue dialogs use
  structured `costflow/i18n_strings.py` keys for all visible chrome, table
  headers, prompts and status text so Chinese and English modes render the same
  operational state instead of falling back to raw key names.
- **Right-click action entry point**: `views/grid_context_menu.py` builds the
  standard menu (修改详情 / 翻译 / 下载 / AI at the top, then clipboard utilities,
  then view-specific extras). `GridInteractionMixin` resolves multi-cell
  selections through `SelectionResolver`, dispatches service actions through
  `RightClickActionService`, and is shared by the main grid and scoped
  workbench. The modify-details popup formats formula lineage, participating
  split/budget/contract/override IDs, warnings, audit history and conflict
  counts into a readable PyQt message.
- **Branding**: the window icon comes from the bundled asset
  `costflow/assets/logo.png` via `paths.asset_path`.
- **Plan acceptance UI**: the main toolbar exposes **计划验收**, opening
  `PlanAcceptanceDialog` (non-modal). `PlanAcceptanceService.evaluate(MainWindow)`
  runs live probes against toolbar buttons, dialog classes, opener methods and
  known service-only modules (`ProjectBudgetImportService`, `SourceVersionService`,
  permission admin, field-catalog browser, etc.). Each row shows category, plan
  reference, tri-state status (**已有 UI 且可操作** / **仅 Service 未接 UI** /
  **未实现**), and evidence text. Users can filter by status/category, refresh
  after wiring changes, copy the full checklist to the clipboard, and use
  **打开相关界面** to dispatch existing toolbar actions for `ui_ready` rows.
  Only PyQt-visible operable features count as complete; service/repository/test
  alone do not. The static priority list below remains narrative context; treat
  the acceptance dialog as the live source of truth for completion status.
### UI Gap Checklist
- Priority 1 — Cost summary: main PyQt grid now consumes redesign service rows
  when local mirror data exists, exposes editable profile/pending-cost fields,
  custom-column insertion, custom-cell writes, custom-column hide/delete/restore,
  service-backed column hidden preferences, confirmed-row mapping status,
  permission-aware edit disabling, planned owner/type/project display filtering,
  default owner/type/project-id sorting, double-click project drilldown, project
  weekly-report entry and readable formula/audit detail popups. Remaining gaps
  are richer dropdown option editors and richer saved personal-view management.
  Every active user reads all non-hidden rows; permission-aware query handling
  limits edits and hidden data only, not ordinary business-row visibility.
- Priority 2 — Project info table: connected to the main PyQt grid as
  `项目信息`, including editable profile fields, area-type dropdown, area inputs,
  formula columns, Project Info scoped custom-column insertion/cell editing/
  hide/delete/restore, service-backed column hidden preferences, permission-aware
  edit visibility and readable formula-lineage detail popups. The remaining gap
  is richer saved personal-view management; active users retain read access to
  every non-hidden project row while edit scope remains enforced.
- Priority 3 — Project mapping and project filter summary display: the active
  cost-summary grid has the planned PyQt summary-display filter dialog with
  cost-owner, project-type and project multi-select lists, one-click clear and
  per-user saved state. The mapping column opens the same project-recognition
  editor from double-click and right-click; it shows mapping metadata,
  unmatched/low-confidence filters, affected-flow preview, restore automatic
  recognition and `ProjectMappingService` persistence with recognition-cache and
  audit writes. Remaining gaps are richer named personal-view management and
  denser in-editor audit timeline display; the underlying right-click detail
  popup can show audit summaries, but the mapping editor itself still focuses on
  current mappings and affected rows.
- Priority 4 — Reports and cost weekly report: the PyQt report browser now lists
  scoped weekly/monthly time versions, shows revisions for the selected time
  version, generates global/project/cost-owner/project-type weekly or monthly
  reports, renders snapshot sections for homepage summary, project details,
  period changes, risks/exceptions and data sources, provides an editable final
  report page, exports the edited output to Word-compatible `.doc` and PDF
  files, stores automatic generation rule settings, and opens from the
  cost-summary Weekly Report cell in project scope. Remaining gaps are a real
  background scheduler, approval flow and richer cross-period comparison beyond
  revision-to-revision summary deltas.
- Priority 5 — Contract ledger, labor analysis, worker maintenance and supplier
  maintenance: all four modules now have PyQt entries. The local contract ledger
  is visible from `业务模块`, supports full-field manual entry, ledger browsing,
  import column matching confirmation, project/vendor confirmation, Cost Code
  warning confirmation, duplicate update/skip handling and permission-aware
  save/import controls. Labor analysis now has a full editable confirmation
  dialog with pending/low-confidence filters, selected-row confirmation,
  worker-master default completion, shared Project ID auto-fill and
  confirmed-entry browsing. Worker master rows are maintainable. Supplier
  maintenance now has a complete workbench that displays Vendor master rows,
  mapped raw payee names, unmapped payees and mapping statistics, and saves
  mappings through the service layer so `vendor_mapping`, recognition cache,
  audit, sync queue and the active supplier view stay aligned. Remaining gaps are
  supplier merge/undo flows and richer in-dialog audit timelines.
- Priority 6 — Independent scoped windows and unified right-click / filter /
  sort channel: cost-summary project-name double-click opens a non-modal
  single-project workbench; the summary menu opens single or multiple
  cost-owner/project-type workbenches. Each scoped workbench has main-view
  navigation for cost summary, project info, flow, cost-code, contract, supplier,
  metrics and fee-category views; applies the scope before rendering; keeps
  independent text filtering, Excel-style header sort/filter, readable filter/sort
  status labels, one-click clear and hidden-column state (persisted per scope/mode
  via `ColumnPreferenceService`); exposes report and business-module buttons;
  routes editable cost-summary/project-info cells through the same services as
  the main grid; and reuses the same standard PyQt right-click menu built by
  `grid_context_menu.py` plus `RightClickActionService`. The main grid bar now
  exposes the same filter/sort summary channel (status labels, view dialog,
  clear buttons) alongside the existing header menu and multi-level sort label.
  Remaining gaps are named personal-view save/load presets for filter/sort
  combinations and moving every legacy split-tree menu action to service
  execution.
The **计划验收** dialog also tracks cross-cutting gaps not repeated above:
redesign project-level budget import UI (§9), source-version browser/rollback UI
(§24), full permissions/user-approval admin UI (§21), aggregated §11.1 global
menus, field-catalog browser, query-layer permission row hiding, named personal
view presets, and a real report background scheduler.
## 6. Folder & file layout
The repository follows a clean, code/inputs/runtime/docs separation:
```
CostFlow/
  business_api/        # server-side business write API for full-cloud migration
  costflow/            # application package (CODE ONLY)
    assets/            # bundled static assets (logo.png)
    app/               # shell: bootstrap, main_window, legacy_adapter
      controllers/     # MainWindow controller mixins (one concern each)
    integrations/      # Playwright browser workers (Lark / Ramp / download)
    workers/           # background QThread workers
    services/          # verified cache, AI, cloud, ledger, local preferences
    views/             # PyQt widgets, dialogs, grid, presenter
    *.py               # domain/foundation modules (loader, schema, paths, ...)
    __main__.py        # `python -m costflow`
  tests/               # pytest suite (+ shared conftest fixtures)
  scripts/             # check.ps1, gen_docs.py, audit_code.py
  docs/                # documentation
    DEVELOPMENT.md     # THIS FILE (the full development document)
    SYMBOLS.md         # auto-generated class/function/method index
  inputs/              # user-supplied reference/manual files (gitignored)
    Master Data in Speed Sage.xlsx, Explanation of Scope 中英文.xlsx, optional Lark&Ramp_total workbook, ...
  data/                # generated runtime data (gitignored)
    costflow.db, chrome_profile/, logs/, downloads/, backups/, state/
  AGENTS.md            # cross-AI workflow contract
  CostFlow.py          # thin launcher (python CostFlow.py)
  pyproject.toml  requirements*.txt  README.md  .gitignore
```
Why this split: code is reviewable in `costflow/`; the user's data
(`inputs/`) and machine-generated artifacts (`data/`) are never committed and
never mixed with source; documentation and tooling have dedicated homes.
## 7. Path resolution rules
All filesystem locations are resolved through `costflow/paths.py` — never
hard-code `os.path.join(script_dir, "...")` in feature code.
- `resolve_script_dir()` / `project_root()` — the app root anchor.
- `inputs_dir(root)` — `<root>/inputs` (created on demand).
- `input_path(name, root)` — an input file, preferring `inputs/` but falling
  back to a legacy copy directly under the root, so upgrading users keep working.
- `workbook_path()`, `master_data_path()`, `scope_path()` — named input files.
- `data_dir(root)` and `logs_dir/downloads_dir/backups_dir/state_dir/chrome_profile_dir`
  — generated runtime data under `<root>/data` (created on demand).
- `db_path()` — `data/costflow.db`.
- `asset_path(name)` — a bundled asset under `costflow/assets`.
On-disk names that are NOT renamed for compatibility were intentionally aligned
to `costflow` in this revision: the database is `costflow.db` and the keyring
services are `costflow.ai` / `costflow.feishu`.
## 7.5 Domain model reference
Condensed reference for the core data shapes. Full DDL lives in
[`SUPABASE_SCHEMA.md`](ui_redesign/SUPABASE_SCHEMA.md); PostgreSQL migrations
and repositories live under `business_api/`. `costflow/db.py` is retained for
allowlisted device-private state and migration/test compatibility only.
### Record and stable IDs
- **Source identity:** every source-derived chain is addressed by
  `(source_key, record_key)`; contract, payment, off-process, job and audit
  entities keep their own stable UUID/foreign keys.
- **Legacy numeric `record_id`:** deterministic 63-bit hash of `record_key`,
  retained for compatibility; file row number and non-unique source IDs are not
  identity.
- **Manual overlays:** PostgreSQL `split_rows`, cell state and attribution
  overrides are separate revisioned entities. Import never overwrites or
  physically deletes them. OCC conflicts are explicit; there is no local dirty
  flag/sync queue merge contract.
- **Ramp identity v2:** receipt-Link parent hash + approved nine-field canonical
  fingerprint + persistent occurrence ordinal. Amount is content, not identity.
  `raw_row_hash`, `canonical_content_hash` and `canonical_fingerprint` have
  separate audit, revision/idempotency and matching responsibilities.
### flow_transactions column groups
| Group | Columns |
| --- | --- |
| Business | `flow_type`, `request_no`, `status`, `desc_project`, attachment fields, `desc_*`, `sw_*`, `amount`, split amounts, door numbers, addresses, `split_row_type`, `split_basis`, `remark` |
| Recognition cache | `recognized_project_*`, `recognized_vendor_*` (id, name, state, method, score) |
| Sync / provenance | `record_key`, `source_key`, `source_artifact_path`, `source_sheet`, `source_row`, `source_record_id`, `imported_at`, `updated_at`, `raw_json` |
The table above documents the legacy migration shape. Shipping 2.2.2 stores the
complete authoritative canonical/raw/provenance payload in PostgreSQL
`source_transactions`; it does not synchronize a local `flow_transactions`
copy.
### split_rows tree
- Hierarchical **一级 / 二级 / 三级** rows produced by the server calculation job.
- **Rollups use leaf `split_amount` only** — parent rows are skipped when another
  row references them as `parent_row_id`.
- **Manual trees:** remain PostgreSQL-authoritative and survive source retirement
  as inactive history.
### PostgreSQL authority map
| Business area | PostgreSQL authority | Primary server module |
| --- | --- | --- |
| Source/import | `source_transactions`, `source_import_batches` including migration 042 Ramp identity fields | `file_imports.py`, `postgres_repository.py`, `ramp_reconciliation.py` |
| Read-plan identity | migration 043 generated contract-match keys, Python-casefold vendor keys and bounded active-identity indexes | `analysis_projections.py`, `vendor_supplier_jobs.py`, `postgres_read_models.py` |
| Recognition/splits | project/vendor resolution and immutable leaf projections; manual `split_rows` overlay | `project_rollup_jobs.py`, `vendor_supplier_jobs.py`, `authority_jobs.py` |
| Project/vendor/profile | `cloud_project_master`, `cloud_vendor_master`, profiles and mappings | `postgres_repository.py` |
| Budget/financial | budget versions/rows, project rollup outputs and current manifests | `financial_authority.py`, `project_rollup_jobs.py` |
| Contract/off-process | contract parents/lines/attribution and off-process parents/payment children | `postgres_repository.py`, `postgres_read_models.py` |
| Reports/jobs/events | report revisions, compute jobs, audit/change events | Business API repositories and workers |
| Auth/permissions | Supabase Auth identity plus PostgreSQL roles/RLS; assignable roles are `super_admin`, `editor`, `guest`, with legacy aliases canonicalized | `auth.py`, `permission_contract.py`, migrations |
### Shared field dictionary
[`field_catalog.FIELD_CATALOG`](../costflow/field_catalog.py) registers frozen
prefixes from [`DATA_DICTIONARY.md`](ui_redesign/DATA_DICTIONARY.md). Critical
distinction: **`scope_cost_code`** (canonical category) vs **`flow_cost_code`**
(source flow trace). Grid bridge: `views/grid_columns.standard_field_key_for_grid_key`.
## 7.6 Redesign phase map
Maps [`IMPLEMENTATION_PHASES.md`](ui_redesign/IMPLEMENTATION_PHASES.md) to code
and tests as historical implementation provenance. It is not an executable
release plan. The only current 2.2.2 execution authority is the master
Phase 0–9 plan; inline “Phase” comments in older modules likewise do not change
that state machine.
| Phase | Design doc(s) | Primary code | Primary tests |
| --- | --- | --- | --- |
| 0 | All `ui_redesign/*.md` | — | — |
| 1 | `SUPABASE_SCHEMA.md` | `db.py` | `test_db.py` |
| 2 | `DATA_DICTIONARY.md` | `field_catalog.py`, `grid_columns.py` | `test_field_catalog.py` |
| 3 | `DATA_DICTIONARY.md`, `SUPABASE_SCHEMA.md` | `master_data_sync.py`, `project_map.py` | `test_master_data_sync.py` |
| 4–6 | `FORMULAS_AND_LINEAGE.md`, `UI_ARCHITECTURE.md` | `services/project_views.py`, presenters, editing | `test_project_views.py`, smoke |
| 7 | `DATA_DICTIONARY.md`, `UI_ARCHITECTURE.md` | `project_budget_import.py` | `test_redesign_phase_7_8_9.py` |
| 8 | `FORMULAS_AND_LINEAGE.md`, `UI_ARCHITECTURE.md` | `analysis_views.py` | `test_redesign_phase_7_8_9.py` |
| 9 | `REPORTS.md` | `reports.py`, `report_browser.py` | `test_redesign_phase_7_8_9.py`, smoke |
| 10 | `PERMISSIONS.md` | `permissions.py` | `test_redesign_phase_10_13.py` |
| 11 | `SOURCE_VERSIONING.md`, `HEADLESS_BROWSER_REFRESH.md` | `source_versioning.py`, `source_ingestion.py` | `test_redesign_phase_10_13.py`, `test_source_ingestion.py` |
| 12 | `SPECIAL_MODULES.md` | `special_modules.py`, labor/contract/supplier dialogs | `test_redesign_phase_10_13.py`, smoke |
| 13 | `UI_ARCHITECTURE.md`, `PERMISSIONS.md` | `scoped_views.py`, `scoped_workbench_dialog.py` | `test_redesign_phase_10_13.py`, smoke |
| 14 | `UI_ARCHITECTURE.md`, `SPECIAL_MODULES.md` | `right_click_actions.py`, `grid_context_menu.py`, `grid_interaction.py` | `test_redesign_phase_14_15.py`, `test_grid_context_menu.py` |
| 15 | Release hardening | `db.py` idempotent schema repair | `test_redesign_phase_14_15.py` |
These rows do not authorize local shared-business runtime reachability or a
per-phase full quality gate. Current progress and acceptance are recorded only
in the Phase 0–9 master plan and its bound evidence.
### Supplier numbers and supplemented names

The cloud Supplier grid displays `vendor_number`, leaving an absent business
number blank. Its raw `vendor_id` and mutation entity remain the stable internal
identity. In flow recognition, automatically supplemented names cannot override
a standard supplier match, suggestion or ambiguity by matching themselves exactly. Unrelated
supplements and retained rename aliases remain available; index selection does
not merge, delete or rewrite master records or historical business ownership.
Master-data imports retain the original exact-name/alias identity index, so
recognition priority cannot transfer an existing supplemental UID to another master.
If that preference displaces a supplemental self-match with only a suggestion,
the candidate retains its review name and score without an effective owner UID.
The original payee stays in the unconfirmed supplier group until an explicit
alias or confirmation proves the identity. Manual owner overrides and unrelated
recognition paths retain their existing behavior.

### Pending write and name-directory reads

An unconfirmed write remains bound to its original account, organization and
idempotency key. A verified, unfiltered organization Project Info or Supplier
List may still load read-only when no project scope changes. This does not
advance the owner binding or resolve/replay the write. Actual owner transitions,
active editors and queued writes keep their original guards. The directory
continues to use normal snapshot validation and request-generation checks; a
cached result is not relabelled as current.

## 8. Project structure (auto-generated)
The block below is produced by `scripts/gen_docs.py` (run it after any code
change). It lists every cluster, module, and the class/function/method counts.
<!-- BEGIN AUTOGEN: structure -->

_Auto-generated by `scripts/gen_docs.py`. Do not edit this block by hand; re-run the script after code changes._

### Totals

| Metric | Count |
| --- | --- |
| Clusters (top-level areas) | 8 |
| Packages (dirs with `__init__.py`) | 11 |
| Modules (`.py` files) | 397 |
| Classes | 699 |
| Module-level functions | 2331 |
| Methods (functions inside classes) | 4529 |

### Cluster: `costflow (root)`

_Foundation / domain modules (package root)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/__init__.py` | 0 | 0 | 0 | Lark Downloader Pro v2 package. |
| `costflow/__main__.py` | 0 | 0 | 0 | Enable ``python -m costflow`` as an alternative to ``python CostFlow.py``. |
| `costflow/about_content.py` | 0 | 2 | 0 | 「软件信息」窗口的中英文内容(单一来源)。 |
| `costflow/amount_classifier.py` | 1 | 25 | 1 | Classify a payment row's amount split (item 1.⑭). |
| `costflow/constants.py` | 0 | 1 | 0 | Pure-data constants shared across the app. |
| `costflow/contract_engine.py` | 3 | 0 | 15 | Contract bookkeeping for the 科目视角 contract columns (Phase 5). |
| `costflow/cost_code.py` | 2 | 5 | 8 | Loader and resolver for ``Explanation of Scope 中英文.xlsx``. |
| `costflow/cost_code_display.py` | 1 | 3 | 1 | Pure Cost Code display formatting shared by every presentation path. |
| `costflow/cost_logic.py` | 1 | 17 | 1 | Shared cost-calculation rules for analysis views. |
| `costflow/cost_rollup.py` | 1 | 21 | 0 | Shared cost rollup helpers for all v2 grid views. |
| `costflow/db.py` | 31 | 5 | 279 | Legacy/migration SQLite schema plus the device-private settings store. |
| `costflow/deployment.py` | 0 | 0 | 0 | Desktop deployment and data identity, fixed for the life of the process. |
| `costflow/dynamic_cost.py` | 0 | 7 | 0 | 「是否计入动态」(include-in-dynamic) 规则 —— 唯一口径, 供成本汇总/供应商求和与列展示共用。 |
| `costflow/feature_map.py` | 1 | 1 | 1 | Canonical feature map for architecture refactors and handoff work. |
| `costflow/field_catalog.py` | 2 | 6 | 0 | Shared field catalog for the CostFlow UI/data redesign. |
| `costflow/filter_terms.py` | 0 | 4 | 0 | Shared parsing for user-entered filter terms. |
| `costflow/i18n_strings.py` | 0 | 3 | 0 | 界面词条表(大改造III req#4, E 批) —— ``key → {"zh", "en"}``。 |
| `costflow/loader.py` | 1 | 11 | 0 | Load ``Lark&Ramp_total`` into in-memory ``Record`` objects. |
| `costflow/locks.py` | 0 | 0 | 0 | Process-wide locks shared by the browser-automation / Excel-write workers. |
| `costflow/master_data_sync.py` | 5 | 17 | 8 | Master-data mirror sync and flow recognition cache services. |
| `costflow/paths.py` | 0 | 25 | 0 | Application-root path resolution and the standard project folders. |
| `costflow/project_addresses.py` | 1 | 3 | 3 | Extract site evidence from one source field at a time. |
| `costflow/project_map.py` | 10 | 37 | 36 | Project sheet loader + fuzzy address-to-Name resolver. |
| `costflow/schema.py` | 1 | 14 | 7 | Canonical physical schema for ``Lark&Ramp_total``. |
| `costflow/split_engine.py` | 6 | 3 | 65 | Hierarchical 一级 / 二级 / 三级 row engine (item 1, bullets ①–⑭). |
| `costflow/text_utils.py` | 0 | 17 | 0 | Pure text / record parsing helpers. |
| `costflow/ui_colors.py` | 1 | 0 | 0 | CostFlow 单元格「颜色设计语言」——全应用唯一颜色来源 + 图例。 |
| `costflow/unit_loader.py` | 0 | 1 | 0 | Unit dropdown loader (Phase 6.4). |

### Cluster: `costflow/app`

_Application shell: window wiring, bootstrap, legacy adapter._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/app/__init__.py` | 0 | 0 | 0 | Application-layer helpers used while ``CostFlow.py`` remains the entry point. |
| `costflow/app/bootstrap.py` | 0 | 3 | 0 | Dependency bootstrap for the CostFlow desktop app. |
| `costflow/app/legacy_adapter.py` | 0 | 6 | 0 | Compatibility bridge from v2 ``Record`` objects to legacy dict rows. |
| `costflow/app/main_window.py` | 1 | 4 | 167 | CostFlow desktop application window and entry point. |
| `costflow/app/signed_gui_acceptance.py` | 3 | 28 | 0 | Fail-closed signed-process GUI acceptance driver. |

### Cluster: `costflow/app/controllers`

_MainWindow controller mixins (one responsibility each)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/app/controllers/__init__.py` | 0 | 0 | 0 | Application controllers extracted from the CostFlow main window. |
| `costflow/app/controllers/analysis.py` | 1 | 0 | 170 | Summary views, data imports, AI analysis and UI language for the main window. |
| `costflow/app/controllers/authority_access.py` | 1 | 0 | 38 | Qt-thread-safe orchestration for online permissions and scoped authority reads. |
| `costflow/app/controllers/cloud_authority.py` | 6 | 55 | 208 | Main-window orchestration for fail-closed cloud business authority. |
| `costflow/app/controllers/download_controller.py` | 1 | 3 | 65 | Download workflow and row bridge for the main window. |
| `costflow/app/controllers/edit_history.py` | 1 | 0 | 32 | One personal cloud history across projects and views, with a local draft stack. |
| `costflow/app/controllers/edit_history_location.py` | 1 | 1 | 5 | Explicit history navigation without changing filters or replaying an edit. |
| `costflow/app/controllers/editing.py` | 6 | 1 | 84 | Cell-editing, split-row, contract and undo behavior for the main window. |
| `costflow/app/controllers/filtering.py` | 1 | 0 | 57 | Filtering, header-state and search behavior for the CostFlow main window. |
| `costflow/app/controllers/financial_ledger.py` | 1 | 0 | 22 | Project ledger entry, private local drafts and explicit cloud accounting. |
| `costflow/app/controllers/grid_controller.py` | 1 | 0 | 126 | Grid rendering, matrix mode and column-state behavior for the main window. |
| `costflow/app/controllers/grid_interaction.py` | 1 | 0 | 20 | Unified grid context menu, sort/filter channel wiring for MainWindow. |
| `costflow/app/controllers/independent_views.py` | 2 | 0 | 9 | Additional full workspaces with independent presentation and one login owner. |
| `costflow/app/controllers/navigation.py` | 1 | 1 | 42 | 导航控制器（大改造 Part1 Phase3 起）。 |
| `costflow/app/controllers/persistence.py` | 1 | 0 | 19 | Persistence, cache and local-save behavior for the CostFlow main window. |
| `costflow/app/controllers/project_mapping.py` | 1 | 0 | 28 | Project-mapping editor orchestration with all authority reads off the Qt thread. |
| `costflow/app/controllers/project_resolution.py` | 1 | 0 | 14 | Project- and vendor-resolution behavior for the CostFlow main window. |
| `costflow/app/controllers/refresh.py` | 1 | 7 | 54 | Lark / Ramp data-refresh orchestration for the main window. |
| `costflow/app/controllers/resource_retirement.py` | 0 | 2 | 0 | Deferred installed-client migration for retired private translation resources. |
| `costflow/app/controllers/source_data.py` | 3 | 0 | 15 | Controller seam for read-only cloud source-data inspection. |
| `costflow/app/controllers/source_status.py` | 1 | 0 | 11 | Last successful source refresh, shared through cloud metadata and SSE. |
| `costflow/app/controllers/supplier_recode.py` | 1 | 0 | 3 | Project supplier-code preview and the existing atomic cloud-edit terminal. |
| `costflow/app/controllers/workbook.py` | 1 | 0 | 33 | Workbook loading and v2-state initialization for the main window. |

### Cluster: `costflow/integrations`

_Browser-automation workers (Lark / Ramp / downloads)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/integrations/__init__.py` | 0 | 1 | 0 | Browser-automation / external-service integration workers. |
| `costflow/integrations/download.py` | 1 | 2 | 30 | Attachment/document download worker (Playwright). |
| `costflow/integrations/download_archive.py` | 0 | 2 | 0 | Copy one completed local download into its selected supplier directories. |
| `costflow/integrations/lark_api_capture.py` | 5 | 3 | 6 | Bounded full-table Bitable v1 capture into caller-owned, unpublished staging. |
| `costflow/integrations/lark_api_registry.py` | 3 | 2 | 7 | Disabled API sync configuration and approved source locations; no credentials. |
| `costflow/integrations/lark_budget_selection.py` | 0 | 6 | 0 | Reviewed workbook sheet scope used by discovery and publication qualification. |
| `costflow/integrations/lark_business_mapping.py` | 5 | 10 | 0 | Explicit offline business mappings; no grants, inferred schema or database writes. |
| `costflow/integrations/lark_document_links.py` | 2 | 5 | 0 | Bounded interpretation of approved Wiki nodes and project Budget Link values. |
| `costflow/integrations/lark_identity.py` | 0 | 8 | 0 | Desktop Lark parent/version wire contract; checked against server authority. |
| `costflow/integrations/lark_live_capture.py` | 2 | 2 | 10 | Live, read-only Lark source capture into caller-owned unpublished page sinks. |
| `costflow/integrations/lark_master_candidates.py` | 1 | 2 | 3 | Map complete, pinned Lark directory columns into existing master candidates. |
| `costflow/integrations/lark_nightly_collector.py` | 2 | 1 | 5 | Read all registered Lark roles into a bounded, caller-owned candidate sink. |
| `costflow/integrations/lark_read_transport.py` | 2 | 0 | 7 | Read-only Lark API transport using the existing server application identity. |
| `costflow/integrations/lark_refresh.py` | 7 | 0 | 52 | Lark bitable export workers (Speed Lark / Payment Lark). |
| `costflow/integrations/legacy_lark_ramp_transformer.py` | 0 | 9 | 0 |  |
| `costflow/integrations/native_approval_source.py` | 0 | 2 | 0 | Project only financial observations from registered native approval templates. |
| `costflow/integrations/original_form_evidence_binding.py` | 0 | 1 | 0 | Pure binding of complete, registered, allowlisted original-form observations. |
| `costflow/integrations/original_form_input_status.py` | 1 | 3 | 1 | Pure original-form input checks, shared by recognition and receipt reporting. |
| `costflow/integrations/original_form_projection.py` | 0 | 1 | 0 | Server-side allowlist projection before raw pages leave the approved source host. |
| `costflow/integrations/payment_details.py` | 1 | 1 | 0 | Select one Payment detail bundle by the source Level, for every ingestion path. |
| `costflow/integrations/payment_original_source.py` | 2 | 3 | 2 | Offline minimal original Payment form decoding; no identity rekeying or writes. |
| `costflow/integrations/ramp_canonical.py` | 3 | 15 | 6 | Header-driven canonical Ramp row parsing and multiset identity. |
| `costflow/integrations/ramp_refresh.py` | 1 | 0 | 73 | Ramp transactions export worker. |
| `costflow/integrations/sfh_contract_mapping.py` | 1 | 6 | 2 | Read-only SFH contract candidates bound to the captured source schema. |
| `costflow/integrations/source_flow_evidence.py` | 0 | 3 | 0 | One original-form evidence adapter for server, client, and export recognition. |
| `costflow/integrations/source_ingestion.py` | 1 | 55 | 1 | Prepare source artifacts for cloud import. |
| `costflow/integrations/speed_original_source.py` | 2 | 4 | 2 | Read-only schema-bound original Speed forms, outside the frozen transformer. |

### Cluster: `costflow/workers`

_Background QThread workers (load / split / AI / ledger / recalc)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/workers/__init__.py` | 0 | 0 | 0 | Thin Qt worker wrappers used by the CostFlow application shell. |
| `costflow/workers/ai_cost_worker.py` | 2 | 0 | 5 | 「AI 分析此流程造价」后台 worker(owner 大改造III, P4·2026-06-25)。 |
| `costflow/workers/budget_import_selection_worker.py` | 1 | 0 | 2 | Cancellable, local-only budget discovery before creating an upload lifecycle. |
| `costflow/workers/business_api_read_worker.py` | 6 | 0 | 21 | Generation-guarded background reads for Business API models. |
| `costflow/workers/business_api_source_import_worker.py` | 2 | 0 | 20 | Qt worker for an explicit Business API source-import lifecycle. |
| `costflow/workers/cloud_ai_result_worker.py` | 1 | 0 | 3 | Qt worker for cloud-authoritative AI result lifecycle operations. |
| `costflow/workers/cloud_runtime_worker.py` | 6 | 1 | 25 | Cancelable Qt workers for authoritative cloud snapshots, mutations and jobs. |
| `costflow/workers/cloud_session.py` | 1 | 0 | 6 | Background login/session registration worker for the cloud gate. |
| `costflow/workers/contract_proposal_worker.py` | 1 | 0 | 2 | Bounded non-blocking official proposal resolution, never logs signed URLs. |
| `costflow/workers/edit_history_worker.py` | 1 | 0 | 3 | Keep history HTTP and durable retry IO away from the GUI thread. |
| `costflow/workers/financial_ledger_worker.py` | 1 | 0 | 3 | Cancellable ledger parsing/comparison and explicit accounting operations. |
| `costflow/workers/grid_build_worker.py` | 1 | 0 | 4 | 网格行后台构建 worker(卡顿根治 P1·异步)。 |
| `costflow/workers/import_worker.py` | 0 | 0 | 0 | Retired Phase 9 data-source import worker module. |
| `costflow/workers/lark_login.py` | 1 | 1 | 3 | System-browser Lark login; only a transaction secret and CostFlow receipt reach Qt. |
| `costflow/workers/permission_profile_worker.py` | 4 | 0 | 14 | Guarded Qt workers for cloud permission-profile administration. |
| `costflow/workers/recalc_worker.py` | 0 | 0 | 0 | Retired workbook recalculation worker module. |
| `costflow/workers/resource_retirement_worker.py` | 1 | 0 | 3 | Hash and retire old private bundle files outside the GUI thread. |
| `costflow/workers/source_data_read_worker.py` | 1 | 0 | 3 | Cancellable off-UI-thread source-data reads. |
| `costflow/workers/split_worker.py` | 1 | 0 | 4 | Bulk auto-split + cache-persist worker for the v2 pipeline. |
| `costflow/workers/supplier_import_preview_worker.py` | 1 | 0 | 2 | Read a bounded local supplier header preview without blocking the desktop. |

### Cluster: `costflow/services`

_Service layer (verified cache, AI, cloud, ledger, local preferences)._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/services/__init__.py` | 0 | 0 | 0 |  |
| `costflow/services/_retirement_windows.py` | 2 | 6 | 0 | Windows handle-bound deletion for the former private translation bundle. |
| `costflow/services/ai_cost_analysis.py` | 1 | 19 | 0 | 云端 AI 造价分析 —— 后端纯逻辑(owner 大改造III, 2026-06-24; 金额口径返工 2026-06-25)。 |
| `costflow/services/ai_cost_log.py` | 0 | 3 | 0 | AI 造价分析诊断日志(owner 真机报障·2026-06-26)。 |
| `costflow/services/analysis_views.py` | 3 | 7 | 15 | Unified analysis presenters for the UI redesign. |
| `costflow/services/audit_sync.py` | 1 | 1 | 5 | 审计账上云 (审计重做 Step2) —— 让各台机器**汇总全员**的改动记录(含单元格历史)。 |
| `costflow/services/bounded_json.py` | 2 | 3 | 3 | Bound JSON encoder allocations without copying complete datasets. |
| `costflow/services/browser_runtime.py` | 0 | 5 | 0 | Playwright 浏览器内核解析 —— 让 Lark/Ramp 抓取在「打包件没带 chromium」时也能跑。 |
| `costflow/services/budget_import.py` | 1 | 11 | 0 | Strict Budget CSV/Excel import. |
| `costflow/services/budget_import_selection.py` | 3 | 5 | 8 | Explicit workbook choices; local discovery never becomes financial authority. |
| `costflow/services/budget_recognition.py` | 1 | 23 | 2 | Dictionary-based Cost Code recognition for project-budget rows (Feature 2). |
| `costflow/services/budget_workbook_reader.py` | 3 | 11 | 5 | Bounded XLSX acquisition for budget scans and explicitly selected imports. |
| `costflow/services/business_api_client.py` | 9 | 11 | 62 | Desktop client for the CostFlow business API. |
| `costflow/services/business_api_master_mutations.py` | 11 | 3 | 76 | Desktop adapters for business-api-backed master-data mutations. |
| `costflow/services/business_api_read_cache.py` | 6 | 4 | 20 | Encrypted, independent cache for Business API read-model payloads. |
| `costflow/services/business_api_read_models.py` | 9 | 77 | 0 | Desktop-side helpers for business API read-model adoption. |
| `costflow/services/business_api_reports.py` | 3 | 9 | 0 | Desktop helpers for storing generated reports in the business API. |
| `costflow/services/business_api_source_imports.py` | 5 | 5 | 31 | Desktop adapters for business-api-backed source file imports. |
| `costflow/services/business_collections.py` | 0 | 5 | 0 | Organization business rows and their portable, content-bound directories. |
| `costflow/services/business_edit_service.py` | 1 | 4 | 3 | Cloud-ready envelopes for explicit business edits. |
| `costflow/services/business_edition_crypto.py` | 0 | 15 | 0 | Authenticated, random-access release data. Decrypt only the requested record. |
| `costflow/services/business_record_sync.py` | 1 | 2 | 10 | Keep changed organization records in a local encrypted SQLite transaction. |
| `costflow/services/cache.py` | 1 | 3 | 3 | Device presentation preferences; no business backups or recovery. |
| `costflow/services/cache_coordinator.py` | 3 | 6 | 10 | Unified presenter / view cache with revision-based invalidation. |
| `costflow/services/cert_installer.py` | 0 | 3 | 0 | 自签代码签名 CA 检测 + 安装到用户机信任库. |
| `costflow/services/cloud.py` | 6 | 9 | 100 | Supabase cloud sync + auth (item 13). |
| `costflow/services/cloud_ai.py` | 6 | 8 | 19 | 客户端 → AI 网关 调用层(大改造III F·req1/5)。 |
| `costflow/services/cloud_ai_result_authority.py` | 3 | 14 | 8 | Cloud-authoritative persistence for shared AI cost-analysis results. |
| `costflow/services/cloud_diagnostics.py` | 0 | 29 | 0 | Best-effort cloud diagnostics for the Phase 9 business API client. |
| `costflow/services/cloud_dropdown_candidates.py` | 2 | 13 | 0 | Typed cloud dropdown candidates shared by snapshot assembly and the Qt client. |
| `costflow/services/cloud_financial_display.py` | 2 | 25 | 0 | Pure binding from one verified cloud snapshot to every financial surface. |
| `costflow/services/cloud_migration_bundle_verify.py` | 2 | 7 | 1 | Verify cloud-migration export bundle integrity from its manifest. |
| `costflow/services/cloud_migration_compare.py` | 3 | 5 | 1 | Compare full-cloud migration export bundles for cutover review. |
| `costflow/services/cloud_migration_cutover_evidence.py` | 2 | 6 | 1 | Compose full-cloud cutover evidence from readiness and bundle artifacts. |
| `costflow/services/cloud_migration_cutover_packet.py` | 1 | 3 | 1 | Build a final full-cloud cutover packet from repo artifacts plus operator evidence. |
| `costflow/services/cloud_migration_export.py` | 2 | 5 | 1 | One-time SQLite export bundle for full-cloud migration. |
| `costflow/services/cloud_migration_readiness.py` | 4 | 16 | 2 | Cloud-migration readiness diagnostics for the local SQLite cache. |
| `costflow/services/cloud_runtime.py` | 24 | 40 | 167 | Single cloud-authority runtime used by every desktop business view. |
| `costflow/services/cloud_view_authority.py` | 3 | 9 | 15 | Fail-closed desktop authority state for the fourteen business views. |
| `costflow/services/conflict_resolution.py` | 0 | 5 | 0 | Explicit conflict resolution actions for cloud-authoritative sync. |
| `costflow/services/contract_cost_shares.py` | 1 | 3 | 0 | Validate persisted contract shares for both financial and native view consumers. |
| `costflow/services/contract_display.py` | 0 | 4 | 0 | Readable contract labels without changing the stored attribution identity. |
| `costflow/services/contract_index.py` | 2 | 8 | 5 | 合同口径(owner 2026-06-20): 合同台账 → 识别索引(叶子码 + 识别供应商名称 + 承诺额)。纯函数, 无 Qt。 |
| `costflow/services/contract_ledger_import.py` | 0 | 13 | 0 | 合同台账导入(owner #1): 识别 sheet 的表头行 + 列 → 解析合同头行。 |
| `costflow/services/contract_ledger_split.py` | 1 | 5 | 0 | 合同台账两层嵌套拆分（动态成本大改造 II, R1）— 纯函数, 无 Qt / 无 DB。 |
| `costflow/services/contract_manual_migration.py` | 4 | 4 | 0 | Pure preservation plan for manual choices during contract-ledger replacement. |
| `costflow/services/contract_matching.py` | 3 | 12 | 1 | 动态成本大改造 M4: 合同匹配引擎（纯函数, 无 Qt / 无 DB）。 |
| `costflow/services/contract_override_state.py` | 0 | 4 | 0 | Read recoverable manual-contract state without changing stored choices. |
| `costflow/services/contract_source_allocation.py` | 5 | 14 | 1 | Source-bound contract eligibility and conserved flow allocation, without I/O. |
| `costflow/services/contract_source_dedup.py` | 1 | 4 | 0 | Deterministic duplicate classification for a complete mapped source capture. |
| `costflow/services/contract_source_links.py` | 0 | 4 | 0 | Source-record navigation, deliberately separate from attachment links. |
| `costflow/services/contract_source_records.py` | 0 | 10 | 0 | Persistable source-contract evidence shared by import and cost consumers. |
| `costflow/services/correctness_oracle.py` | 2 | 7 | 1 | 正确性裁判 (correctness oracle) —— 卡顿提速的「分毫不差」守门人。 |
| `costflow/services/cost_code_override_service.py` | 1 | 6 | 10 | Project-scoped cost-code pending override persistence. |
| `costflow/services/cost_code_utils.py` | 0 | 7 | 0 | Shared helpers for importing and validating cost-code shaped values. |
| `costflow/services/cost_report_charts.py` | 0 | 11 | 0 | 成本报告图表渲染 —— 大改造III D-M2c。 |
| `costflow/services/cost_report_data.py` | 0 | 19 | 0 | 成本报告聚合数据层 —— 大改造III D-M2b。 |
| `costflow/services/cost_report_html.py` | 0 | 27 | 0 | 成本报告 HTML 渲染 —— 大改造III D。 |
| `costflow/services/cost_snapshot.py` | 0 | 12 | 0 | 成本拍照(snapshot)装配 —— 大改造III D-M1a。 |
| `costflow/services/cost_summary_detail.py` | 0 | 4 | 0 | Level-one cost comparison using published subject facts and project areas. |
| `costflow/services/currency.py` | 1 | 3 | 0 | Single organization-level currency authority for CostFlow business data. |
| `costflow/services/doc_intelligence/__init__.py` | 0 | 0 | 0 | 文档智能 —— 纯函数件(大改造III F; 2026-06-24 瘦身)。 |
| `costflow/services/doc_intelligence/ai_cost_match.py` | 0 | 8 | 0 | 文档智能 —— AI 按「科目释义」逐行配 Cost Code(owner 2026-06-18 拍板)。 |
| `costflow/services/doc_intelligence/dispatch.py` | 1 | 2 | 0 | 文档智能 —— 三类分流(大改造III F, owner 流水线图)。 |
| `costflow/services/doc_intelligence/extract.py` | 1 | 8 | 0 | 文档智能 —— 文字抽取纯函数(大改造III F; 2026-06-24 瘦身)。 |
| `costflow/services/doc_intelligence/schema.py` | 4 | 5 | 0 | 文档智能 —— 统一结构化 schema + **代码做算术**校验(大改造III F)。 |
| `costflow/services/doc_intelligence/vision_eye.py` | 1 | 4 | 3 | 云视觉"眼睛"(大改造III F·req1; 2026-06-24 瘦身)。 |
| `costflow/services/download_selection.py` | 1 | 3 | 4 | Local visible-row selection and one-fetch/multiple-supplier download plans. |
| `costflow/services/edit_history_pending.py` | 1 | 0 | 18 | Encrypted, account-scoped retry identity for an uncertain history request. |
| `costflow/services/edit_history_protocol.py` | 0 | 1 | 0 | Validate the bounded public personal history response. |
| `costflow/services/error_guard.py` | 1 | 11 | 1 | Global exception guard for the PyQt application. |
| `costflow/services/excel_safe_read.py` | 0 | 6 | 0 | 健壮的 xlsx 读取(修复批·条3) —— openpyxl.load_workbook 的容错封装。 |
| `costflow/services/excel_workbook_export.py` | 4 | 5 | 0 | 所见即所得带样式工作簿导出 (大改造III B2a)。 |
| `costflow/services/failed_leaf_recovery.py` | 0 | 5 | 0 | Explicit failed manual remarks only; no inference or submission. |
| `costflow/services/filter_synonyms.py` | 0 | 8 | 0 | 中→英筛选同义词（动态成本大改造 II, 需求 R14）。 |
| `costflow/services/financial_contract.py` | 1 | 10 | 1 | One revision-bound financial definition shared by every runtime view. |
| `costflow/services/financial_ledger.py` | 4 | 14 | 4 | Recipient-level ledger reconciliation shared by local preview and the API. |
| `costflow/services/financial_ledger_adjustments.py` | 1 | 3 | 0 | Source-preserving payment overrides and explicit reimport conflict review. |
| `costflow/services/financial_ledger_candidates.py` | 0 | 3 | 0 | Content binding for the existing ledger dialog's read-only candidates. |
| `costflow/services/financial_ledger_decisions.py` | 1 | 10 | 3 | Private, versioned ledger decisions; never writes or prepares cloud accounting. |
| `costflow/services/financial_ledger_draft.py` | 1 | 0 | 4 | Account/project scoped encrypted ledger drafts on this desktop only. |
| `costflow/services/financial_ledger_export.py` | 0 | 4 | 0 | One ledger review snapshot rendered by the shared workbook exporter. |
| `costflow/services/financial_ledger_import.py` | 2 | 3 | 0 | Local-only, range-bound Excel ledger parsing; never evaluates formulas. |
| `costflow/services/financial_ledger_limits.py` | 1 | 3 | 0 | Shared limits for local ledger analysis and its bounded accounting upload. |
| `costflow/services/flow_block_cache.py` | 1 | 14 | 0 | FLOW bucket persistence inside the existing verified-cache transaction. |
| `costflow/services/flow_bucket_hash.py` | 3 | 13 | 17 | Versioned complete-row hashes with copy-on-write updates to 256 buckets. |
| `costflow/services/flow_bundle.py` | 2 | 12 | 0 | Strict streaming reader for the complete FLOW gzip NDJSON protocol. |
| `costflow/services/flow_cache_frame.py` | 1 | 2 | 5 | Authenticated local FLOW data frames with Windows user-protected data keys. |
| `costflow/services/flow_column_values.py` | 5 | 3 | 50 | Immutable FLOW values sharing field positions across complete-build rows. |
| `costflow/services/flow_edit_routes.py` | 0 | 2 | 0 | Lossless, construction-scoped sharing of existing FLOW edit descriptors. |
| `costflow/services/flow_identity.py` | 2 | 11 | 0 | R1 流程身份迁移(重导取数正确性·缺口A·owner D7) —— 无单号流程改金额/详情致"指纹身份"变时, 别丢用户手改。 |
| `costflow/services/flow_prepared_block.py` | 0 | 2 | 0 | Local FLOW block representation preserving immutable column and edit layouts. |
| `costflow/services/flow_prepared_metadata.py` | 2 | 6 | 15 | Lossless storage for repeated immutable values in a prepared FLOW metadata head. |
| `costflow/services/flow_ready_grid.py` | 7 | 4 | 61 | Direct display columns and private edit materialization for a verified complete FLOW. |
| `costflow/services/flow_row_profiles.py` | 1 | 6 | 3 | Bounded, data-only shared descriptions for optional FLOW row encoding v4. |
| `costflow/services/flow_row_store.py` | 7 | 5 | 57 | Immutable FLOW values, shared column layouts and verified delta candidates. |
| `costflow/services/flow_search_projection.py` | 2 | 5 | 5 | Normalized display cells for the complete local FLOW search surface. |
| `costflow/services/flow_selection_index.py` | 1 | 1 | 5 | Resolve selections between pristine grouped FLOW result sets by row identity. |
| `costflow/services/formula_engine.py` | 2 | 8 | 0 | Lightweight Excel-style formula evaluator for the 预算栏 (Phase 6.3). |
| `costflow/services/full_cloud_cutover.py` | 6 | 13 | 1 | Fail-closed planning for the one-time local-to-cloud authority cutover. |
| `costflow/services/full_cloud_cutover_apply.py` | 6 | 16 | 6 | Fail-closed planning and parity checks for the 2.2.2 authority cutover. |
| `costflow/services/grid_amounts.py` | 0 | 7 | 0 | Pure business-amount identity and parsing rules for grid projections. |
| `costflow/services/grid_clipboard.py` | 1 | 1 | 0 | Span-aware clipboard serialization for the dynamic grid. |
| `costflow/services/grid_filter_sort.py` | 1 | 10 | 0 | Pure header filter/sort helpers shared by main and scoped grids. |
| `costflow/services/header_filter_spec.py` | 1 | 4 | 4 | Qt-free header filter specification shared by grid services and views. |
| `costflow/services/i18n.py` | 1 | 13 | 16 | 界面中英切换(大改造III req#4, E 批) —— 轻量 JSON 词条机制(非 Qt .ts/.qm)。 |
| `costflow/services/indicator_views.py` | 0 | 11 | 0 | 指标分析(需求3)数据层 —— 大改造III C2。 |
| `costflow/services/link_opening.py` | 2 | 8 | 0 | Fast opening of links already persisted in authoritative cloud projections. |
| `costflow/services/local_rescue_service.py` | 1 | 5 | 14 | Retired local unsynced-data rescue workflow. |
| `costflow/services/manual_remark_protocol.py` | 0 | 4 | 0 | Stable manual remark identity and fresh-read verification. |
| `costflow/services/master_data_edit.py` | 11 | 5 | 8 | 主数据(标准项目 / 标准供应商)编辑的纯逻辑 + Excel 导入封装。 |
| `costflow/services/mirror_write.py` | 0 | 15 | 0 | 同步重做 集中写入闸 (gated mirror upsert) —— 没变就不写、不入队、不重盖时间章。 |
| `costflow/services/mutation_receipt_query.py` | 0 | 1 | 0 | Hash original input locally; receipt polls never carry editable values. |
| `costflow/services/off_process_cost.py` | 0 | 7 | 0 | 无流程成本(off-process cost) → 虚拟流程合成。 |
| `costflow/services/off_process_payment_edit.py` | 0 | 1 | 0 | Prepare payment edits for the existing acknowledged desktop mutation queue. |
| `costflow/services/original_form_batches.py` | 0 | 2 | 0 | Shared bounded original-form continuation rules for desktop and server. |
| `costflow/services/original_form_continuation.py` | 0 | 1 | 0 | Continue original-form verification in the existing import worker, with receipts. |
| `costflow/services/original_form_input_summary.py` | 0 | 5 | 0 | Read original-form receipt metadata without granting write or match authority. |
| `costflow/services/outbox_triggers.py` | 0 | 6 | 0 | 已退休的本地 SQLite outbox/CDC 生成器，仅供迁移和历史测试。 |
| `costflow/services/outline.py` | 0 | 2 | 0 | Excel/WPS 式大纲折叠的纯逻辑 (大改造III B1, 从 budget_sheet 抽出复用)。 |
| `costflow/services/package_content.py` | 0 | 4 | 0 | Versioned Windows package content identity, independent of ZIP container bytes. |
| `costflow/services/packaged_business_database.py` | 1 | 9 | 3 | Read an installed organization's business edition without a network dependency. |
| `costflow/services/packaged_flow.py` | 0 | 3 | 0 | Verified, independently readable FLOW pages stored with the business edition. |
| `costflow/services/payment_timeline.py` | 1 | 10 | 0 | 付款视角(需求1)按月支付金额聚合 —— 大改造III Batch C 数据层。 |
| `costflow/services/pdf_render.py` | 0 | 2 | 0 | PDF 栅格化 —— 从已删的 doc_intelligence/ocr.py 抢救出的纯 pymupdf 实现。 |
| `costflow/services/pending_edit.py` | 1 | 6 | 0 | Durable identity for an uncertain interactive edit, shared with history moves. |
| `costflow/services/perf_log.py` | 0 | 4 | 0 | 性能日志落盘(卡顿根治·真实条件取证)。 |
| `costflow/services/permission_contract.py` | 0 | 1 | 0 | Cloud-safe CostFlow role and operation identifiers. |
| `costflow/services/permissions.py` | 4 | 4 | 21 | Local Supabase Auth and permission abstractions for the UI redesign. |
| `costflow/services/ports.py` | 18 | 0 | 22 | Repository and use-case port contracts for cloud-migration prep. |
| `costflow/services/postgres_cutover_target.py` | 1 | 10 | 20 | Transactional PostgreSQL target for the one-time 2.2.2 authority cutover. |
| `costflow/services/profile_snapshot_delta.py` | 0 | 3 | 0 | Exact-hash, display-only row patches for published project grids. |
| `costflow/services/project_area_import.py` | 0 | 5 | 0 | 项目面积导入(owner #2 / M8): 解析「竖排」面积表 → 按 Project 列聚合到标准项目。 |
| `costflow/services/project_block_cache.py` | 0 | 5 | 0 | Project content buckets written inside the existing cache transaction. |
| `costflow/services/project_bucket_hash.py` | 2 | 17 | 4 | Stable project content nodes for complete and incremental publication. |
| `costflow/services/project_budget_import.py` | 6 | 9 | 6 | Project-level budget import service for the UI redesign. |
| `costflow/services/project_budget_projection.py` | 1 | 16 | 0 | Pure project-budget row normalization and contribution rules. |
| `costflow/services/project_budget_workbook.py` | 1 | 23 | 11 | Thin service for the 项目预算 工作簿 import wizard + Excel-faithful render (Feature 2). |
| `costflow/services/project_directory.py` | 0 | 2 | 0 | The verified Project Info directory supplies identities and display labels. |
| `costflow/services/project_export.py` | 0 | 2 | 0 | #15 导出项目层级表(owner 2026-06-19): 每个选中项目 → 一个多-sheet Excel。 |
| `costflow/services/project_fact_layout.py` | 0 | 2 | 0 | Lossless ordering metadata for canonical project content buckets. |
| `costflow/services/project_fact_payment.py` | 0 | 18 | 0 | Desktop payment periods built only from published dated cost facts. |
| `costflow/services/project_fact_snapshot.py` | 0 | 2 | 0 | Normalize local project displays without inventing server mutation authority. |
| `costflow/services/project_fact_store.py` | 1 | 1 | 7 | Immutable complete project facts with reusable content and identity indexes. |
| `costflow/services/project_fact_views.py` | 0 | 31 | 0 | Local views over published project facts; no database or source recognition. |
| `costflow/services/project_facts.py` | 1 | 17 | 0 | Versioned, JSON-only project facts shared by publishers and local displays. |
| `costflow/services/project_filter_logic.py` | 0 | 1 | 0 | 项目筛选（按「识别项目名称」叶子级）纯逻辑助手。 |
| `costflow/services/project_restore.py` | 2 | 12 | 0 | 按项目数据恢复(救命功能·owner 第1问·计划 §5/§5.5)—— **只读预览**引擎。 |
| `costflow/services/project_restore_apply.py` | 2 | 14 | 0 | 按项目数据恢复(救命功能·owner 第1问·计划 §5/§5.5)—— **写回**引擎(末步前向写)。 |
| `costflow/services/project_views.py` | 12 | 39 | 37 | Project-level presenters and edit services for the UI redesign. |
| `costflow/services/queued_edits.py` | 0 | 3 | 0 | Bounded local proposals; no authority to replay a stored edit. |
| `costflow/services/raw_file_import_client.py` | 8 | 11 | 28 | Streaming raw-body client for the authorization-first import endpoint. |
| `costflow/services/reconcile.py` | 2 | 9 | 4 | 同步对账 (硬化 C) —— 比对本机与云端每张镜像表的行数, 让「悄悄对不上」看得见。 |
| `costflow/services/reimport_conflicts.py` | 1 | 6 | 0 | R2 重导取数正确性·缺口B —— 源改 vs 用户手改 冲突分诊(owner D6)。 |
| `costflow/services/report_export.py` | 0 | 4 | 0 | Cost report export helpers for preview/PDF/Word parity. |
| `costflow/services/repository_adapters.py` | 9 | 5 | 29 | Retired SQLite business adapters retained for migration and tests only. |
| `costflow/services/request_deadline.py` | 1 | 2 | 0 | Hard wall-clock deadlines for synchronous network operations. |
| `costflow/services/retained_recognition.py` | 0 | 2 | 0 | Preserve pre-retirement codes while the original recognition inputs agree. |
| `costflow/services/retired_translation_resources.py` | 1 | 6 | 0 | Retire only hash-bound files from CostFlow's former private translation bundle. |
| `costflow/services/reviewed_contract_lots.py` | 1 | 6 | 3 | Server-installed, content-pinned supplementary lot registry. No client authority. |
| `costflow/services/right_click_actions.py` | 11 | 14 | 13 | Unified right-click selection and action services for the UI redesign. |
| `costflow/services/runtime_presentation.py` | 2 | 43 | 0 | Strict, transport-neutral presentation rows for cloud business snapshots. |
| `costflow/services/scalar_edit_delta.py` | 2 | 17 | 0 | Verify committed scalar patches without treating a partial view as complete. |
| `costflow/services/scalar_flow_delta.py` | 1 | 5 | 0 | Verify and assemble scalar FLOW successors over a complete local baseline. |
| `costflow/services/scope_status_summary.py` | 1 | 12 | 0 | Revision-bound fixed status summary identity for one runtime scope. |
| `costflow/services/scoped_views.py` | 3 | 3 | 13 | Scope filtering services for independent CostFlow windows. |
| `costflow/services/session.py` | 1 | 0 | 4 | Session identity — the single source of truth for "who is acting" (Phase 1 登录). |
| `costflow/services/single_instance.py` | 1 | 13 | 7 | Single-instance guard — at most one CostFlow process per machine + user. |
| `costflow/services/snapshot_parts.py` | 0 | 7 | 0 | Read changed parts of an authoritative JSON publication by content digest. |
| `costflow/services/source_data_read.py` | 1 | 2 | 5 | Desktop client facade for cloud-authoritative source-data inspection. |
| `costflow/services/source_delta.py` | 1 | 5 | 7 | Desktop encoding for source.delta.v1; server always verifies supplied hashes. |
| `costflow/services/source_delta_wire.py` | 1 | 2 | 0 | Lossless bounded transport for a single atomic source delta commit. |
| `costflow/services/source_flow_delta.py` | 0 | 4 | 0 | Assemble source-import FLOW successors without downloading complete rows. |
| `costflow/services/source_flow_details.py` | 1 | 8 | 1 | Read original source transactions into conserved, source-bound flow details. |
| `costflow/services/source_import_contract.py` | 0 | 1 | 0 | Pure validation for Ramp-only source import request fields. |
| `costflow/services/source_refresh.py` | 2 | 1 | 9 | One automatic browser export, coordinated before collection through commit. |
| `costflow/services/source_values.py` | 1 | 2 | 0 | Acquisition-independent value presence and explicit manual ownership. |
| `costflow/services/source_versioning.py` | 0 | 4 | 0 |  |
| `costflow/services/split_cache.py` | 2 | 24 | 18 | Persistent split-row cache (Phase 1.5). |
| `costflow/services/supplier_identity.py` | 0 | 2 | 0 | Build one supplier resolver with unambiguous retained spelling aliases. |
| `costflow/services/supplier_import_mapping.py` | 0 | 2 | 0 | Shared, explicit supplier column selection; original workbook bytes stay intact. |
| `costflow/services/supplier_recode.py` | 0 | 2 | 0 | Preview supplier defaults against a complete, published project subject view. |
| `costflow/services/supplier_retirement.py` | 0 | 2 | 0 | Plan the one-time roster merge without changing existing supplier choices. |
| `costflow/services/supplier_scope_codes.py` | 0 | 3 | 0 | Supplier scope suggestions and exact dictionary validation, without writes. |
| `costflow/services/sync_contracts.py` | 2 | 0 | 1 | Shared sync mutation contracts. |
| `costflow/services/sync_driver.py` | 1 | 0 | 9 | 已退休的 ``SyncEngine`` 驱动，仅供迁移、回滚和历史测试。 |
| `costflow/services/sync_engine.py` | 2 | 1 | 30 | 已退休的本地同步引擎，仅保留给迁移、回滚和历史测试。 |
| `costflow/services/time_format.py` | 0 | 2 | 0 | 全软件统一时间口径(owner 2026-06-23, bug D3)。 |
| `costflow/services/ui_language_preferences.py` | 0 | 2 | 0 | One-time English default for new and upgraded device preferences. |
| `costflow/services/ui_responsiveness.py` | 2 | 0 | 4 | Bounded event-loop responsiveness measurements for the cloud desktop runtime. |
| `costflow/services/update_apply.py` | 1 | 13 | 1 | Phase 6 自动增量更新 —— 下载 / 解压 / 换码 / 重启(副作用层, 架在纯逻辑 ``updater.py`` 之上)。 |
| `costflow/services/update_checker.py` | 2 | 4 | 8 | 硬化 A4 自动更新检查 —— 启动后台问一下服务器「有没有新版 / 本机还受不受支持」, 全程工作线程。 |
| `costflow/services/updater.py` | 1 | 7 | 0 | Phase 6 自动更新 —— 比对版本 / 解析清单 / 校验下载(纯逻辑, 不碰 UI、不发网络, 可离线单测)。 |
| `costflow/services/use_cases/__init__.py` | 0 | 0 | 0 | First-batch use cases for pre-cloud architecture refactor. |
| `costflow/services/use_cases/base.py` | 1 | 0 | 0 | Shared use-case result types. |
| `costflow/services/use_cases/conflict_resolution.py` | 1 | 1 | 3 | Conflict resolution use case. |
| `costflow/services/use_cases/project_master_edit.py` | 2 | 3 | 5 | Project master edit use case. |
| `costflow/services/use_cases/sync_status.py` | 1 | 1 | 2 | Sync status summary use case. |
| `costflow/services/use_cases/vendor_master_edit.py` | 2 | 2 | 7 | Vendor master edit use case. |
| `costflow/services/velopack_bridge.py` | 8 | 28 | 2 | Velopack 桥接层 — 把 vpk CLI + Update.exe 包装成 CostFlow 用得舒服的 Python API. |
| `costflow/services/vendor_scope_import.py` | 2 | 1 | 3 | 供应商「承包范围」导入的名称匹配规划(修复批 条4) —— 纯函数, 无 Qt / 无 openpyxl。 |
| `costflow/services/waiting_draft_recovery.py` | 0 | 2 | 0 | Recover only explicitly unsent proposals; never replay journal deliveries. |

### Cluster: `costflow/views`

_Reusable PyQt widgets, dialogs and the data grid._

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/views/__init__.py` | 0 | 0 | 0 | Shared view helpers. |
| `costflow/views/account_dialogs.py` | 2 | 1 | 10 | Account self-service dialogs (Phase 2 用户管理). |
| `costflow/views/ai_cost_analysis_dialog.py` | 1 | 2 | 23 | 「AI 分析此流程造价」确认窗(owner 大改造III, P4·2026-06-25)。 |
| `costflow/views/ai_cost_batch_dialog.py` | 2 | 2 | 15 | 批量「AI 分析流程造价」选流程窗 + 可重开的汇总窗(owner 大改造III, P4.2·2026-06-25)。 |
| `costflow/views/ai_gateway_admin_dialog.py` | 1 | 0 | 8 | 超级管理员「AI 设置」面板 (AI额度批 M3c) —— 换供应商/模型 + 输入各家 API key(打码) + 看默认额度。 |
| `costflow/views/ai_quota_dialog.py` | 1 | 0 | 7 | 每用户「AI 额度」对话框 (AI额度批 M3b) —— 超管给某人设 云端 AI 的 日/月 调用上限 + 看用量。 |
| `costflow/views/app_widgets.py` | 8 | 1 | 75 | Widget, dialog and table-model classes used by the CostFlow app shell. |
| `costflow/views/budget_detail_dialog.py` | 1 | 3 | 5 | 科目视角重做 Step 3(owner 2026-06-13): 右键「查看该码预算明细」只读弹窗。 |
| `costflow/views/budget_diagnostics.py` | 1 | 0 | 3 | Source-bound budget contribution inspection; never guesses erroneous cells. |
| `costflow/views/budget_import_selection_dialog.py` | 2 | 0 | 24 | Explicit project/version/amount/summary choices before any budget upload. |
| `costflow/views/budget_sheet.py` | 3 | 4 | 67 | Per-project budget sheet widget for the 项目预算 工作簿 (Feature 2). |
| `costflow/views/budget_workbook.py` | 7 | 3 | 58 | 项目预算 工作簿视角 (Feature 2). |
| `costflow/views/cell_history_dialog.py` | 1 | 1 | 2 | 单元格历史查看对话框 (右键 →「查看单元格历史」)。 |
| `costflow/views/change_log_dialog.py` | 1 | 3 | 7 | 条23 修改记录与恢复对话框 (主数据工具条「查看修改记录…」)。 |
| `costflow/views/close_confirmation.py` | 1 | 1 | 2 | Language-complete application close confirmation dialog. |
| `costflow/views/cloud_directory_columns.py` | 0 | 1 | 0 | Directory columns declared by a verified cloud snapshot, never local business cache. |
| `costflow/views/cloud_jobs_dialog.py` | 1 | 2 | 10 | Admin dialog for staged business-api compute job inventory. |
| `costflow/views/cloud_login_dialog.py` | 3 | 10 | 42 | Online cloud login gates that publish only active server sessions. |
| `costflow/views/cloud_revision_conflict_dialog.py` | 2 | 2 | 4 | Explicit user resolution for authoritative cloud revision conflicts. |
| `costflow/views/column_dialog.py` | 1 | 0 | 5 | Column show/hide dialog (Batch B4). |
| `costflow/views/column_mapping_dialog.py` | 2 | 0 | 4 | Generic column-mapping dialog for ad-hoc Excel imports (Phase 6.2). |
| `costflow/views/combo_filter.py` | 4 | 0 | 27 | Combo filter widget — fixes item 21 bugs. |
| `costflow/views/conflict_inbox_dialog.py` | 1 | 14 | 20 | 同步冲突收件箱 (硬化 B4 ·「提醒被覆盖者」). |
| `costflow/views/contract_view_dialog.py` | 1 | 2 | 4 | 第二验收批·本批5: 科目视角右键「查看该笔合同」只读弹窗。 |
| `costflow/views/cost_code_column_level_dialog.py` | 1 | 1 | 2 | 横向 outline「列集配置」弹窗 (大改造III Step5 + owner 2026-06-13 推广多视图)。 |
| `costflow/views/cost_report_widget.py` | 1 | 2 | 15 | 成本报告复合控件 —— 大改造III D-M1b。 |
| `costflow/views/dead_queue_dialog.py` | 1 | 3 | 6 | 同步失败(死队列)面板 —— S4(owner 2026-06-26 审计 H1)。 |
| `costflow/views/download_options_dialog.py` | 1 | 0 | 2 | Destination options for the checked, local download batch. |
| `costflow/views/excel_header_menu.py` | 1 | 1 | 10 | Excel-like header menu (Phase 8.2). |
| `costflow/views/financial_ledger_decisions.py` | 1 | 0 | 9 | Native controls for private ledger matching intent and exact allocations. |
| `costflow/views/financial_ledger_dialog.py` | 3 | 1 | 35 | Bounded local ledger mapping and recipient-level comparison workbench. |
| `costflow/views/grid.py` | 12 | 11 | 221 | Excel-like grid for the dynamic-cost workbench (item 8). |
| `costflow/views/grid_columns.py` | 5 | 14 | 5 | Column definitions for the dynamic-cost grid (item 8 + 项目 6 + 项目 8). |
| `costflow/views/grid_context_menu.py` | 2 | 3 | 0 | Unified standard grid right-click menu (UI redesign §11.1 / §23). |
| `costflow/views/grid_delegates.py` | 0 | 4 | 0 | 数据表 premium 绘制：状态徽章 + 进度条（大改造 Part1 Phase6）。 |
| `costflow/views/header_value_list.py` | 3 | 0 | 21 | Value checklist for the column filter. Qt asks for the visible indexes only. |
| `costflow/views/import_help_dialog.py` | 2 | 1 | 5 | User-facing format contract for the eleven formal cloud imports. |
| `costflow/views/independent_view_window.py` | 1 | 0 | 12 | A full view window borrowing the main window's authenticated resources. |
| `costflow/views/lark_login_dialog.py` | 1 | 0 | 5 | The identity-only landing page shown before department permissions are configured. |
| `costflow/views/local_rescue_dialog.py` | 1 | 0 | 13 | Retired local-data rescue dialog retained for migration/test tooling only. |
| `costflow/views/login_update_panel.py` | 1 | 2 | 17 | Version and update entry available before any cloud authentication. |
| `costflow/views/metrics_header.py` | 1 | 0 | 11 | 指标分析 建面/基准单方 的 Excel 式合并多级表头(大改造III owner 验收④ M2)。 |
| `costflow/views/metrics_view.py` | 2 | 17 | 0 | 指标分析(需求3)三视角的列/行构建 —— 大改造III C2e。 |
| `costflow/views/metrics_widget.py` | 2 | 2 | 36 | 指标分析复合控件 —— 大改造III C2f。 |
| `costflow/views/off_process_payment_dialog.py` | 1 | 0 | 11 | Editable cloud-authoritative payment details for one off-process expense. |
| `costflow/views/online_sessions_dialog.py` | 1 | 1 | 5 | Admin 在线用户 / 设备 window (Phase 3 在线用户). |
| `costflow/views/outline_corner.py` | 2 | 0 | 21 | Excel 式左上角「行列 outline 格子」控件 + 可复用挂载器 (大改造III Step4/5 + 多视图推广)。 |
| `costflow/views/outline_header.py` | 1 | 0 | 4 | Excel/WPS 式 +/- 纵向大纲表头 (大改造III B1, 从 budget_sheet 抽出复用)。 |
| `costflow/views/parent_full_row_dialog.py` | 1 | 0 | 15 | Cloud-authoritative parent source record and complete sibling-leaf dialog. |
| `costflow/views/payment_chart.py` | 0 | 4 | 0 | 付款视角柱状+折线图 —— 大改造III C1c。 |
| `costflow/views/payment_view.py` | 0 | 7 | 0 | 付款视角(需求1)的列/行构建 —— 大改造III C1b。 |
| `costflow/views/payment_widget.py` | 1 | 1 | 17 | 付款视角复合控件 —— 大改造III C1d。 |
| `costflow/views/presenter.py` | 0 | 81 | 0 | Build ``GridRow`` payloads for the grid (item 8). |
| `costflow/views/project_filter.py` | 3 | 5 | 47 | Project filter widget (重构版). |
| `costflow/views/project_picker_dialog.py` | 1 | 0 | 8 | 项目选择浮层对话框 —— 大改造III 反馈5。 |
| `costflow/views/queued_edits_dialog.py` | 1 | 0 | 5 | Inspect preserved inputs without replaying rejected or uncertain commands. |
| `costflow/views/reconcile_dialog.py` | 2 | 2 | 8 |  |
| `costflow/views/report_version_dialog.py` | 1 | 0 | 2 | 报告版本选择弹窗 —— 大改造III 第二验收批 item1 + 全量上云批(2026-06-17)。 |
| `costflow/views/restore_dialog.py` | 1 | 2 | 11 |  |
| `costflow/views/ribbon.py` | 1 | 0 | 13 | Excel 365 style ribbon container used by the main workbench. |
| `costflow/views/scoped_workbench_dialog.py` | 1 | 7 | 43 | Non-modal scoped workbench for cost-owner, project-type and project windows. |
| `costflow/views/search_result_list.py` | 3 | 0 | 15 | Qt result list that formats only the visible cells of a complete search. |
| `costflow/views/shell/__init__.py` | 0 | 0 | 0 | CostFlow 外壳（shell）组件包 —— 大改造 Part 1（外壳 + 导航 + 数据表视觉）。 |
| `costflow/views/shell/canvas_area.py` | 1 | 0 | 3 | 数据区画布（大改造 Part1 Phase3c premium）。 |
| `costflow/views/shell/frameless.py` | 3 | 6 | 10 | 无边框窗口(owner 2026-06-20, **默认关**): 去掉 OS 标题栏, 用既有深色顶栏(ShellTopBar)当标题栏。 |
| `costflow/views/shell/login_window.py` | 1 | 1 | 5 | 整屏左右分栏登录窗（大改造 Part1 Phase2）。 |
| `costflow/views/shell/metric_cards.py` | 2 | 0 | 3 | 成本汇总 顶部「指标卡条」（大改造 Part1 Phase6，参考 owner 给的 FreshCart 顶部卡片）。 |
| `costflow/views/shell/narrow_view_menu.py` | 1 | 1 | 8 | 视角窄菜单（大改造 Part1 Phase4）——动态成本级联的最后一级。 |
| `costflow/views/shell/primary_sidebar.py` | 2 | 1 | 29 | 左侧主导航侧边栏（大改造 Part1 Phase3 / Phase3c 高级感重做 + 项目信息可展开）。 |
| `costflow/views/shell/secondary_sidebar.py` | 1 | 1 | 11 | 第二侧边栏（大改造 Part1 Phase4）——动态成本级联的中间一级。 |
| `costflow/views/shell/sidebar_icons.py` | 0 | 27 | 0 | 侧边栏线性图标（大改造 Part1 Phase3）。 |
| `costflow/views/shell/sim_dashboard_panel.py` | 1 | 1 | 14 | 登录窗右侧「仿真数据看板 + 轻动效」装饰面板（大改造 Part1 Phase2 / Phase6 提速+轮播）。 |
| `costflow/views/shell/theme.py` | 0 | 5 | 0 | CostFlow 外壳主题 —— 绿 + 黑 + 白 设计令牌 + QSS（大改造 Part 1）。 |
| `costflow/views/shell/top_bar.py` | 1 | 4 | 12 | 自定义深色「磨玻璃」顶栏（大改造 Part1 Phase6 视觉统一）。 |
| `costflow/views/shell/top_menu_bar.py` | 0 | 4 | 0 | Top menu bar for global CostFlow actions. |
| `costflow/views/shell/user_avatar.py` | 1 | 1 | 3 | Bounded, non-blocking display of the signed-in user's Lark avatar. |
| `costflow/views/shell/view_zoom.py` | 2 | 3 | 6 | 视角内缩放(owner 2026-06-20, B-3): 给**独立 widget 视图**加 Ctrl+滚轮 Excel 式缩放。 |
| `costflow/views/source_data_dialog.py` | 2 | 1 | 17 | Read-only row and project source-data dialogs. |
| `costflow/views/source_import_preview_dialog.py` | 1 | 0 | 4 | Bounded source-import previews with an always-reachable decision row. |
| `costflow/views/startup_dialog.py` | 1 | 0 | 4 | Startup data-refresh dialog (item 7). |
| `costflow/views/supplier_import_dialog.py` | 1 | 0 | 8 | Explicit worksheet, header and supplier column selection before uploading. |
| `costflow/views/supplier_recode_dialog.py` | 1 | 0 | 4 | Explicit supplier selection and temporary project code proposals. |
| `costflow/views/table_column_filter.py` | 3 | 6 | 21 | QTableView 通用「每列筛选」—— 大改造III 反馈3 / 第二验收批 item5。 |
| `costflow/views/toolbar.py` | 1 | 0 | 8 | Top toolbar for the CostFlow desktop shell. |
| `costflow/views/undo_history_menu.py` | 2 | 0 | 8 | Cumulative ten-step menus for personal cloud history and local drafts. |
| `costflow/views/user_management_dialog.py` | 7 | 6 | 63 | Admin user-management dialogs and windows. |

### Cluster: `costflow/recovery`

| Module | Classes | Funcs | Methods | Summary |
| --- | --- | --- | --- | --- |
| `costflow/recovery/__init__.py` | 0 | 0 | 0 | Explicit local recovery lanes excluded from normal cloud runtime. |
| `costflow/recovery/legacy_flow_runtime.py` | 0 | 6 | 0 | Legacy local flow helpers for explicitly disabled Business API sessions. |
| `costflow/recovery/legacy_master_flow_runtime.py` | 0 | 3 | 0 | Legacy local master-to-flow recognition for explicit recovery sessions. |
| `costflow/recovery/legacy_master_recognition.py` | 0 | 1 | 0 | Legacy master-data recognition for explicitly disabled cloud read models. |
| `costflow/recovery/legacy_split_flow_runtime.py` | 0 | 6 | 0 | Legacy local flow-source mapping for the persistent split cache. |
| `costflow/recovery/runtime_mode.py` | 0 | 1 | 0 | Fail-closed detection for explicitly requested legacy local recovery. |

<!-- END AUTOGEN: structure -->
<!-- END AUTOGEN: structure -->
## 8.5 Symbol index (auto-generated)
Every class, module-level function and method in `costflow/` is listed in
[`docs/SYMBOLS.md`](SYMBOLS.md), regenerated by `scripts/gen_docs.py` alongside
§8 above. Use it for symbol lookup; use §8 for module-level summaries and counts.
Do not edit the autogen block in `SYMBOLS.md` by hand.
## 8.6 Curated public entry points
Intentional APIs and orchestration hooks (not every private `_v2_*` helper).
Full signatures: see [`SYMBOLS.md`](SYMBOLS.md).
### Domain (Qt-free)
| Symbol | Module | Purpose |
| --- | --- | --- |
| `load_flow_transactions` | `loader.py` | Migration/test-only SQLite `flow_transactions` → `Record[]` |
| `SplitEngine.auto_split` | `split_engine.py` | Migration/test-only L1/L2/L3 split oracle |
| `ProjectResolver.resolve` | `project_map.py` | 2.1.27 recognition oracle/reference; shipping execution is server-side |
| `VendorResolver.resolve_payee` | `project_map.py` | 2.1.27 vendor oracle/reference; shipping execution is server-side |
| `FEATURE_ROUTES` / `feature_route_by_id` | `feature_map.py` | Canonical feature-to-entrypoint registry for refactor handoffs |
| `compute_cache_fingerprint` | `services/split_cache.py` | Shared invalidation key for L1/L2 caches |
| `build_rows` | `views/presenter.py` | Migration/reference-only flat analysis rows |
| `build_cost_summary_rows` | `views/presenter.py` | Migration/reference-only `CostSummaryPresenter` adapter |
| `normalize_runtime_presentation_row` / `validate_runtime_presentation_rows` | `services/runtime_presentation.py` | Single fail-closed provider→Qt/Gate identity, hierarchy, merge and footer schema |
### Services (redesign)
| Symbol | Module | Purpose |
| --- | --- | --- |
| `CostSummaryPresenter.build_view` | `project_views.py` | 2.2.0 calculation reference/migration presenter |
| `ProjectInfoPresenter.build_view` | `project_views.py` | Migration/test-only project-info presenter |
| `ProjectProfileService.save_profile` | `project_views.py` | Migration/test-only local profile write seam |
| `ProjectMappingService.commit` | `project_views.py` | Migration/test-only local recognition cache seam |
| `UnifiedAnalysisPresenter.build_view` | `analysis_views.py` | Migration/reference-only unified analysis rows |
| `read_analysis_projection` | `business_api/analysis_projections.py` | Read one authorized, revisioned analysis projection page |
| `load_analysis_projection_for_desktop` | `business_api_read_models.py` | Load and validate paged analysis projections for desktop UI/cache consumption |
| `RevisionBoundAnalysisRowsCache` | `business_api/analysis_projections.py` | Bounded server derived-row reuse for one exact org/view/revision/scope |
| `rebuild_vendor_resolution` / `recalculate_supplier_rollups` | `business_api/vendor_supplier_jobs.py` | Materialize server-authoritative vendor resolution and supplier rollups |
| `ReportService.generate_report` | `reports.py` | Weekly/monthly snapshot + revision |
| `PermissionService.check_action` | `permissions.py` | Allow/deny with reason |
| `FlowRecognitionService.recognize_record` | `master_data_sync.py` | Project/vendor recognition cache writes |
| `RightClickActionService.run_action` | `right_click_actions.py` | Download/AI/modify-details |
| `SourceVersionService.classify_import` | `source_versioning.py` | Incremental import row classification |
| `SplitCacheService.try_hydrate` | `split_cache.py` | Load split rows from SQLite before UI paint |
| `CacheCoordinator.get_or_build` | `cache_coordinator.py` | L2 presenter cache with revision key |
### Integrations (I/O)
| Symbol | Module | Purpose |
| --- | --- | --- |
| `transform_artifact_to_flow_rows` | `integrations/source_ingestion.py` | Server-side helper used by `business_api /imports/files` to parse Speed/Payment/Ramp artifacts; it does not write local SQLite. |
| `analyze_workbook` | `integrations/legacy_lark_ramp_transformer.py` | **Frozen** — legacy transform only |
### Controller mixins (orchestration)
| Symbol | Mixin | Purpose |
| --- | --- | --- |
| `_v2_load_workbook` | `WorkbookMixin` | Start load worker / init pipeline |
| `_on_v2_loaded` | `WorkbookMixin` | Post-load sync, filters, precompute |
| `_v2_refresh_grid` | `GridMixin` | Presenter → grid apply_state |
| `_v2_apply_filters_impl` | `FilteringMixin` | Filter chain → filtered record set |
| `CellEditCommand` | `EditingMixin` | Undoable cell edit |
| `_v2_ensure_splits_for_records` | `EditingMixin` | Lazy split tiering |
| `_start_lark_refresh` / `_start_ramp_refresh` | `RefreshMixin` | Online export orchestration |
| `_v2_on_cloud_session_lost` | `CloudAuthorityMixin` | Cancel cloud workers/generations and clear every business publication fail-closed |
| `run_signed_gui_acceptance` | `app/signed_gui_acceptance.py` | Execute QTest actions inside the launched signed process and emit challenge-bound evidence |
### Workers
| Symbol | Module | Purpose |
| --- | --- | --- |
| `SplitPrecomputeWorker` | `split_worker.py` | Background incremental split persist |
| `AIWorker` / `FinancialLedgerWorker` | `ai_worker.py`, `financial_ledger_worker.py` | Cloud AI or local ledger/explicit accounting work off UI thread |
## 9. Testing logic
Headless (offscreen) Qt suite under `tests/`, run with `pytest` + `pytest-qt`.
### Environment and fixtures
- **`tests/conftest.py`:** sets `QT_QPA_PLATFORM=offscreen`; autouse dialog
  neutralization (`QMessageBox`, `QFileDialog`, etc.).
- **`sample_workbook`:** session-scoped synthetic `Lark&Ramp.xlsm`.
- **`main_window`:** real `MainWindow` on isolated `tmp_path`.
- **`loaded_window`:** synchronous load via the workbook controller load path plus `_on_v2_loaded`.
- **Cloud authority SQLite guard:** `tests/test_cloud_authority_sqlite_guard.py`
  proves shared, future-table, raw-transaction, sync/outbox and schema writes
  fail closed while the narrow device-only allowlist remains writable.
- **Cloud startup/lifecycle composition:** `tests/test_login_gate.py` proves the
  DB-only → active login/runtime → write guard → first authoritative read → show
  order, pre-show guard failure, and close/session-loss cancellation plus UI
  clearing. `tests/test_cloud_view_authority.py` retains the no-legacy-cache and
  stale-SSE cancellation coverage.
- **Authority cutover target:** `tests/test_full_cloud_cutover_apply.py`,
  `tests/test_postgres_cutover_target.py`, and the two apply/rollback CLI tests
  cover target schema binding, typed parity normalization, journal ordering,
  post-commit mutation refusal and explicit production confirmations; the real
  PostgreSQL staging gate separately proves the SQL transaction and rollback.
**Policy:** ordinary unit tests inject external integrations. Real PostgreSQL,
HTTP and Qt acceptance use explicit disposable fixtures and loopback services;
they must never use production credentials/data implicitly. Named browser or
release acceptance retains its actual terminal requirements.
### Phase 7S deterministic gate lanes
`scripts/phase7s_pytest_lanes.py` is the shared local/CI pytest entry point. It
binds every lane receipt to the current canonical plan plus independent product
(`P`) and tooling (`T`) manifests, and always runs the full sequence in this
order:

- **A / `gate_a`:** offline, headless and xdist-safe; eight workers with
  `--dist loadfile` and no worker replacement. A native worker exit therefore
  fails closed instead of hiding the original node behind replacement-worker
  scheduler errors.
- **B / `gate_b`:** module-isolated serial Qt and timing nodes. Tests that use
  the real `main_window` or `loaded_window` fixture are assigned here
  automatically, alongside explicit modal/watchdog/TLS and tight event-loop
  timing nodes. Tests that exercise a real `QInputDialog` opt out of the global
  dialog stub and stay in this lane.
- **C / `gate_c`:** serial disposable PostgreSQL integration. With neither
  test DSN configured, every selected C node must be a reported skip; with both
  runtime and admin DSNs configured, every C node must execute and zero skips
  are allowed. A partial DSN pair fails before execution.

`powershell -File scripts/check.ps1` remains the only composite full-repo gate;
the same marker partition is used by `.github/workflows/ci.yml`. Hosted CI runs
all A/B tests and C's desktop/API tests on Windows with real DPAPI, a real
headless browser and disposable loopback PostgreSQL. Hosted shell-contract tests
use the runner's actual Git Bash via `COSTFLOW_TEST_BASH`; the local default
remains WSL. CI verifies Bash and its Python command before running tests, and
installs the real COS SDK required by the retained release-transport contracts.
The C database-recovery
module runs on Linux with its fixed Docker image. Both C partitions require
zero skipped nodes; their collected and executed identities must cover the
entire C lane exactly once on the same candidate commit/tree. PR checks use the
actual head commit. These platform checks are not a composite Gate receipt;
release still requires unchanged `check.ps1` on the final candidate with all
tests, real PostgreSQL 15 and Docker recovery. Failed evidence is retained.
The empty loopback databases receive the retained synthetic baseline and actual
migrations before public-schema probes run. CI uses the composite Gate's existing
advisory formatting-debt policy; maintained checks and source-delta Ruff still block.
Browser lifecycle acceptance gives driver/login preparation a bounded setup
phase and starts its independent three-second shutdown deadline only when the
real login wait has been reached; setup timeouts still fail with thread stacks.

R0 Qt reliability uses `scripts/r0_qt_reliability.py` as a separate,
non-composite fresh-process sampler. It binds the exact signed-GUI Ramp modal
node, the complete signed-GUI module, and Gate B normal/controlled-load loops
to P/T plus an immutable checkpoint. The diagnostic-only queued-scheduler
injection preserves the real nested modal path and unchanged formal timeout;
the target test records modal parentage, Qt/Python threads, watchdog state,
child-process state, and teardown before the sampler accepts a sample. The
same real-runner test also releases a queued grid-context modal callback from
action A while action B owns the real Ramp cancellation dialog; R0 accepts the
repair only when that callback is inert and B completes its full modal sequence.

### V1 focused feedback lanes
The repository also retains narrower lanes for faster local feedback.
- During implementation, select affected business contract nodes only. Re-run
  only changed/failing paths unless a shared seam introduces a broader concern.
  Run the composite gate once after the final candidate and documentation are
  stable; native exit codes, JUnit and applicable PostgreSQL/Qt/TLS assertions
  remain mandatory. Historical release tests use version-consistent fixtures;
  current release build tests exercise their current dispatcher separately.
- Registered pytest markers: `unit`, `db`, `ui`, `sync`, `io`, `slow`,
  `timeout`, `gate_a`, `gate_b`, `gate_c`, and `real_qt_input_dialog`.
- `scripts/check-fast.ps1` is the focused feedback entry. Use
  `-TestFiles @('tests/test_financial_ledger.py')` to select actual modules and
  `-SourceFiles @('costflow/services/financial_ledger.py')` for committed source
  that should also be checked. Compilation and Ruff include those targets,
  tracked Python changes relative to HEAD and new Python files under `costflow`,
  `business_api`, `scripts` and `tests`; they do not compile the entire tree.
  Explicit modules run serially in separate processes without a marker filter,
  preserving Qt/TLS isolation. Without `-TestFiles`, the retained ten known pure
  unit modules run together with `unit and not slow` and `-Workers` (default 2).
  Reports persist under a new `.codex/check-fast/<id>` directory, or an explicit
  new `-EvidenceDirectory`. Compare process wall times with JUnit/pytest case
  durations to identify collection, startup and teardown overhead. Nonzero exits,
  invalid reports and wholly skipped selections fail. Source lint is strict on
  the selected working files; existing findings must be reported, not silently
  omitted. This entry is narrower than, and never replaces, `check.ps1`.
- `scripts/check-layer.ps1 -Layer <db|ui|sync|io>` provides starter layered
  lanes for daily development. Each lane combines a marker expression with a
  curated file list so the command scope is explicit and does not depend on
  whole-repo marker completeness yet.
- `scripts/test-inventory.ps1` outputs file counts, markers and heuristic risk
  flags for audit work; `scripts/profile-tests.ps1` profiles selected slow test
  files with per-file wall time and per-case duration output.
### PostgreSQL read-model scalar preservation

For driver-backed reads, native text, numbers, booleans and nulls pass through
without a second content-based conversion. SQL text and JSON string values such
as `[1,2]` remain strings, including inside JSON arrays. UUID, date and Decimal
conversion retains the existing read-model contract. Known structured text
columns (for example `contract_ids_json`) are decoded explicitly by their
consumer. Custom query runners must opt into `query_runner_trust_jsonb=True`
only when they provide driver-decoded values; their default legacy conversion
continues to accept encoded JSON text. Do not infer a source field's type from
its first character.

### Bug-fix acceptance discipline
`AGENTS.md` §2–§3 are binding for every bug fix. In short:
1. Always turn the bug into exact user-path acceptance criteria before coding.
2. When a bug is reached through a button, right-click menu, dropdown, dialog,
   table edit, import/export, download or sync entry point, tests or validation
   must cover that entry path; lower-layer service tests alone mean partial
   verification, not done.
3. Click/save/delete/sync/download/import/export actions must not fail silently:
   stale rows, row-count misses and rejected operations need a user-visible
   message, status/audit/perf log, or a test assertion that proves the branch.
4. Every completion report must name verified layers: data/service, UI entry,
   repaint/live refresh, sync/import and diagnostics/logging, with missing
   layers called out as residual risk.
5. If authority, overwrite, permission, sync/import precedence or visible UI
   behavior has more than one plausible reading, ask before coding.
### Collect-all and evidence state gates
`AGENTS.md` §3 and §6 bind release-evidence work. A production function name followed
by a test-only early-return branch is not real-path coverage. The observed
FULL-CLOUD first-exit risks are verified directly at the shipping loops: all 14
views, 10 jobs and 11 imports remain visited after early, middle and late
failures, and one returned receipt retains every failure through the shared
secret sanitizer. Cross-family expected/visited/missing/blocked fan-in remains
owned by the canonical-plan authority controller; no parallel checkpoint state
machine or test-only production entrypoint is part of this contract.
### Feature ↔ test coverage matrix

The rows below include historical implementation tests, but they do not define
the release evidence contract. For 2.2.2: functional inventory defaults to
exact 2.2.0; only project/vendor/Cost Code recognition defaults to exact
2.1.27; all other calculation parity uses 2.2.0 P1 plus approved 2.2.2
overrides. Restore covers every CostFlow business relation and migration ledger
through 042, never a frozen “43 tables” count. Formal semantic evidence compares
the combination Oracle with all fourteen shipping runtime surfaces—including
the native Payment/Metrics rows and the Project Budget/Cost Report widget
payloads—not merely producer-synthesized views. Linux collectors
rehash scenario and Gate and validate their embedded producer descriptors;
Windows host acceptance independently reopens and rehashes every producer input.
AMBER cannot freeze a release-final H. Any older wording retained inside a
historical coverage cell below—such as a fixed “43 tables” restore count,
ledger 013–041, or AMBER/PASS-WITH-WARNING release eligibility—is descriptive
of the superseded harness and is not an acceptable 2.2.2 release contract.

| Feature (§2) | Test file(s) | Coverage |
| --- | --- | --- |
| FULL-CLOUD real-path collect-all and evidence safety | `test_phase9_full_cloud_authority_terminal.py`, `test_phase9_authority_job_receipts.py`, `test_phase9_full_cloud_authority_ui_driver.py`, `test_phase9_terminal_credentials.py` | Directly exercises the actual 14-view, 10-job and 11-import loops, proves later eligible IDs still run after an ordinary failure, and records expected/visited/missing/failed/blocked sets in the terminal manifest. Child UI RED evidence is sanitized and persisted before disposable-profile cleanup; the parent retains the same child return code, stdout/stderr hashes and bounded redacted text instead of replacing it with a generic code. The diagnostic hard gate keeps every failure at `EVIDENCE_METHOD_RED` unless its evidence carries the concrete item, field, expected and actual values, provenance, sanitized exception, first observed code location, child return code/stdout/stderr (explicitly not applicable for in-process failures) and `blocked_by`; the terminal manifest records the mechanical completeness decision. Import children atomically persist their last UI stage before invoking the real entry, mutation setup preserves its child receipt/streams, job success failures list every false receipt predicate, and direct-view revision mismatches retain both revision values. Disposable fixture reset uses a separately supplied owner cleanup DSN bound to the same database; the runtime API and readback connection remains the least-privilege business role. It does not claim cross-family Gate or checkpoint-transition coverage. |
| Data load | `test_cloud_view_authority.py`, `test_business_api_read_path.py`, `test_cloud_runtime.py`, `test_login_gate.py` | **Strong for the 2.2.2 desktop boundary** - parameterizes all 14 views, complete cursor aggregation, manifest/revision/hash rejection, one-response cold snapshot loading, warm verified-cache revalidation, top-level scope/view rejection, no-local-DAO startup and fail-closed UI clearing. Live network timing remains a staging gate. |
| Project/vendor resolution | `test_project_map.py`, `test_master_data_sync.py`, `test_vendor_fuzzy_recognition.py`, smoke | **Strong** — includes guards that Project Number and Vendor Number do not auto-resolve as business identity and that below-threshold quick-ratio bounds skip the full vendor comparison without changing accepted fuzzy matches |
| Split & classification | `test_split_engine.py`, `test_amount_classifier.py`, `test_split_cache.py`, `test_workers.py`, `test_split_persist.py`, `test_batch_edit_dialog_pause.py`, `test_recognition_edit.py` | **Strong** — includes split dialog refresh deferral, blank inserted split rows and no leaf grandchild Cost Code split |
| Cost rollups & summaries | `test_presenter.py`, `test_project_views.py`, `test_three_cols_unified_rule.py`, `test_cost_code_tree.py`, `test_subject_view_contract_columns.py`, `test_indicator_views.py`, phase 7-9, smoke | **Moderate** - includes direct subject hierarchy three-column rules, L1/L2 no-budget overrun display, L1 budget surplus/overrun computed from L1 budget versus dynamic cost rather than summed child surplus/overrun, subject-view unclassified outline subtotal visibility, parent subject contract display with multi-code ledger split-amount rollups instead of whole-contract totals, cost-summary `是否展示` filtering and metrics budget hierarchy rollups |
| Interactive grid | smoke, `test_grid_context_menu.py`, `test_grid_clipboard.py`, `test_nav_scope.py`, `test_ledger_async_build.py`, `test_selection_stats.py`, `test_grid_rows_cache.py`, `test_summary_bar_cost.py`, `test_unincurred_cache_scope.py` | **Strong for clipboard serialization and right-click wiring** — covers standard and extra right-click action triggering, span-aware HTML/plain-text copy across one or multiple partial merge groups, scoped contract-ledger same-view refresh, stale async result discard, visible-only selection totals for hidden/merged grid cells, live footer rebuilds from cached rows, subject-view summary-bar footer alignment, and project-scoped pending-cost override cache invalidation. |
| Cell editing + undo | `test_cloud_view_authority.py`, `test_cloud_revision_conflict_dialog.py`, smoke, legacy undo tests | **Strong for cloud edits** - covers serial exactly-once mutation dispatch, pending/failure visibility, authoritative reload and explicit OCC conflict choices; legacy undo tests are not production cloud-authority evidence. |
| Filtering & search | `test_filter_terms.py`, `test_grid_context_menu.py`, smoke | **Strong** |
| Lark/Ramp refresh | `test_ramp_identity_v2.py`, `test_ramp_reconciliation.py`, `test_postgres_ramp_reconciliation.py`, `test_source_ingestion.py`, `test_raw_file_import_client.py`, `test_business_api_source_imports.py`, `test_secure_file_import_router_entry.py`, `test_secure_file_imports.py`, `test_business_api_contracts.py`, `test_source_import_buttons.py`, `test_source_import_lifecycle_ui.py`, `test_import_help_dialog.py`, `test_workers.py`, `test_cloud_view_authority.py`, `test_import_lifecycle.py` | **Strong for the focused identity-v2 import chain** - offline tests cover both form/header selectors and import help, Link validation, the three content/identity/audit hash roles, duplicate multiset and persistent occurrence reconciliation, PostgreSQL preview/confirm, form-scoped retirement, manual-overlay impact/migration/reactivation, provisional-key marking, durable preview binding, the single-transmission desktop-to-`/imports/files` preview boundary, the 300-second Ramp and 900-second real-Lark operation budgets, safe web-hyperlink archive relationships with fail-closed external package rejection, stale worksheet-dimension row/column enforcement, cloud-mode automatic acquisition through desktop collectors plus their API upload adapter, and off-UI-thread lifecycle construction with visible progress, cancellation and factory failures. No live Playwright controller tests run in CI. |
| Attachment download | `test_text_utils.py`, `test_download_index_record.py`, `test_download_records_dict_eq.py`, `test_refresh_download_surface.py`, `test_source_ingestion.py` | **Partial** - offline tests cover text helpers, download-index recording, grid-record extraction, surfaced failure cause, and batch task construction that lazily resolves missing Speed/Payment links before skipping rows; source attachment-count caps still need a focused regression test and no Playwright controller tests run in CI |
| Authoritative links and Dynamic Cost export | `test_authoritative_link_opening.py`, `test_contract_link_opening.py`, `test_grid_export_snapshot.py`, `test_i18n_surface_scan.py` | **Strong at the desktop entry boundary** — covers sub-100 ms application dispatch for Speed Lark, Payment Lark and Ramp without workbook lookup, immediate missing-link diagnostics, exact contract selection/deduplication, Chinese/English row-level Excel hyperlink output, and registered bilingual surface terminology. |
| Application close confirmation | `test_display_interaction.py`, `test_qt_authority_lifecycle.py`, `test_source_import_lifecycle_ui.py`, `test_business_import_lifecycle_ui.py` | **Strong at the real Qt entry boundary** — invokes `MainWindow.closeEvent`, captures the actual `QMessageBox` title, body and button labels in Chinese and English, rejects replacement/mojibake text, and proves No keeps the window while Yes drains retained workers. Import cancellation tests cover blocked upload, queued preview/terminal signals, the two-confirmation handoff and multi-file early stop without a new dialog, refresh or QThread. Final signed host/Sandbox acceptance remains the frozen-package boundary. |
| AI | `test_ai_cost_cloud_authority.py`, `test_ai_cost_single_flow.py`, `test_ai_cost_analysis_batch.py`, `test_ai_cost_analysis.py`, `test_ai_cost_analysis_dialog.py`, `test_ai_cost_analysis_dao.py`, `test_ai_cost_match.py`, `test_workers.py` | **Strong for the 2.2.2 AI boundary** - cloud entry tests poison local result DAO, record reload, SQLite Cost Code, SplitEngine and local split replacement; they verify typed pending/discard, server apply-job polling, batch cloud persistence and verified summary refresh. |
| File imports | `test_business_api_contracts.py`, `test_business_api_client.py`, `test_source_import_buttons.py`, `test_workers.py` | **Moderate** - covers `/imports/files` upload/write contracts for source and business import types; parser fidelity remains type-specific and should be expanded per workbook family. |
| Local data foundation | `test_cloud_authority_sqlite_guard.py`, `test_cloud_runtime.py`, cutover tests, legacy `test_db.py` | **Strong for production fail-closed behavior** - the connection-level guard rejects existing/future shared tables, raw-connection and sync/outbox/schema writes while allowing only explicit device state; encrypted snapshots require online revision/hash validation, close each SQLite connection at the operation boundary, and permit immediate Windows cache-file cleanup. |
| Feature-map registry | `test_feature_map.py` | **Strong** - feature ids, primary entries and symbol paths stay unique and resolvable, so multi-window refactors have one canonical navigation spine |
| Field catalog / cost-code dictionary | `test_field_catalog.py`, `test_cost_code_dict.py` | **Strong** - includes normalized Cost Code ordering for manually added standard subjects in the subject view |
| Legacy master-data migration | `test_master_data_sync.py`, `test_master_data_db_load.py`, `test_row_hash_guard.py` | **Strong for migration-only helpers** - includes display-only project/vendor number mirror columns and null-backfill preservation; it is not shipping authority evidence. |
| Project views (4-6) | `test_project_views.py`, `test_master_editing_in_views.py`, `test_grid_export_snapshot.py`, smoke | **Strong** - includes direct project-info draft rows, display-only Project Number edits that do not re-identify/recalculate/soft-delete/migrate ownership, ADU exterior/roof area formulas, Project Info area-sum column labels/order/grouping and cost-summary display gating |
| Unified analysis (8) | `test_redesign_phase_7_8_9.py`, `test_indicator_views.py`, `test_metrics_widget.py` | **Strong** — includes contract-unit aggregation/splitting, standard project-name alias resolution, duplicate canonical contract suppression, metrics current-tab export and contract filter button behavior |
| Reports (9) | `test_redesign_phase_7_8_9.py`, smoke | **Partial** — no Word/PDF export or scheduler tests |
| Permissions / scoped (10–13) | `test_redesign_phase_10_13.py`, `test_recognition_edit.py`, `test_user_management.py`, `test_user_management_i18n.py`, `test_account_dialogs_i18n.py`, `test_permission_customize_cloud_async.py`, `test_qt_authority_lifecycle.py`, smoke | **Partial with strong focused cloud lifecycle coverage** — covers permission services plus user-management/account-request/online-session dialog rendering and English chrome/prompts. Focused Qt tests prove permission profile load/save stays asynchronous, detached workers are cancelled and drained during close/update shutdown, superseded project-mapping workers remain retained until completion, and session loss invalidates open editors instead of re-enabling stale mutations. No live cloud admin UI clicks run in CI. |
| Source versioning | `test_redesign_phase_10_13.py` | **Partial** — service/mock only; no rollback UI tests |
| Special modules | `test_redesign_phase_10_13.py`, `test_contract_ledger.py`, `test_contract_dropdown_fixes.py`, `test_contract_ledger_split.py`, `test_contract_matching.py`, `test_gated_upsert_guard.py`, smoke | **Strong** - includes cloud contract creation restricted to exact single-project scope with required non-empty names and visible no-submit rejection, unchanged local blank-draft creation, contract ledger add/delete, repeated manual detail adds without overwriting edited rows, stale add/delete miss visibility, tombstones, import preservation, incomplete-source auto-split suppression and vendor+Cost Code attribution |
| Right-click actions | `test_redesign_phase_14_15.py`, `test_grid_context_menu.py`, smoke | **Strong** - includes extra action signal triggering with Qt's `checked` argument |
| Plan acceptance | `test_plan_acceptance.py`, smoke | **Strong** |
| Presenter cache L2 | `test_cache_coordinator.py` | **Thin** |
| gen_docs autogen | `test_gen_docs.py` | **Strong** (`--check` stale detection) |
| View session cache L3 | — | **None** (stub not wired) |
| Auto-cache & recovery | — | **None** |
| Auto update / Velopack | `test_updater.py`, `test_velopack_bridge.py`, `test_update_apply.py`, `test_update_package_version.py`, `test_launcher_velopack_hook.py`, `test_single_instance.py` | **Strong** - version comparison, manifest cache, Velopack `sq.version` fallback, strict object/flat nupkg basename/SemVer/positive JSON integer size/mandatory SHA-256 feed validation before any local path use, full/delta package download guard without a second tool re-reading the remote feed, apply argument construction, protected-install UAC elevation path, release package version checks, early no-op launcher handling for Velopack lifecycle hooks, explicit `velopack.CostFlow` taskbar identity, lightweight pre-import single-instance acquisition/verified activation with visible fallback, portable-vs-installed lock isolation, and update-apply background shutdown coverage; live `Update.exe apply` is not run in CI |
| Retired local sync | `test_sync_engine.py`, `test_sync_entity_flow.py`, `test_sync_driver.py`, `test_audit_sync.py`, `test_invariants.py`, `test_cloud_authority_sqlite_guard.py` | **Historical coverage plus shipping exclusion** - offline fakes preserve migration/rollback behavior only; production reachability and runtime counters for `SyncEngine`, `sync_queue`, mirror pull/push, dead queue and conflict inbox must all be zero. |
| Desktop cloud authority runtime | `test_cloud_runtime.py`, `test_cloud_login_session_ready.py`, `test_cloud_revision_conflict_dialog.py`, `test_login_gate.py`, `test_login_role_propagation.py`, `test_business_api_client.py`, `test_business_api_session_boundary.py`, `test_cloud_ai.py`, `test_raw_file_import_client.py`, `test_permission_customize_cloud_async.py`, `test_qt_authority_lifecycle.py` | **Strong at the client boundary** - covers off-thread login/MFA, active-heartbeat identity publication, exact one-time `session_unknown` recovery, bounded access-token renewal, explicit revocation and repeated-401 fail-closed behavior, version headers, strict jobs, unknown-view rejection, public CA hostname checks, compressed and legacy DPAPI snapshot-cache roundtrips, process-memory warm reuse with zero HTTP/disk I/O, epoch invalidation before mutation/job/SSE/session reload, invalidation-during-load rejection, corrupt-row eviction, atomic replacement rollback, SSE gap/hash recovery and explicit revision conflicts. Raw file preview/confirm/cancel and re-registration propagate the same typed auth-failure and session-boundary callbacks as ordinary Business API calls; a callback failure is fail-closed. Mapping and permission workers preserve structured authentication errors so a session boundary clears all verified business publication, invalidates open mapping editors and drains every retained or detached QThread during normal close and update shutdown. |
| 2.2.2 cloud UI authority and responsiveness | `test_cloud_view_authority.py`, `test_business_api_read_path.py`, `test_cloud_ui_gap_measurement.py`, `test_phase9_staging_client_performance.py`, `test_phase9_staging_client_transport_timeout.py` | **Strong for publication and scheduling** - proves composite clearing, serial mutation and one-job-per-scope behavior, generation-bound SSE reload/cancellation, real Paint delivery and 501-row cursor completion. The listener lifecycle regression also proves that a disconnect during the exact S0014 mutation refresh cannot stale or lose the current snapshot worker before its automatic publication. Focused Flow coverage also proves visible-key, stable-key and source-alias priority for Details, real header filtering, and that display aliasing cannot add synthetic keys to the raw mutation payload. The local gap runner checks P95 50 ms/max 150 ms and truthfully records `network_profile=not_measured`. The live staging sampler is separately bound to the exact commit/tree/source archive, two environment-only staging identities and hash-identified TLS-preserving normal/3 Mbps CONNECT proxies. It exercises real authentication plus active heartbeat, real `MainWindow` cloud publication and controller sort/filter/repaint, exact mutation-correlated SSE, incremental jobs, task cancellation and gzip transfer budgets; after a mutation response, SSE delivery, incremental-job completion and current-client publication retain independent clocks, so slow repaint cannot inflate the second-client SSE metric or postpone incremental timing. Startup, login, navigation, hot-view publication, sort, filter and unrelated edits fail if they create a forbidden full job or advance an already queued/running full job. Ordinary relevant edits additionally require a permitted incremental job with the expected project scope, a 50 ms pending transition, bounded authoritative confirmation/repaint and the configured output revision. Project-mapping and project-master mutations persist their exact affected `(source_key, record_key)` set and both old/new project IDs in the durable job, so the flow detail/leaf worker replaces only those records and recomputes only affected source rollups; an explicitly empty record scope is a no-op rather than an empty-source full rebuild. Its fsynced secret-free phase trace remains available when the run fails, with the primary exception preserved and any task, restore or teardown failure recorded separately as sanitized cleanup evidence. Harness-owned offscreen teardown confirms only its own close operation and records the desktop/Qt/executor/client boundaries without bypassing the product's user close prompt; if `closeEvent` defers acceptance for a bounded QThread shutdown, the harness continues the existing Qt retry cycle until the window is hidden and the retry and pending-worker sets are empty before dropping runtime references. Cache-directory cleanup remains the final explicit stage after runner-owned executor work is cancelled and boundedly awaited, Qt is stopped and shared HTTP clients close, so a live `cache.sqlite` handle cannot turn a completed sample RED. The transport regression traverses an actual CONNECT tunnel and hostname-verified TLS origin to prove synchronous HTTPX jobs, authentication and SSE streams obey one total wall-clock timeout even while response bytes keep arriving, without spawning unowned deadline threads; cleanup fails closed if an owned future does not stop before any Qt, client or cache closure. A fast terminal task is accepted as a legal observation but contributes no progress or cancellation metric; a distinct proof identity must still expose a valid running baseline and a later same-total counter increase with a new timestamp inside the progress-proof deadline. Once that increment is proven, the cancel POST latency remains measured against its 1 s hard gate and two stable cancelled observations use a separate equal-length cancellation deadline; exceeding either phase fails closed. The client may first observe the parallel stage after a short parent stage has already passed, but the parallel baseline itself contributes no interval. Formal runs still require a clean exact-H checkout; a one-sample repair qualification may instead provide a repository-external admission manifest that fail-closed binds the BUSINESS commit/tree, actual HEAD/tree, exact authorized dirty set, each file's bytes/hash, and the full binary diff bytes/hash, with that manifest descriptor included in the evidence. The `--r1-product-qualification` entry is stricter: it binds clean H/tree/P/T/plan/checkpoint plus the five frozen authority inputs, proves distinct runtime/admin roles against one task-owned disposable real PostgreSQL with 30,685 active rows, and records exact PID/image/command/endpoint/port/log/teardown evidence for the real API, worker/SSE and Qt client. It then runs normal and 3 Mbps independently, with three fresh sessions per profile and cold/hot navigation through the actual Qt home-view button for all 14 views (168 primary operations), while a separate real client checks each cold view's row count, revision and canonical hash. Cold publication, direct feedback, cold/hot end-to-end and startup/login/main-interactive remain mutually separated; generic `view_navigation`, sample loss, skip, fallback, SQLite authority, stale no-op, full recompute, deadline or residual state is certification-tool blocked, while complete evidence that breaches a product threshold or cross-client consistency closes as `PRODUCT_RED`. Absent shaping/endpoints or any hard-budget failure produces no ready evidence. |
| Cloud business API | `test_business_api_contracts.py`, `test_business_api_read_models.py`, `test_business_api_runtime_events.py`, `test_business_api_revision_contract.py`, `test_business_api_widget_projections.py`, `test_business_api_cloud_authority_targets.py`, `test_business_api_cloud_authority_real_postgres.py`, `test_additional_compute_jobs.py`, `test_financial_view_consistency.py`, `test_ai_analysis_jobs.py`, `test_postgres_mutation_gap_closure.py`, `test_diagnostics_retention_scheduler.py`, `test_business_api_client.py`, `test_business_api_read_path.py`, `test_business_api_reports.py`, `test_project_budget_workbook.py`, `test_summary_bar_cost.py`, `test_cache_coordinator.py`, `test_cost_report_view_switch.py`, `test_report_version_dao.py`, `test_cost_report_html.py`, `test_cost_report_widget.py`, `test_master_editing_in_views.py`, `test_project_vendor_use_cases.py`, `test_project_views.py`, `test_cloud_jobs_dialog.py`, `test_mainwindow_smoke.py`, `test_source_import_buttons.py`, `test_source_ingestion.py`, `test_workers.py` | **Strong for the 2.2.2 cloud-authority contract** - covers all 14 complete revision-bound runtime views, exact project identity, one shared financial definition/revision/hash, structured cross-view difference evidence, granular OCC/conflict metadata, organization-wide non-hidden reads for active users, edit-scope enforcement, cancellation-safe bounded PostgreSQL notifications, and double-cancelled list/latest event queries that finish driver cleanup before returning a pool lease, same-snapshot source manifests, exact-cursor materialization reuse plus user/membership/cursor cache-key invalidation, the complete internal FLOW reader with the unchanged external 500-row cap, one shared bounded async PostgreSQL pool, seven-day server session age, cloud-only retained widget edits, every persisted job handler, deterministic dependency ordering for global and exact-target compute runs, keyset reads, retention and rollback-hash contracts. Conditional tests restore the exact production dump into disposable PostgreSQL, dynamically enumerate every expected CostFlow business relation from the migration-043 manifest, apply the candidate migrations and exercise runtime-role mutations, source history, report capture and cutover schema; live production is never hit. |
| Read-only source inspection | `test_source_data_read.py`, `test_source_data_viewer.py` | **Strong focused contract coverage** - verifies PostgreSQL-only app routing, raw/canonical/provenance rendering, row content hashes, all-active-user non-hidden read access separated from edit scope, revision-bound project cursors, three-source filtering, no-project rows, cancellable off-UI-thread reads, immediate dialog feedback and authoritative repaint without a local fallback. Live two-client permission parity remains a staging check. |
| Cloud migration readiness/export | `test_cloud_migration_readiness.py`, `test_cloud_migration_export.py`, `test_cloud_migration_compare.py`, `test_cloud_migration_bundle_verify.py`, `test_cloud_migration_cutover_evidence.py`, `test_cloud_migration_cutover_packet.py`, `test_phase9_final_data_invariants.py`, `test_phase9_repair_split_rows_from_local_authority.py` | **Strong for read-only cutover tooling** - covers readiness report generation, blocker/orphan/pending/conflict summaries, JSON/Markdown report writing, export manifest/JSONL output including `inventory` vs `comparison` bundle metadata plus machine labels/readiness summary, exclusion of do-not-migrate tables, bundle-kind validation, manifest-level bundle comparison reports, manifest-to-file integrity verification, cutover-evidence verdict generation from readiness+bundle artifacts, final cutover-packet generation with operator-supplied backup/release refs, Phase 9A business-view invariant comparison, and dry-run production split-row authority repair planning before any explicit production write |
| Phase 7 read-plan closure | `test_business_api_read_models.py`, `test_vendor_supplier_projection_jobs.py`, `test_phase9_business_api_deploy.py`, `test_release_222_contract.py`, `test_leaf_flow_projection_jobs.py` | **Focused/static regression coverage with separate real-PostgreSQL recovery evidence** - tests cover missing, stale-batch, stale-revision, unproven-uniqueness and missing-key fail-closed paths; exact Python-casefold legacy updates; ordered hash-bound 042+043 deploy readback; generated-column/index-definition drift rejection; and strict upgrade receipt ordering. Full-scope projection and cost-code scans read active manual rows and cell overrides with organization-scoped queries, preserve the same record-key/record-ID sibling grouping and editable-field filtering, avoid redundant raw-JSON source transfer, and compact persisted manual-row worker IPC without changing COPY bytes; partial scopes retain exact array filtering. The bounded recovery run separately exercised the real PostgreSQL worker entry, migration upgrade/reapply and legacy-key backfill; this row is not a full release gate. |
| 2.2.2 authority cutover and promotion | `test_release_222_contract.py`, `test_business_performance_binding.py`, `test_phase9_windows_sandbox_config.py`, `test_phase9_capture_business_restore_expected.py`, `test_phase9_restore_business_verify.py`, `test_phase9_application_restore_gate.py`, `test_phase9_acceptance_evidence.py`, `test_phase9_projection_performance_collect.py`, `test_phase9_staging_client_performance.py`, `test_phase9_public_ingress_cutover.py` | **Strong for fail-closed planning and release ordering** - binds one exact H/source archive across BUSINESS, PRODUCT, FULL-CLOUD, application restore, performance, the unique full quality gate and the single no-cache signed build. FULL-CLOUD fixture preparation mechanically generates and immediately reparses the exact 11-import shipping matrix, binds its file/row hashes in one manifest, and prepares 63/10/11/14 scenario identities without caller-supplied results; both BUSINESS and FULL-CLOUD use the same release/database/session-bound managed loopback API factory and always stop it after execution. The 63-mutation producer and exact single-job executor run concurrently so the bounded compute queue cannot deadlock the matrix, and Qt teardown drains retained workers through the shipping scheduled-close lifecycle before task resources are released. That runtime contract carries the complete release identity including the 30,685-row canonical snapshot count, and the tracked adapter server selects a psycopg-compatible selector event loop before Uvicorn starts on Windows. Restore dynamically derives and hashes the complete expected CostFlow relation set through migration 043 and the expected manifest; no fixed table count is accepted. Restore child exceptions and database evidence are persisted before task-owned container cleanup, both independent children are still visited, and performance/query-plan entry failures write the declared sanitized RED artifact instead of exiting without evidence. The signed asset set requires Setup, Portable and Full Setup, with independent signed-image GUI acceptance. Before the first production write, deployment verifies and rehashes the production DB/service/env/compose/Kong/feed/firewall backup receipts, then applies ordered migrations 042 and 043, reads back their exact ledger/schema/generated-expression/index-definition identities, quiesces the legacy writer, upgrades and verifies old match keys, restarts, and requires the post-restart readback in that strict receipt order. Public ingress executes the bound close/reopen/close sequence and finishes with 8443 closed. Asset, tag or GitHub Release interruption resumes only after same-identity readback; mismatches fail closed. |
| 2.2.2 business semantic parity | `test_semantic_parity.py`, `test_semantic_parity_actual_producers.py`, `test_semantic_parity_evidence.py`, `test_semantic_composite_oracle.py`, `scripts/phase9_semantic_parity.py`, `scripts/phase9_semantic_parity_evidence.py`, `scripts/phase9_semantic_parity_legacy_adapter.py`, `scripts/phase9_semantic_parity_cloud_adapter.py`, `business_api/semantic_parity_producers.py`, `business_api/semantic_view_surface.py` | **Fail-closed executable shared-semantics coverage** - binds one exact candidate commit/tree/source archive and applies the composite Oracle rule by rule: exact 2.1.27 only for project/address, vendor-name and Cost Code recognition, mature 2.2.0 P1 for all other calculations and behavior, then approved 2.2.2 overrides. The actual fourteen-view surface is rebuilt independently from raw rows, presentation/widget payloads, financial contract and manifest; producer-synthesized bridge hashes cannot establish PASS. Numeric cells emitted by the real Qt presentation layer are normalized only at that actual-display boundary: empty display values mean zero and valid comma grouping is removed, while malformed grouping, arbitrary text and all reference/Oracle numeric inputs remain fail-closed. Cost Report and Project Budget bind widget source rows to the same normalized runtime rows after removing only the fixed `runtime_presentation.v1` structural fields injected for Qt; every native business field still matches exactly and any business-value drift fails closed. Canonical evidence must carry the complete Ramp-v2 form, Link-parent, fingerprint, occurrence, raw/content hash, provenance and currency binding. The evidence-only worker applies the already-approved 3,075/25/1 initial Ramp reconciliation to its private copied SQLite Oracle, migrates record-id references without changing the immutable source database, and then materializes the frozen recognition overlay so exact 2.2.0 DAO-backed presenters consume the same recognition. The Cloud view-oracle worker repeats that reconciliation before canonical hydration, then installs the exact PostgreSQL projection rows so the 2.2.0 P1 presenters consume the same 30,685-record identity set rather than stale pre-Ramp-v2 keys. A deterministic cost-report snapshot is built with the exact 2.2.0 snapshot service only inside that disposable copy; later tables absent from the exact baseline remain empty rather than being treated as historical behavior. The cloud baseline submits report-snapshot work only for authoritative rollups that already bind a current budget version, matching the server handler's fail-closed contract instead of including unrelated budgetless projects. Every baseline or mutation-returned job set, plus every transitively enqueued run-scoped projection job, is executed through the authenticated, exact-job-set `/jobs/run-once` PostgreSQL path until the complete closure has successful receipts before terminal readback; merely enqueueing any layer of work is technical RED. Terminal database operation readback binds only durable mutation and `/jobs` submission IDs, excludes executor-only `/jobs/run-once` request IDs, and persists the validated child payload plus exact expected, observed, missing and extra ID sets before temporary cleanup on failure. Run-owned fixture teardown uses a separately supplied loopback admin cleanup DSN bound to the exact same disposable database; runtime API/readback operations remain on the least-privilege role, and missing, mismatched or delete-ineligible cleanup credentials fail before any mutation. After run-scoped mutation and finance fixtures are read and removed, the cloud adapter rebuilds the complete baseline projection dependency chain before taking formal PostgreSQL/view readback, so transient fixture rows cannot contaminate Cost Code, contract or downstream view evidence. Cost-code correctness identities mechanically normalize the desktop `cc-…` row prefix to the cloud `scope:…` prefix at the evidence surface only; recognition and persisted business identity are unchanged. A candidate-only cent-residual repair is classified as `KNOWN_BUG_FIXED` only when it restores exact authoritative parent-amount conservation; a candidate that still does not conserve remains RED. Cost-code display evidence identifies a detail placement by stable Cost Code scope plus source row id, and accepts the exact 2.2.0 contract label shape of either one or two scope lines per amount line. Parent-amount evidence keeps canonical raw amounts separately bound while using exact 2.2.0 mature active-leaf totals for Speed/Payment conservation. The supplier reference fixture applies exact 2.2.0 confirmed-leaf/name grouping to the current canonical engine leaves, including all 3,620 Ramp rows, rather than stale SQLite split rows; the cloud supplier display applies the same exact P1 two-decimal boundary after PostgreSQL aggregation. Worker reference rows retain exact applied-payment totals, and project sub-row detection reuses `derive_parent_id` so leading-zero identifiers such as `S0069-01` retain the 2.2.0 parent convention. Before any cloud run, the adapter rejects leaked semantic/golden Cost Codes and prior semantic baseline report snapshots; run-created Cost Codes are identity-checked and removed after their mutation/readback receipt but before business views are read. Failed runtime, adapter and nested recognition/calculation Oracle subprocesses durably expose their exact step, ID, return code, bounded secret-redacted stdout/stderr metadata, safe exception and child output before temporary cleanup; the parent propagates that same child outcome while DSNs and tokens remain excluded. Missing/extra identities, field drift, amount non-conservation, duplicate persistence, incorrect Oracle metadata and any uncovered rule are RED. |
| 2.2.2 product behavior and performance parity | `test_product_behavior_parity.py`, `test_product_behavior_runner.py`, `test_product_behavior_real_ui.py`, `scripts/product_behavior_runtime_required.py`, `scripts/phase9_product_behavior_parity.py`, `scripts/phase9_product_behavior_runner.py`, `scripts/phase9_product_behavior_real_ui.py` | **One inventory-derived real-UI matrix, with strict oracle separation** - the `v2.2.0-phase9` tag at commit `265c93f...` is the static, reference-only PRODUCT feature baseline; exact 2.1.27 commit `08a6e0c...` is recognition-only provenance for project/address, vendor-name and Cost Code recognition, and no old package is executed or measured. Stable `costflow_action_id`/object names are the primary static control identity across module relocation; runtime variables may not masquerade as stable IDs, while path, owner and visible text remain auxiliary fingerprint evidence. Mutually exclusive runtime branches register each stable action once, while the harness resolves the shipping top-bar menu tree as one QAction group, visits each QAction and QMenu identity at most once even when menus are shared or cyclic, and proves toolbar undo/redo through actual `QUndoStack` index/state changes. Import roundtrips use a real current-page CSV action only from an exportable authoritative grid projection; after the confirmed receipt, the harness drains the confirmed `operation_id` plus any transitive child operations through the existing exact-job runner before primary export and second-client readback, and fails closed with that operation identity when no durable jobs exist, so both clients observe one stable revision and content hash. Same-view primary readback explicitly requests a fresh authoritative snapshot before comparing its revision and content hash with the second client. Project Budget retains its independent import revision proof while using Cost Summary for CSV and second-client row readback. Direct-CRUD representative identities include the raw-output path SHA-256 plus the fixed run dimensions, so one atomic retry is stable while distinct formal roots cannot replay a stale idempotency receipt. A commit/tree- and SHA-bound runtime-required manifest may omit only exact static identity plus fingerprint matches or file-backed terminal test nodes bound to both versions; the evaluator regenerates that manifest and rejects shortened IDs, forged evidence hashes, unknown entries and unexecuted gaps. Formal BUSINESS binding requires and validates every release identity field consumed by PRODUCT while permitting additive evidence metadata; a Gate that repeats release identity must match those required values, while a frozen hash-bound Gate may rely on its paired scenario as the single identity carrier. The real Qt harness therefore executes only unresolved operations/scenarios but merges static, cited and runtime evidence back into the complete `UNCHANGED` / `APPROVED_CHANGE` / `KNOWN_BUG_FIXED` / `OBSOLETE_LOCAL_ARCHITECTURE` / `MISSING_OR_DRIFTED` / `UNRESOLVED` matrix. Retired SQLite DAO, SyncEngine, sync queue, fallback or other local shared-business authority may use `OBSOLETE_LOCAL_ARCHITECTURE` only with an explicit user-decision pattern; missing runtime evidence is always `UNRESOLVED`, and both final error classes must be zero. Existing focused 14-view routing is never promoted to old-versus-current product PASS. Focused real-UI adapter regressions bind the actual translated split-row QAction in both languages, use view-owner ancestry plus stable action IDs to disambiguate repeated labels, preserve the same-level Project Info choice between cloud project and area import lifecycles, await the current permission snapshot before import entry, exercise contract-link context actions, and fail closed while summing visible amount columns including accounting-format negatives. The SSE regression proves that an authoritative FLOW replacement retains the selected cloud identity and scroll position across the real clear-and-republish path. A cancelled PostgreSQL change wait completes its current bounded native slice and returns the inactive connection lease before propagating the caller's cancellation. Only the confirmed generic create/delete/restore operations of the eight listed read-only or derived views are recorded as `NOT_APPLICABLE`; their edit, import, version, filter, search, sort, refresh, export, link and typed-mutation entries remain required. Performance targets only the current 2.2.2 exact H and records the Qt-to-cloud path for every required entry across production/2x and normal/3Mbps dimensions. The 12-run performance collector emits no Phase 5 scenario rows, retains all 218 operation mappings, and executes exactly seven physical measurement-source families; Phase 5 terminal and rebind authority remain external to the collector. Each fixed-plan row now verifies the secret-environment working DSN and strong clone proof, runs only the portable-Python two-worker generic Business API around one real-UI child, proves the same content afterward, and records a secret-free ordered lifecycle receipt; Auth/Admin/router remain controller-owned temporary prerequisites. The formal evaluator requires all 12 ordered receipts and exact database, release fingerprint, content proof, Python and endpoint identity. Measurements fail closed on feedback, explicit P95 and maximum stable/server/projection/propagation latency, Qt event-loop gaps, local business writes, full-table/full-rebuild/sync-loop regressions, incomplete cloud paths and mixed/stale snapshot publication. Evidence reports every operation plus slowest Top N and explicitly records `performance_target=2.2.2_exact_h` and `oracle_performance_usage=REFERENCE_ONLY_NOT_MEASURED`. Focused coverage also proves that current success and failure envelopes preserve the fixed outer runner phase, reject unknown phase values and retain the Phase 5 candidate default when the phase variable is absent. |
| 2.2.2 deterministic business golden scenario | `test_phase9_golden_business_scenario.py`, `scripts/phase9_golden_business_scenario.py` | **Strong offline contract coverage plus an explicit staging runner** - creates one deterministic project/vendor/contract/budget/off-process-cost plus Ramp and Payment rows only through accepted Business API mutations/imports. Ramp and Payment use dedicated `phase9.fixture.golden.*` source keys, so source-replacement semantics cannot tombstone the real `ramp`, `payment_lark`, or `speed_lark` authority sets. Their fixed import types are exposed only when the API process starts with the exact staging flag `COSTFLOW_PHASE9_FIXTURE_IMPORTS=1`; the normal production import surface cannot select those fixture namespaces. The evidence publishes the exact fixture keys, excludes them from production parity, and requires operator cleanup after acceptance. The scenario scopes the split rebuild to its fixture Ramp source, waits for persisted split/contract/project jobs, verifies same-row representative facts and project-bound financial identities, then requires all 14 normalized snapshots to converge by revision and content hash across two authenticated contexts. The Payment import is confirmed by its durable import result, while the Payment view is checked against its real project/cost-code/payment aggregate rather than raw import-only request metadata. Job waiting preserves its bounded timeout and performs one final authoritative observation at the exact deadline so a terminal lease completion cannot be rejected from the immediately preceding stale status. The emitted `costflow.phase9.golden_business_scenario.v1` artifact fails closed on incomplete views, failed jobs, calculation drift or any local shared-business event in the scenario adapter's authority trace; its verified-snapshot cache is process-only. Real host/Sandbox execution remains a staging gate. |
| Phase 9 terminal credential boundary | `test_phase9_terminal_credentials.py`, `scripts/phase9_terminal_credentials.py` | Requires ACL-protected DPAPI or controlled-environment delivery, rejects secrets in subprocess arguments, and proves decode, DSN and connection failures emit stable codes plus bounded sanitized exception/stream evidence across stdout, stderr, traceback, JUnit and JSON. Child streams retain bytes/SHA-256 and redacted text; raw credentials are never serialized. |
| Retired Local Rescue | `test_local_rescue_service.py`, `test_local_rescue_dialog_i18n.py`, `test_cloud_authority_sqlite_guard.py` | **Historical coverage plus shipping exclusion** - the old rescue-to-sync-queue flow is retained only for migration/rollback tests and is not reachable in the 2.2.2 cloud runtime. |
| Retired local save | — | **Not a 2.2.2 product operation** - shared-business writes use typed API mutations and PostgreSQL authority. |
| Crash guard | — | **None** |

Controlled-release test coverage constructs the consumable signed-build and
Phase 8 evaluator inputs, then fail-closes on current-H, immutable historical
descriptor, delta bytes/SHA and signer tampering. Its positive path carries all
41 external-controller action/diagnostics descriptors through evaluator
readback; string-only script assertions are not release reachability evidence.

Focused projection/cancellation coverage in
`test_leaf_flow_projection_jobs.py`, `test_compute_job_cancel_progress.py` and
`test_phase9_staging_client_performance.py` proves that every configured
parallel lane uses the initialized process worker without a parent CPU thread,
automatic and manual projection share the persistence queue while computation
overlaps the leaf delete without changing automatic-then-manual COPY ordering,
progress has a single monotonic publisher,
and cancellation or cleanup failure drains or terminates every owned worker
without being hidden. The 500 ms progress / 1,000 ms stable-cancellation budgets
remain fail-closed.

Product-behavior parity keeps modal-safe QAction/button cancellation active
through any QThread started by that interaction.  It pumps the queued GUI
completion under the existing bounded behavior timeout, rejects the resulting
dialog or popup, and records the worker/modal observation before continuing.
During real-UI teardown, the task-owned HTTP transport closes before snapshot
and change workers are joined, so an in-flight network read cannot outlive Qt.

The final approved 2.2.2 money boundary sums PostgreSQL numeric values as
Python `Decimal`, rounds once after aggregation to two places with
`ROUND_HALF_UP`, and rejects binary-float aggregation. Gate propagation is
limited to the exact approved vendor totals `VEN-0167=117211.78` and
`VEN-0347=201408.97`; Payment adjudication `D221-023` binds the authorized-Oracle
legacy total `5432120.54` to the approved detail-consistent total `5448687.17`.
Unrelated semantic differences remain strict RED.

The formal semantic runtime keeps the generic HTTP timeout for normal local operations, but gives the runtime manifest and snapshot reads a bounded 120-second window. Those two views can legitimately serialize the complete 30,685-record Flow payload; a transport timeout remains technical RED and still preserves the sanitized child outcome.

Phase 2 focused additions:

- One shared parameterized collect-all contract covers the six top-level
  Semantic, PRODUCT, FULL-CLOUD, Restore, Performance and Release families;
  independent collector, environment, semantic and blocked outcomes do not
  stop later finite IDs, and every blocked item names its exact dependency.
  Application restore continues from an independent business verification RED
  to migration verification. Restore inventories the complete public schema,
  rejects unapproved extra relations and allows only the migration-ledger
  infrastructure table outside the migration-derived business manifest.
- Ramp complete-form identity/reconciliation, legacy-state migration,
  PostgreSQL retirement/reactivation and the restored real Data-menu import
  help are covered by `test_ramp_identity_v2.py`,
  `test_ramp_reconciliation.py`, `test_ramp_legacy_migration.py`,
  `test_postgres_ramp_reconciliation.py`, `test_postgres_import_lifecycle.py`
  and `test_import_help_dialog.py`.
- Strict runtime rows, native Payment/Metrics evidence, revision/scope derived
  caching, exact immediate-parent Cost Code hierarchy, revision-bound Payment
  widget reuse, stale-publication clearing, zero local authority and type-safe
  human-readable attachment-count handling in Cost Code/Fee Category reads are
  covered by
  `test_analysis_projection_read_model.py`,
  `test_analysis_projection_desktop_authority.py`,
  `test_analysis_projection_ui_entry.py`,
  `test_business_api_widget_projections.py`,
  `test_business_api_read_path.py`, `test_cloud_view_authority.py`,
  `test_cloud_authority_sqlite_guard.py` and
  `test_financial_view_consistency.py`.
- The challenge-bound signed process, FULL-CLOUD runner contracts and
  performance/recovery/release entry hardening are covered by
  `test_signed_gui_acceptance.py`, `test_phase9_windows_sandbox_config.py`,
  `test_phase9_full_cloud_authority_terminal.py`,
  `test_phase9_full_cloud_authority_ui_driver.py`,
  `test_phase9_golden_business_scenario.py`,
  `test_phase9_acceptance_evidence.py`,
  `test_phase9_projection_performance_collect.py`,
  `test_phase9_staging_client_performance.py` and
  `test_release_222_contract.py`. The focused projection tests require the
  self-contained image dependency set, accept exactly four cores and 4 GiB,
  reject other cgroup limits, and require the evaluator to enforce that same
  constant-backed memory contract. Signed-process import acceptance drives the
  real Startup, Ramp-form, file-picker and preview-cancel dialogs; its
  pre-trigger deadline is also enforced by a task-owned watchdog thread that
  records the exact shown-dialog state and requests both native-window and Qt
  queued rejection for only that window-owned modal path. The watchdog is
  joined on success and failure, so a nested Qt timer stall cannot leave
  `StartupDialog.exec()` or a release-acceptance worker running indefinitely.
- Cloud session-boundary propagation and Qt worker lifetime ownership are
  covered by `test_business_api_session_boundary.py`,
  `test_raw_file_import_client.py`,
  `test_permission_customize_cloud_async.py` and
  `test_qt_authority_lifecycle.py`. These tests exercise the real typed
  auth-error path, stale-editor invalidation, worker replacement and bounded
  close/update drain rather than injecting only a final UI callback.
- Projection completion delivery is covered by
  `test_additional_compute_jobs.py`,
  `test_compute_job_cancel_progress.py`,
  `test_business_api_runtime_events.py`,
  `test_business_api_client.py`,
  `test_phase9_full_cloud_authority_ui_driver.py` and
  `test_postgres_ramp_reconciliation.py`. They require immutable
  completion-event replay, no event for cancellation/failure/no-op work, the
  cursor-before-payload snapshot boundary, per-job exact claims without serial
  pre-leasing or global fallback, and independent validation of the server's
  actual event scope/id/hash/metadata. The existing real Qt driver follows the
  exact Ramp job set through projection, SSE, a newly verified
  `cost_summary` snapshot, grid application and paint. The driver also owns
  the two audit-only complete-form replay observations and the ten approved
  controlled Ramp cases. Its dirty focused observation is reused by the
  post-exact-H binding step rather than rerunning the import, and it remains
  non-terminal evidence until that binding succeeds. Phase 3 propagates the
  scenario timeout into the real source-import client and, before the
  disposable UI process exits, closes both desktops, drains deferred Qt
  deletion and joins the bounded diagnostics worker so accepted observations
  cannot be followed by a process-shutdown access violation.
- The same driver exposes the only Phase 3 focused loopback API factory. It
  accepts only hash-bound non-formal focused/prepare/controlled contracts, an
  explicit `127.0.0.1`/`localhost` API port and the exact disposable PostgreSQL
  database name derived from the scenario fingerprint, reached as the
  restricted `costflow_business` role. Its two
  environment-indirect bearer tokens map to distinct canonical account/session
  UUIDs with fixed `super_admin`/`editor` roles in one organization/project;
  password operations, remote clients, production/Supabase/SQLite targets and
  missing PostgreSQL session enforcement fail closed. The factory constructs
  the real PostgreSQL read model plus one shared async pool for repository,
  session, account-security, change-event and durable import-lifecycle
  components. Controlled cases clear the real-snapshot staging contract. The
  factory never connects, seeds, migrates or imports by itself, and it cannot
  claim FULL-CLOUD terminal coverage.
- Cloud analysis authority fail-closed and shipping reachability are covered by
  `test_cloud_view_authority.py` and
  `test_phase9_full_cloud_authority_terminal.py`. They prove a failed typed
  edit never reaches local analysis sinks, all six legacy analysis accessors
  stop before SQLite, and FULL-CLOUD derives its receipt from source AST
  ordering, the actual PyInstaller exclusion/filter binding and the runtime
  authority audit instead of recording a hard-coded false reachability value.
- Composite Oracle metadata coverage requires the fixed audit-only `reason`
  enum, code-derived base-to-override order and a concrete approval reference
  for every approved override. Exact Git profiles bind version/commit/tree;
  every non-Git profile still carries those three keys with explicit `null`
  values. These evidence fields never participate in source identity, content
  hashes, amounts or business revisions.
- `test_cloud_diagnostics.py` verifies terminal business signals are not
  delayed by diagnostics and that the encrypted desktop spool uses bounded
  O(1) ordinary append; the separate server retention worker still owns its
  180-day PostgreSQL policy.

Every code change ships matching tests: new pure logic → unit test under
`tests/`; new/changed window behavior → extend `test_mainwindow_smoke.py`.

Phase 4 recovery regressions in the existing semantic, leaf-projection,
financial-rollup and analysis/read-model test files exercise the real projection loop for canonical
source-amount allocation, partial-manual recognition protection, financially
independent contract attribution, deterministic worker grouping, displayed
hierarchy scopes, exact Metrics table builders, Project Budget JSON aliases and
stable Cost Report capture selection. They also retain active-project supplier
eligibility, cross-system revision independence, strict same-system revision
binding and cent-level conservation. Formal recovery keeps the raw canonical
source amount independently bound while both leaf sets conserve against the
exact mature P1 effective-parent amount. Speed and Payment persisted trees are
reused as the mature P1 split authority before the current recognition overlay.
Ramp persisted trees are reused only when genuinely user-modified and otherwise
recomputed from current source authority. Cost Code scans remain eligible to
recompute persisted automatic trees rather than deleting them as empty
candidates.
The regressions also bind Ramp leaf/parent row prefixes to the canonical
`record_id`, require canonical semantic-record lists for Cloud footers, preserve
total-only financial totals through Cost Code enrichment, retain unmatched
non-empty fee-category Cost Code identities and descriptions, omit blank and
explicit-zero Flow semantic amount cells, preserve canonical source precision
at PostgreSQL flow readback, and select the newest immutable Cost
Report capture per project. Cost Code runtime rows reuse the mature detail,
attachment, dynamic-flag, split-level and recognized-code display contracts.
The Cloud calculation worker now emits the supplier
presenter, full Cost Code display and all four native widget Oracles over that
same PostgreSQL projection; their existing receipts are attached to the current
composite view before any shipping comparison. Every frozen calculation view
must contain a list of mapping rows; malformed worker output fails closed
instead of becoming an empty view. Profile-approved legacy-to-current view
deltas are enumerated separately. A leaf approval authorizes a view detail
delta only when the authoritative producer emits an exact
`(approval_id, leaf_identity, view, record_identity, semantic_field)` tuple,
the approved leaf change matches that tuple, and the target record/field is
present in the canonical Cloud projection. Field-only, wildcard,
leaf-identity-as-record-identity and implicit aggregate/widget propagation are
forbidden; missing, malformed, duplicate or unverifiable tuples fail closed.
The Cloud evidence adapter enumerates canonical leaf-to-vendor matrix tuples
before the Gate observes any RED. The Gate activates only tuples whose exact
leaf and approval ID are already approved, then independently rebuilds the
active-project, vendor-name-grouped aggregate and requires the complete
difference set to match. Worker roster ordering instead uses deterministic
binary text collation and remains a strict, unapproved comparison. Footer and
summary differences still require the exact
validated section receipt, while actual-view and Cloud-to-account comparisons
remain strict and do not consume leaf approvals. Cost Code detail
identity includes its parent scope, and only nested cross-system revision values
are normalized; same-system revision, content hashes and non-approved business
fields remain strict. Approved 2.2.2 view sections are skipped only when the
validated legacy section receipt names that Oracle and a concrete approval.
Contract fixtures take their base revision from the authoritative ledger row,
finance fixtures use three distinct real leaf Cost Codes so the P1 per-code
maxima stay independent, and project-scoped Flow/analysis reads return the
complete source-record hierarchy whenever one sibling leaf is in scope.

### Reality Rebaseline 3 projection and authority coverage

- Cloud analysis projection coverage is provided by
  `test_analysis_projection_read_model.py`,
  `test_analysis_projection_desktop_authority.py`,
  `test_analysis_projection_ui_entry.py`,
  `test_vendor_supplier_projection_jobs.py` and
  `test_additional_compute_jobs.py`. Together they cover scoped server
  projections, vendor/supplier materialization, API pagination/revision/hash
  validation, exact Cost Code parentage, revision-bound Payment widget reuse,
  encrypted cache revalidation, local-compute prohibition and UI entry/repaint
  behavior. `test_product_behavior_real_ui.py` additionally covers deleted
  QAction cache recovery, serialized two-client loads, ordinary-operation SSE
  listener isolation, terminal Qt signal draining and real-listener SSE state
  preservation.
- Cloud runtime recovery retirement is covered by
  `test_cloud_recovery_retirement.py` and
  `test_phase9_runtime_authority_audit.py`, including explicit separation of
  normal authority findings from allowed recovery/diagnostic findings.
- The Phase 9 shadow gate uses distinct PostgreSQL bindings: the restricted
  `costflow_business` runtime binding executes business contracts, while the
  migration/admin binding is limited to isolated-fixture setup, migration
  metadata inspection and cleanup. Missing or identical bindings fail closed.
  Its ordered 013–042 catalog writes canonical LF-normalized SQL hashes.
  Versions 013–035 retain their historical LF/CRLF compatibility, while a
  fixed exact-filename allowlist accepts only the deployed, independently
  measured 031 and 036–041 ledger hashes without rewriting those rows. Migration
  042 remains canonical-only. The historical 031 fingerprint-output shape is
  accepted only because the code-owned 038 migration mechanically converges it
  to the current `job_id` primary key and `(source_key, output_revision)`
  uniqueness. Arbitrary content or renamed files remain RED. The real-PostgreSQL
  contract tests select the Windows-compatible asyncio loop before opening
  psycopg asynchronous runtime connections.
- Off-process financial authority is covered by
  `test_financial_authority.py`, `test_financial_authority_postgres.py` and
  `test_off_process_payment_ui.py`: pure simple/complex Golden formulas, a real
  PostgreSQL parent/child mutation and RLS round-trip, and the paid-cell dialog
  entry/repaint path all share the same stable identities and revisions.
- PRODUCT reference inputs are immutable and non-executable during the 2.2.2
  candidate run: the 2.2.0 tag/source inventory supplies the static operation
  baseline, while the bound 2.1.27 reference evidence supplies only the three
  recognition families. Only the current 2.2.2 candidate executes the Qt
  operation/scenario matrix; missing current runtime coverage remains RED.

Historical migration/sync coverage retained for regression only:
- `tests/test_cloud_diagnostics.py`, `tests/test_business_api_client.py` and
  `tests/test_business_api_contracts.py` verify Phase 9A structured cloud
  diagnostics: server-side login diagnostics, admin-only diagnostics listing,
  API request metadata upload, redaction and failed-upload queueing.
- `tests/test_project_views.py` verifies `ChangeEnvelope` payload metadata for
  project profile, pending-cost, project mapping, column preference and
  custom-column writes through `BusinessEditService`.
- Queue-level `_change_envelope` fallback for legacy `sync_queue` is tested but
  is not shipping authority evidence.
- `tests/test_source_ingestion.py` and `tests/test_sync_entity_flow.py` cover
  retired source-sync migration seams.
- `tests/test_local_rescue_service.py` covers the old-local-data rescue path:
  submit project package, approve as admin and enqueue accepted rows through the
  standard mirror sync lane. This is retained only as migration history; the
  shipping UI has no rescue/sync entry and runtime counters must remain zero.
- Phase 9A security coverage adds `tests/test_admin_service_security.py` plus
  business API contract assertions for production-closed docs/OpenAPI, body-size
  rejection, generic login errors, temporary username/IP login lockout, disabled
  public account requests and strong admin-created/reset passwords.
- Desktop and server login hardening uses `tests/test_login_gate.py`,
  `tests/test_account_dialogs_i18n.py`, `tests/test_business_api_g2b_security.py`,
  `tests/test_business_api_contracts.py` and `tests/test_admin_service_security.py`
  for remembered-user forced password change, Business-API current-password
  verification, server-side AAL2 enforcement, DPAPI-secret clearing, other-session
  revocation/audit, operator-only break-glass recovery, blocked offline entry and
  strong self-service password rules. Provider-specific English rejection text
  never crosses the Business API boundary; stable error codes drive the active
  Chinese/English desktop message while diagnostics retain only sanitized IDs.
- Historical Phase 9S recorded the last successful online login timestamp and
  downgraded remembered offline sessions. Shipping 2.2.3 instead requires
  online validation and displays no shared business data offline; the same gate
  hides admin affordances whenever the session is not current.
- CostFlow 2.2.3 desktop and release-acceptance TLS use the filed public
  `api.costflowx.com` domain with the operating-system CA store and hostname
  verification. Phase 9 environment discovery no longer derives a desktop URL
  from the SSH host/Kong port, remote HTTP probes use a verified default SSL
  context, and the Windows Sandbox probe has no certificate-validation bypass.
  The old IP/self-signed public `8443` endpoint is not a desktop fallback and
  has no 2.2.1 transition period. The user confirmed no actual users since
  2.2.0, no legacy compatibility need and no known external dependency, so the
  release contract has no 24-hour access-log audit gate. Before closure, the
  machine gate links a passed full-entry production smoke and verifies the exact
  close/reopen/readback operations with a real Tencent Lighthouse tool/version,
  secret-free identity context, provider readback, elapsed time and original-rule
  hash. It then changes only the identified public TCP/8443 rules, proves
  container networking unchanged, and requires a hash-bound public-Internet
  runner with globally routable egress to show the old endpoint unreachable and
  every public-domain entry healthy. Any failure after closure requires actual
  provider reopen/readback evidence. Container-internal communication remains
  untouched. The explicit provider executor is limited to the fixed
  `Describe → close → Describe → reopen → Describe → close → Describe`
  sequence. It stores each raw stdout/stderr as a separate immutable artifact
  and hashes the exact argv, but never interprets the provider response or
  claims a closed/reopened state; the snapshot plus public-probe verifier remains
  the fail-closed state gate.
- The single final 2.2.2 `Build` phase has no `SkipBuild` path and refuses an
  existing or repository-contained build workspace. PyInstaller work/dist and
  Velopack release output therefore begin in one new repository-external
  workspace; a prior package may be read separately for delta input but no
  2.2.2 output is reused. The frozen Phase 3/7 source archive is supplied by
  path and rehashed rather than replaced by a temporary `git archive`.
  `costflow.signed_build.v1` takes the formal BUSINESS scenario and GREEN Gate
  as inputs and binds the same release version, commit, tree, source archive
  path/hash, migration ledger, canonical snapshot, fixture/runtime manifests,
  Oracle profile and database fingerprint, plus signer, Setup, Portable ZIP
  and inner executable, full package and feed hashes. The Windows host
  revalidates all eleven identity fields before launching the independently
  accepted signed bytes from a task-owned fresh install; the optional Sandbox
  wrapper uses the same fail-closed input contract. The host witness records the
  real PID/process image path, image hash and Authenticode identity. The
  launched signed process itself executes
  the QTest acceptance flow and returns a per-run random challenge; an outer
  witness independently reopens the process image and verifies its hash,
  signature, PID and receipt binding, so a source-tree harness cannot stand in
  for the signed executable.
- Prepared promotion no longer accepts the legacy aggregate `staging` claim.
  It explicitly requires BUSINESS, PRODUCT `candidate_behavior`, FULL-CLOUD,
  application restore, `current_source_performance`, the full quality gate,
  signed-build manifest, actual launched image and
  `signed_gui_acceptance`, plus deployment/smoke/ingress evidence. Every node is
  re-read and matched to the signed-build eleven-field binding; the actual
  launched-image receipt is derived from the same signed-GUI evidence rather than
  a caller assertion.
- The production application deploy defaults to a purely offline plan: no SSH,
  remote read or remote mutation occurs without `--apply`. Apply is production
  only and validates a clean exact commit/tree/source-archive binding plus
  operator and rollback evidence before remote inspection; it then performs
  Compose build/replacement/Kong restart and reads back both the deployed source
  binding and running image identities. Production smoke covers Auth, Business
  API, Admin API and AI Gateway with system-CA hostname verification and exits
  nonzero on any blocking failure. `MIN_CLIENT_VERSION=2.2.2` is promoted only
  after every version asset and the feed-last manifest have been fetched
  without cache and matched by size/hash; a partial upload can never raise the
  client floor. After post-promote smoke, the explicit
  release finalizer proves local and remote `main` fast-forward ancestry,
  performs a non-force main update, creates and reads back annotated `v2.2.2`,
  publishes every prepared asset with `gh release create`, verifies asset
  size/SHA through `gh release view`, and emits the GitHub Release evidence that
  the independent terminal manifest requires.
- Phase 9S now also forces `admin` / `super_admin` desktop sessions to finish a
  verified TOTP enrollment before the main window opens when no verified factor
  exists yet; the client clears any stale unverified TOTP factor, renders the
  returned QR/secret locally, and only proceeds after `challenge_and_verify`
  succeeds.
## 10. Build, run & quality gate

`check.ps1` is the single retained product quality Gate. Development uses
focused tests and touched-file checks; the complete Gate runs once after the
2.4.0 candidate version, documentation, and release entry are frozen. It runs
compile/import validation, active pytest lanes, serial Qt/TLS coverage, a
required disposable-PostgreSQL lane in release qualification, Ruff, generated
documentation validation, JUnit, and a real exit code. Retired 2.2.2 formal
schema, exact-41, evaluator, P/T, and checkpoint tests remain Git history but do
not participate in this Gate.

The 2.2.3+ `release.ps1 -ReleasePhase Build` branch accepts only an exact-H GREEN
`costflow.quality_gate.v2`, a frozen source archive, a new repository-external
workspace, the independently hash-bound previous-release full-package delta
baseline, and a CurrentUser certificate thumbprint. It removes inherited
file-based signing-secret state, creates signed local bytes only, verifies every
asset hash and signer, and writes one componentized build manifest. Upload, feed
publication, minimum-version promotion, main/tag, and GitHub Release are later
explicitly authorized transactions; a build never performs them implicitly.
The GitHub finalizer preflights repository release immutability before any
remote write. It creates or resumes an exact draft, uploads without clobber,
checks the complete draft asset set, and only then publishes and verifies the
immutable release. It never enables the repository setting implicitly.
For 2.4.0 those later transactions are controlled by
`scripts/release_226_tail.py`: it validates the exact-H signed build, deploy,
smoke, pre-promotion 2.3.4 feed baseline, post-promotion 2.3.4-to-2.4.0 update
canary, and finalization readbacks; defaults promotion to dry-run; requires the
conditional `scripts/release_226_cos.py` adapter for real COS writes; and
publishes only explicitly named assets with `releases.win.json` last. It never
clears business data, recursively uploads a directory, or reuses the immutable
v2.3.4 tag/versioned assets/captured feed evidence as current proof. Any
non-Build 2.2.3+ invocation of `release.ps1` fails closed and points the operator
to that independent tail; the frozen 2.2.2 phase implementation remains
historical compatibility code.

```bash
# install
pip install -r requirements.txt -r requirements-dev.txt
# one-time: git hooks (catch stale SYMBOLS.md / §8 before commit)
pre-commit install
# run the app
python CostFlow.py          # or: python -m costflow
# regenerate auto-managed docs after changing costflow/ code
python scripts/gen_docs.py
# verify docs match code (no writes; used by check.ps1 / pre-commit / CI)
python scripts/gen_docs.py --check
# focused development example: choose the existing files protecting the root cause
python -m pytest -q tests/test_cloud_view_authority.py tests/test_cloud_runtime.py
# one-button quality gate (compile + tests + lint + gen_docs --check)
powershell -File scripts/check.ps1
# local-only escape hatch when disposable PostgreSQL is unavailable;
# never candidate or release evidence
powershell -File scripts/check.ps1 -AllowMissingPostgres
```

On frozen Windows launches, `CostFlow.py` acquires the single-instance guard
before importing the heavyweight desktop window module. A second portable or
installed launch therefore closes its splash and restores the matching existing
window without waiting for the full UI import path. Plain `import CostFlow`,
`--self-test`, and non-Windows development runs keep their existing behavior.
The same launcher assigns the declared `velopack.CostFlow` AppUserModelID before
the login or main window is created, while the mutex keeps its separate portable
and installed identities.

### Automated doc enforcement
| Layer | When | What it runs |
| --- | --- | --- |
| **gen_docs write** | You, after code changes | `python scripts/gen_docs.py` → updates §8 + `SYMBOLS.md` |
| **gen_docs --check** | Quality gate / hook / CI | Fails if autogen blocks are stale (does not write) |
| **pre-commit** | Every `git commit` (after `pre-commit install`) | `python scripts/gen_docs.py --check` via [`.pre-commit-config.yaml`](../.pre-commit-config.yaml) |
| **CI** | Every push/PR to GitHub | [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) — retained product pytest lanes, Ruff, `gen_docs --check` |
Narrative sections of this file (§0–§7, §9–§11 except §8) are **not** auto-verified;
update them manually when behavior changes.
`scripts/check.ps1` invokes `scripts/phase7s_pytest_lanes.py --lane all`, matching
CI. The filename remains temporarily for command compatibility; P/T/formal
identity behavior is retired. Each lane writes JUnit plus stdout/stderr, and the
compact aggregate plus process exit are the gating result. Compile, Ruff and
generated-doc verification remain separate Gate steps. Candidate and release
invocations require an explicit-DSN PostgreSQL lane with at least one executed
test and zero failures, errors or skips; only the explicit
`-AllowMissingPostgres` local-development escape hatch may omit it. Hosted CI
partitions reuse the routine C expression, including exclusion of separately
authorized `performance_experiment` tests. The Windows fixture prepares a
separate empty `budget_preview_test` database with import migrations 020/023/024.
Linux owns both the recovery and projection-replay modules; Windows executes
its exact complement. Both receipts bind the same routine C universe and source
tree, require each selected node exactly once and reject every skip. Linux creates
an independent default-bridge PostgreSQL container with an exact CID/name,
loopback-only ephemeral port, an unprivileged role and the retained synthetic
schema. Main-container cleanup stops and retains it; only registered test sidecars
are removed after complete identity checks. A failed sidecar cleanup cannot
prevent the main-container stop attempt.

Policy-container replay still requires the retained immutable image identities
and source-pin evidence; a missing image is a configuration failure, not a skip.
The hosted supply contract is `config/ci_retained_policy_images.json`; an unset
archive deliberately blocks the Linux job before any download or Docker load.
It may be filled only after all historical image layers and configuration have
been reviewed, the exact original archive size/hash and source pins are verified,
and sharing with the private repository's existing readers and Actions is
approved. The loader uses the existing job token without expanding permissions,
verifies a specific release asset and byte hash, then loads the same open file
into the local Docker daemon and checks both original Linux image identities.
Raw archives and tokens are excluded from CI evidence uploads. The independent
local audit does not require a release asset and is not performed by the loader.
The original policy IDs identify OCI manifests, not image-config blobs. Archive
review binds each original manifest to its actual config and ordered layer graph,
then verifies DiffIDs and effective source pins. The loader requires the
containerd image store and checks both original manifest and config identities.
Only the fresh GitHub-hosted Linux job may enable that storage feature, before
any image-loading or test work. The preparation refuses desktop/self-hosted jobs,
existing containers/volumes/non-default networks, and unusual configuration
ownership or extended permissions. It preserves other daemon settings, Unix
permissions, the local socket and token/repository permissions. No local desktop
daemon is reconfigured. An already enabled store is verified without a restart.
The retained PostgreSQL index `8b963ea3...` was verified through the public
registry to Linux/amd64 manifest `68c8f729...` and config `0b42deb4...` (15.8);
these are distinct identities for the same pinned content.
These are preparation requirements, not proof that the final Gate or CI passed.
Ruff gates
all retained tests plus diagnostics newly introduced by Python files changed
since the preceding release tag. The delta check compares structured Ruff
results on both source versions, so historical debt stays advisory while a new
diagnostic on an unchanged line (for example an import made unused by deleting
its last use) still fails closed. Repository-wide formatting remains advisory;
the Gate neither mass-formats legacy modules nor mistakes historical debt for a
candidate product regression.
After lane setup, a failed compile, pytest/JUnit, enforced
ruff or generated-doc section does not suppress later sections: all section
exits are collected, one `quality-gate.json` is written, and the script
returns one aggregate nonzero exit.

The candidate/release invocation is exactly
`powershell -File scripts/check.ps1`. PostgreSQL is required by default;
`-RequirePostgres` is an optional explicit restatement, while
`-AllowMissingPostgres` is a local-development escape hatch only. The current
script accepts `-EvidenceDir`, `-RequirePostgres`, `-AllowMissingPostgres` and
`-RuffBaseRef`; it does not consume `COSTFLOW_QUALITY_*` binding variables or a
`-FormalReceipt` parameter. It writes `quality-gate.json` with schema
`costflow.quality_gate.v2`, binding the source commit/tree, tracked-clean state,
PostgreSQL mode, commands, section exits, JUnit/stdout hashes and touched-source
Ruff evidence. Its five gating sections are compile, retained pytest,
PostgreSQL contract, Ruff and generated documentation; repository-wide Ruff and
format checks are advisory. Release/build orchestration must independently
read back this receipt and verify the exact commit/tree before packaging.
The release script accepts only an already committed version in a tracked-clean
worktree, records commit/tree/source-archive identity, builds an explicit true
Portable `.portable` + `current/` layout, requires matching valid Authenticode
signers for the main executable, Setup and required Full Setup, and produces all
of them in the one no-cache build invocation. Full Setup has a separate
fresh-install/start/login/signature acceptance receipt. The narrowly scoped
`ControlledRelease` recovery entry consumes a separate legacy
`costflow.full_quality_gate.v1` receipt: a complete GREEN non-formal Gate
(`formal=false`, `ready=false`, `terminal_status=passed_non_formal`) whose clean
P/T manifests bind the exact source commit and tree being built; the same-H
source diff must be empty. The evaluator consumes the Gate's emitted `sections`
array and requires exactly four gating rows, all GREEN. This four-row legacy
contract is not the `check.ps1` v2 receipt and cannot elevate an
`-AllowMissingPostgres` run to candidate evidence. Its signed-build preflight
rehashes that current Gate
and the current 41-action operation/control inventory before any packaging;
the active task-stack database fingerprint is a required current-H input rather
than being copied from historical evidence,
while frozen Phase 2–7 GREEN evidence retains its original path, SHA-256, H and
explicit provenance/waiver instead of being rewritten as current-H evidence.
The signed manifest binds the 2.2.1 delta baseline, current full/delta packages
and feed by bytes, SHA-256 and feed relation. The controlled evaluator alone
understands this split authority: current evidence remains strict same-H,
frozen evidence is rehashed against its immutable original descriptor, and the
installed signed GUI receipt must declare one of two fail-closed execution
boundaries. `repository_external` preserves the repository-external Windows UI
controller contract: all 41 actions match the current inventory and each action
carries a rehashed product-diagnostics observation for the witnessed PID and
signed image. `frozen_signed_release_acceptance` is the release-only fallback
when ordinary interactive login cannot safely bind the loopback Admin endpoint;
it truthfully declares `internal_product_driver=true` and accepts only the
installed signed frozen process's one-use challenge/plan response, loopback
Business/Admin/Supabase endpoints, exact 41 receipt/operation/control mappings,
positive per-action signal counts, complete matrix and canonical actions hash.
It must not include or impersonate an external-controller descriptor. Ordinary
Build/formal validation is unchanged. Historical
explicitly authorized recovery switches remain fail-closed compatibility paths.
Every controlled entry still requires a clean workspace, source archive, Full
Setup and one signed no-cache asset set. Before the first production write,
deployment verifies identity/size/hash/reference/readback for
the production database, service source/image, environment, Compose, Kong,
feed and firewall backups. It then applies ordered migrations 042 through 044,
reads back their ledger, generated expressions and index definitions, upgrades
legacy vendor match keys with Python casefold while the old writer is quiesced,
and proves complete current resolution coverage before accepting the running
image.
The release hashes every promotion asset and uploads `releases.win.json` last
after each versioned object is read back and verified. If an asset upload, tag
push or GitHub Release step is interrupted, the next invocation first performs
same-identity readback and resumes only missing steps; any identity, size or
hash mismatch fails closed. The release never edits version source files.
`scripts/check-fast.ps1` and `scripts/check-layer.ps1` follow the same JUnit
verification pattern, but they write reports to the temp directory and clean
them up before exit so the worktree stays clean after local runs.
Linting: `ruff` enforces `E/W/F/I/B/UP` strictly on `tests/`; the monolith-era
modules carry advisory debt that is paid down as code is touched. Do not
mass-reformat; keep newly written/edited code clean.
### Encoding safety
Do not rewrite source or docs through PowerShell default text pipelines such as
`Get-Content | Set-Content`, `Out-File`, or ad hoc `-replace` commands. Use
`apply_patch` for manual edits. For bulk mechanical rewrites, use Python with
explicit `encoding="utf-8"` on both read and write, and write LF newlines.

After any mechanical rewrite or any repair involving Chinese text, run:
```bash
python scripts/phase9_encoding_guard.py --all
```
The guard checks UTF-8 readability, UTF-16/NUL-byte damage, common mojibake
markers, and Python compilation. Phase 9 release sanity runs the same guard
across the default source/docs roots before release.
## 10.5 Glossary
Bilingual anchors for fields and UI labels. Canonical keys live in
[`DATA_DICTIONARY.md`](ui_redesign/DATA_DICTIONARY.md).
| English key / term | Chinese UI (where shown) | Meaning |
| --- | --- | --- |
| `cost_owner` | 成本经办人 | Person responsible for project cost on the owner side |
| `project_type` | 项目类型 | Project category for filtering and reports |
| `scope_cost_code` | Cost Code (scope) | Canonical Explanation-of-Scope / category code |
| `flow_cost_code` | (source flow code) | Code traced from source flow or split row, not the scope canonical |
| `record_key` | — | Stable row identity for source versioning and split cache |
| `source_key` | — | Which source feed (Speed Lark, Payment Lark, Ramp) |
| `recognized_*` | — | PostgreSQL snapshot fields written by the 2.1.27 recognition jobs; same-named `flow_transactions` columns are migration/test-only |
| `cloud_*` | — | PostgreSQL business relations in shipping 2.2.2; same-named local SQLite mirrors are migration/test-only and never fallback authority |
| `leaf split amount` | — | `split_rows.split_amount` on rows with no child pointing to them as parent |
| `pending cost` | 待发生成本 | Override or formula-derived remaining expected cost |
| `unconfirmed row` | 未确认 | Cost-summary row for unmatched/ambiguous source project token |
| `scoped workbench` | 独立窗口 | Non-modal window filtered by cost owner, project type or project |
| `plan acceptance` | 计划验收 | Runtime checklist against redesign plan UI requirements |
Supplier scope recognition keeps its input hash and cached suggestions in
`business_supplier_scope_code_cache`, separate from the editable supplier master.

A cache-only stamp does not advance an editor's revision; changed visible defaults
advance the master and business revisions and produce a system audit entry.
Supplier rename and alias retention are one versioned write. History restoration
retains the production rule that every physical mirror update increments its
record version, while one user command advances its public business edit token
once. The focused supplier and shared-history PostgreSQL contracts enable the
same OCC trigger definition and table allowlist as production.

Project publication verifies organization-wide source coverage once after its
financial rollup, then reuses that small result across the same transaction's
projects and desktop views. This result is available only to transaction-owned
readers and is discarded when the publication ends. Independent publications
verify coverage again; the existing input-generation and per-project revision
checks still reject concurrent changes and roll back incomplete publications.
The server image installs its unchanged requirements before applying source
identity labels, so a new source commit does not invalidate dependency caching.

## 11. Maintenance contract (read this first)
This project is maintained by changing code through AI assistants. To keep the
codebase and this document from drifting, every change — by any AI or human —
MUST follow [`AGENTS.md`](../AGENTS.md). Start with [§0.5 AI onboarding](#05-ai-and-contributor-onboarding)
for navigation. In short:
1. Put new code in the right place (see the decision tree in `AGENTS.md`); never
   add feature logic to the `CostFlow.py` launcher.
2. Add/update tests for the change (see [§9 coverage matrix](#9-testing-logic)).
3. Run `python scripts/gen_docs.py` (updates §8 and [`SYMBOLS.md`](SYMBOLS.md))
   after the final `costflow/` shape is stable, and update narrative sections
   when [`AGENTS.md` §4](../AGENTS.md#4-documentation-and-quality-gate) applies.
4. During development, repair failures with focused checks. After freezing an
   exact-H candidate, run `powershell -File scripts/check.ps1` once; a RED Gate
   blocks that candidate, and a repaired commit is qualified as a new identity
   rather than re-running the failed candidate in place.
5. Report what changed, tests, documentation impact, exact Git identity, and
   remaining debt as required by [`AGENTS.md` §7](../AGENTS.md#7-completion-report).
For cleanup, backup authority, server storage, or machine replacement, also
follow [`STORAGE_LIFECYCLE_RUNBOOK.md`](STORAGE_LIFECYCLE_RUNBOOK.md).


### V2 complete FLOW reader (incremental implementation)

Complete runtime snapshots prefer `read_complete_flow_projection_at_event`, which
reads all authorized detail rows in one repeatable-read transaction without a page
loop. The same ordered rows feed the canonical inventory and footer; no second
complex detail scan is needed. Bounded readers remain for legacy protocol callers.
The builder still verifies count/content identity and size before normalization.
This implementation retains JSON materialization; gzip NDJSON, streaming cursor
encoding, single-store desktop integration and full-size qualification remain pending.

FLOW contract attribution uses the existing `(org_id, row_id)` primary key join;
readers no longer aggregate the entire organization's attribution rows into JSON.
Manual assignment precedence and absent-assignment revision zero are preserved.

Complete FLOW history logs use materialized history keys and authorized leaf keys
before joining and aggregating. Match deduplication uses the history primary key
per leaf, so multiple matching identities do not duplicate an entry and equal-text
independent history records remain visible. Bounded/exact compatibility reads retain
their existing history lookup. PostgreSQL execution-plan tests guard against repeated
scans of the expanded history set.

Complete FLOW also shares source-code dictionary displays by distinct organization
and source text within the read transaction. Compatibility reads use the same parser
SQL directly. This preserves source-field precedence and unknown-code display while
avoiding per-leaf token expansion for repeated source text.

Complete FLOW aggregates sibling identities once per organization/source/record and
joins the shared result to leaves. Visible scope filtering and each leaf's recognized
project stay independent from its same-record sibling identity arrays; foreign-org
rows cannot enter those arrays. This removes repeated SQL aggregation; shared wire
representation is a separate pending transport change.


### Staged complete FLOW bundle negotiation

A client can explicitly request `X-CostFlow-Flow-Bundle: flow_bundle.v1` on the
complete FLOW snapshot endpoint with gzip accepted and no cursor. The server caches
one gzip NDJSON body for this protocol and streams it directly. Header field arrays
bind lossless row/value arrays; absent-index lists preserve missing versus null.
The end frame binds row count, the existing FLOW content hash and SHA-256 over exact
preceding frame bytes. The legacy content hash remains distinct from bucket roots.

User preferences are deliberately independent: the header declares authenticated
`/runtime/flow/preferences`, which returns normalized preferences for the calling
user and validated requested scope without constructing FLOW rows. Legacy JSON
requests retain their previous contract. Desktop clients do not negotiate the new
protocol until streaming validation and local application are implemented. Shared
edit templates, wire sibling deduplication and direct cursor encoding remain pending.


The HTTPX adapter exposes staged `flow_bundle_enabled=True` construction for the
new protocol. It streams raw gzip bytes through `costflow.services.flow_bundle`,
which verifies compression EOF, frame order, counts, body digest and existing FLOW
and runtime content hashes before returning a candidate. Preferences are then fetched
separately for the expected account/scope. Integrity failures do not re-download the
bundle; existing session registration retry preserves negotiation and identity.
The default remains legacy pending single-store integration and real qualification.


The staged bundle's `normalized-row-arrays.v2` encoding adds shared identity vectors.
Only repeated string lists under `record_row_ids`, `record_project_ids` and
`project_ids` are referenced; other business/permission values remain unchanged.
The client validates reference types/ranges/targets and restores JSON-compatible
read-only shared lists before content-hash verification. Copy/deepcopy retain those
lists; callers replace row data rather than mutating a shared identity list. The
reader keeps row-array v1 compatibility. This does not yet provide the P5 row store
or shared edit templates.


V2 runtime authority no longer publishes `flow_amount` mutation descriptors for
FLOW or cost-code detail rows. Original amount is read-only in the current table
and parent full-row dialog, including for administrators. Recognized `split_amount`
continues to use the current leaf's split-row OCC authority. Persisted legacy amount
overrides and their compatibility APIs require separate historical-semantics audit;
removing the UI descriptor does not migrate those records.


The staged `normalized-row-arrays.v3` bundle adds edit templates. Fixed descriptor
and payload field names are shared once; each leaf binds its exact entity ID,
expected revision and remaining payload fields. Templates contain data only and
have a strict key allowlist. Decoding rejects invalid references, duplicate routes,
fixed-field overrides and changed authoritative hashes. Unrecognized legacy
shapes stay inline, and row-array v1/v2 readers remain compatible. The encoder
rejects original flow-amount edit routes. Descriptor dictionaries are currently
restored for existing consumers; lazy client edit profiles remain pending.


Cloud Grid candidate payloads build a shared label/value lookup index once per
catalog during preparation. Semantic edit lookup retains the earliest matching
candidate across display-label and raw label/value matches, including empty values.
Rows reference the same payload; no per-cell full option scan is required. These
catalogs are treated as immutable for their preparation lifetime and rebuilt when
new source catalogs are parsed.

The staged bundle also advertises `flow_bucket_root.v1` and supplies its manifest
in the end frame. Each row's complete normalized value (including permissions and
revision) is hashed in the bucket selected by the first SHA-256 byte of its UTF-8
identity. Sorted identity/hash pairs define each bucket; shared metadata, scope,
revision, count and all 256 bucket hashes define the root. Preferences and legacy
whole-table hash fields do not define this new root. Readers validate the advertised
manifest before returning a candidate; older unadvertised bundles remain readable.
`FlowBucketIndex.changed` creates a separate candidate and copies/recomputes only
touched buckets, preserving the old index on failure.

The streaming reader retains a `FlowRowStore` in the returned payload. Rows and
shared metadata are frozen as they are decoded; identity positions and the bucket
index stay with the base collection. Normal mutation APIs reject edits, and
copy/deepcopy retain immutable business values. UI validators keep those values
after performing the same identity, editing and presentation checks; legacy mutable
inputs retain their defensive-copy behavior. A draft copies the fields it changes.
`prepare_delta` checks base/target roots, scope/schema and changed buckets before
returning a separate candidate with unchanged row objects shared. Runtime event
ordering, authorization and atomic cache/UI activation still need to be connected;
this helper alone grants no authority. The current legacy in-memory content-blob
path and remaining display copies are not yet replaced.

Verified-cache persistence recognizes `FlowRowStore` and stores 256 independently
compressed DPAPI-protected buckets plus a separate protected row-order block and
head in the existing SQLite database. Every block binds its account/organization/
view/scope cache key. Reopening verifies coverage, order, bucket roots and the
existing manifest/content contract. Reads use one SQLite transaction for the head
and blocks. Candidate commits may require an expected base root; inside the existing
write transaction only changed buckets and changed order are protected/written,
then the head switches atomically. A failed write rolls back all blocks. Clearing
the scope also removes these derived blocks. Complete loads and verified
changed-bucket candidates share this persistence boundary.

Cache reads restore shared immutable edit templates as each bucket is decoded,
before freezing rows and building the index. The server and desktop use the same
lossless descriptor conversion in `flow_edit_routes.py`; unknown or noncanonical
descriptors remain inline. Sharing is bounded to one construction, and the existing
JSON, DPAPI, bucket and content-root formats are unchanged.

A snapshot worker can retain one read-only FLOW preview within its load cycle.
The runtime reuses it only after checking the online complete manifest, session,
permissions and invalidation epoch, followed by the ordinary content and authority
validation. Preview bytes never grant freshness or enter the writable authority
cache early. The cycle releases its candidate on completion, failure or cancellation.

Online confirmation can retain an identical FLOW display installation, including
its filtered working set. Reuse checks generation, complete presentation identity,
local filters/sorts/grouping, pending edit state, and grid/model/row identities.
Changed conditions rebuild the display; confirmation still updates authoritative
state, editability, banners, footer bindings and the event cursor. These guarantees
do not establish the full-load latency or sustained-memory performance targets.

After complete FLOW validation, column candidates, cascading header filters,
text/number conditions, sorting and displayed-cell search consume the local Grid
rows. Candidate enumeration accepts the Mapping interface, including lazy
`FlowDisplayCells`; requiring a concrete `dict` incorrectly turns every shared
display value into a blank. It does not materialize a second full-table dictionary
or request a server query. Search follows the current filtered display scope.
Incomplete or invalidated authority still follows the existing validation/loading
boundary. A 40,003-row UI regression checks last-row candidates, search navigation,
filter confirmation, text/negative-number conditions and sorting with cloud query,
snapshot reload and prefetch forbidden during those local actions.

### Canonical financial baseline for scalar edits

Staged atomic scalar-edit publications use `project_facts.v3`. It stores complete
project financial values, including `financial_by_cost_code`, and omits the
derived `scope.facts` copy. Both server and client call the same retained financial
display projection to construct that display map, preserving scope/revision/schema
checks and existing amounts. The canonical value body can therefore be checked
against the `project_values.v1` hashes carried by scalar ACK/SSE patches.

The API accepts v3 negotiation and adapts v3 packets for v2/v1 readers. Legacy
manual-leaf edit restrictions still apply to v1 conversion. Old stored packets
remain readable and unchanged. `HttpxCloudRuntimeAdapter` opts in with
`project_facts_schema="project_facts.v3"`; its default remains v2 during staged
integration. A v2 packet lacks the full baseline and must not be relabeled or
treated as proof for a v3 delta. Client whole-scope delta application and final
protocol cutover remain separate required work.

The runtime scalar submit path validates the committed body hash and its binding
to the submitted mutation, leaf and field. A unique cached v3 financial baseline
can produce an immutable `MutationResult.financial_candidates` entry by applying
the server's exact value/fact replacements and positions, then verifying the
target revision and value hash. No financial formula runs in this step. A stale
baseline produces no candidate; invalid target bindings raise verification errors.
These candidates are separate from the signed/hashed response payload and do not
activate partial project facts or bypass existing dependency invalidation. Full
leaf/template/root and ACK/SSE activation remains required before default cutover.

Pending desktop Cost Code edits use the verified shared candidate label index
for code-plus-description display, while the mutation retains the semantic code.
The same index is used when an ACK or failed draft is overlaid after a refresh.
Only changed overlay cells emit display/edit/semantic notifications; unchanged
overlays do not repaint the whole Grid. These private display values do not
change the verified snapshot, cached financial body or server revision binding.

Scalar publications also carry `project_flow_input.v1` for the destination leaf.
The project display query is shared with ordinary reads and narrows scalar reads
by project plus stable source/record/row identity before scanning canonical facts.
It retains non-dynamic rows for committed edit receipts. The old side of a move
contains no destination display input. Client verification binds this input's
identity, amount, output revision and manual edit revision to the committed leaf.
This input still requires the shared display normalization and permission/root
binding before a complete project view can be activated.

`project_leaf_authority.v1` in scalar receipts reuses the complete publisher's
detail-row and mutation-descriptor builders. Presentation remains a grouped
`projection_row`; each write route targets the stable `split_row`, with its
committed manual revision and project. Contract allocation choices are referenced
by the existing shared source key. Clients verify both identities, the supported
field set and row OCC before accepting the descriptor. Old-project deletions
carry no destination descriptor, and original source amount remains read-only.
Descriptors alone do not activate a new complete project generation.

Complete project reads and incremental display consumers share
`normalize_project_flow_input`. It receives explicit dictionary, contract and
comparison context and preserves the original project-reader transformations.
It never computes costs or fetches data. A scalar consumer must independently
bind those context versions and the complete target root before activating the
normalized row; successful normalization alone is not a freshness proof.

New v3 project facts and scalar receipts bind the Cost Code dictionary with a
shared `cost_code_dictionary.v1` content reference, covering the selected display
columns in stable code order. Fact reads validate that reference against their
dictionary. Scalar candidate preparation requires it to match the cached
generation, otherwise retaining revalidation. Old packets remain readable and
v2 conversion omits the reference, but a packet lacking it cannot satisfy a new
receipt's dictionary binding. Other context and complete-root checks remain
required before delta activation.

The same rule applies to `project_contract_context.v1`: complete project facts
and scalar receipts reference the exact project contract display scope read by
one shared query/reconciliation entry. Effective allocations, contract metadata
and project labels participate. Foreign-project allocations do not. Runtime
candidates require a matching context reference; a newer contract context keeps
the existing revalidation path. This check does not redistribute amounts or
replace comparison, event-order and complete-root verification.

Notification delivery assigns scoped predecessors in its existing post-commit
transaction. Migration 071 retains per-scope heads independently of notification
retention; each new notification and retained mutation receipt records the prior
same-scope or organization delivery position. Source event IDs remain allocation
identities, not commit order. A conservative migration floor covers expired
history and advances when an older server has delivered without updating these
heads. Old receipts remain unbound. Mutation ACKs expose retained per-scope
receipts outside the immutable authoritative body/hash; SSE carries each event's
predecessor. The desktop validates these sequence values and requires a matching
project receipt before preparing a scalar financial candidate. Its complete
cached snapshot cursor must cover the predecessor and precede the event itself.
Unbound receipts or missing earlier events retain revalidation. Complete project
delta activation still requires target-root and GUI/cache integration.

Staged v3 project payment facts mark `financial_context_schema=project_values.v1`
and omit duplicate amount, code-key, budget-total and incurred-total maps. Both
the server's legacy payment reader and the desktop use the shared pure
`payment_financial_values` conversion over canonical financial rows. The desktop
expands these maps only after complete project-fact verification; v2 conversion
restores the released payment shape. Unmarked older payment facts stay readable.
Canonical payment contexts reject duplicate amount maps. New staged publishers
also mark `flow_events_schema=project_leaf_payment.v1`: flow payment events are
derived from the existing project leaves; only off-process payment events remain
stored separately. Project leaves carry the canonical payment code and dynamic
override grouping fields. Shared date parsing and exact Decimal grouping precede
the original display rounding, preserving SQL semantics. Payment display and v2
conversion expand the compact events. Whole-project delta activation still needs
the remaining root and GUI/cache integration.

Staged v3 project publication retains inactive flow leaves with their stable
identity and output revision under `leaf_scope=all_project_flows.v1`. The same
scoped query supplies active and inactive baselines; financial/display assembly
uses only active flows. Verified unpacking filters inactive leaves from views,
and v2 conversion omits them. Their retained revisions let a later re-enable
receipt validate its actual old leaf instead of treating it as a new insertion.
Unmarked older packets preserve the previous interpretation.

Scalar project candidates use the same source/leaf field boundary as complete
packing. A committed source record plus normalized leaf updates the immutable
candidate arrays, preserving shared references and retiring orphaned records.
Raw source differences and ambiguous references prevent candidate admission.
The initiating ACK may include both authorized project scopes; former-project
SSE omits the source record to avoid revealing destination membership. Such an
event does not yet prepare a complete source-indexed candidate. Remaining
component/root and GUI/cache checks are required before complete activation.

Financial contracts and scope-status metadata are built by shared database-free
services, with compatible Business API exports. Staged v3 native metadata uses
`financial_metadata_schema=project_values.v1` and retains only the small FLOW
identity needed by the footer. Financial contracts and the status-summary hash
are expanded from canonical project values after verification, using the same
server builders. The final publisher compacts only after binding authoritative
revisions. v2 readers receive restored metadata; unmarked older packets retain
their existing representation. Updating FLOW identity and activating complete
project candidates remain separate required steps.

Scalar FLOW identity patches carry the committed FLOW revision and distinct
source-record count change. Normal edits do not query a project-wide count;
cross-project moves check only that record's sibling membership. Candidate
verification compares the complete retained source identities before and after
the edit with the server count delta. Inactive flows count; off-process costs
do not. Footer publication retains the actual captured FLOW revision rather
than substituting the financial publication counter.

Scalar supplier changes, project moves and dynamic membership changes carry
`project_supplier_delta.v1`: the current active leaf's checked vendor identity
and master (or explicit absence). Full and incremental publication use the same
bounded SQL reader. Other scalar fields retain their predecessor-bound masters
without another master query. Candidate preparation prunes unreferenced masters
and rejects unrelated or duplicate identities; former-project receipts contain
no destination supplier data. Complete project activation still requires all
component and root checks, including the remaining authority/contract binding.

Staged v3 scopes use `project_contract_allocations.v1` for contract display
inputs. Contract recognition and allocation remain server-only. Shared display
code formats those authoritative allocations and sums their current canonical
leaf amounts for the paid column; it does not calculate final financial facts.
This removes the duplicate `contract_displays` map whose paid values could go
stale after a leaf delta. Verified unpack rebuilds the map, and v2 conversion
restores its old shape. Existing unmarked packets keep their stored displays.

Scalar candidate edit authority replaces the old cost-code detail key with the
server-issued key for the current code and row revision. Excluded or moved-out
leaves lose that visible route. Checked supplier masters carry the same server
descriptors as full publication, including row-scoped `upsert` and both supplier
lookup aliases; unused aliases are pruned. The client verifies route identities,
field bindings and revisions before retention. This still does not activate a
complete project generation without its remaining component/root admission.

Directory-only project publication reads compact metadata through the shared
verified metadata expander. It preserves the actual FLOW count/revision when
refreshing candidate directories, without reading the removed legacy status
member or rebuilding unchanged costs and edit routes. v3 clients negotiate v3
to retain the small-head manifest path; legacy v2 conversion remains available.

Complete authority contains a stable read-only unrecognized cost-code header.
Scalar receipts reuse the same server descriptor so an older cache can gain
that group when an unmatched leaf arrives. Admission checks the exact read-only
shape; standard dictionary headers and their manual-override OCC are unchanged.
This requires neither a database lookup nor a new client-generated edit route.

Staged complete v3 project publications now include `project_bucket_root.v2`,
distinct from `flow_bucket_root.v1` and the canonical transfer digest. Stable
content nodes bind sources, leaves, financial facts/summary, supplier masters,
comparisons, edit authority and scope/metadata. Source positions are replaced
by stable source identities for hashing; account preferences remain separate.
The v1 root reader remains supported without changing its original node layout.
The root is bound after final publication versions. v2 conversion removes it.
The shared bucket engine retains the FLOW schema by default and updates only
touched buckets. Project node-hash persistence and committed target-root
advancement must still precede client activation of complete scalar candidates.

Migration 072 stores the current project's root manifest and content-node
digests, indexed by project and bucket. Full publication verifies and writes
these alongside its canonical snapshot in the same transaction. Equal digests
and equal head bindings avoid physical UPDATEs; obsolete nodes are removed only
within the published project. An old-format publication removes its unsupported
hash index rather than leaving a stale baseline. Business values remain in
their existing canonical stores. Eligible same-project amount, recognized-code,
remark and contract edits advance these roots in their scalar transaction.
Other fields still need complete node coverage. Remark writes also advance a
project-specific `project-display:` dependency revision in their transaction.
Demand targets include this revision without rewriting financial seals or
financial versions. Migration 076 adds the content hash to the immutable runtime
packet key; head reads bind both revision and hash. Current and previous packet
identities are retained even when they share one financial revision. Preparation
refreshes stale FLOW presentation metadata and rechecks the display target
under the existing input fences before publishing. Desktop atomic candidate
activation is still pending; this fallback refresh is not the final edit path.

Target-root preparation locks a scoped content head and loads only touched
buckets using the project/bucket index. It verifies their hashes against the
expected root, then computes changed hashes and a target manifest without
reading canonical business bodies. Equal updates emit no hash writes. Returned
SQL/row counters describe this bounded read. Preparation alone does not publish
the target: the scalar transaction must still bind complete node changes,
versions and outbox before atomically advancing the stored root.

Scalar receipt parsing checks operation binding, root schema, revision/sequence
continuity and canonical bucket hashes. `project_manifest_from_receipt` verifies
the announced root transition against an account-scoped caller's base manifest
using only 256 hashes. It does not validate candidate row bytes or activate a
snapshot: that additionally requires matching the candidate's touched buckets
and an explicit bucket-root authority contract, distinct from the existing
canonical full-packet content hash.

Verified v3 project cache activation retains a `ProjectFactStore`: immutable
JSON-compatible values, sealed content index and leaf/source identity maps.
Ordinary scalar baseline checks use these maps; unchanged immutable subtrees
can be shared by candidates. Complete-transfer authority is still verified by
the surrounding envelope before store activation. Legacy project adapters use
an explicit mutable copy rather than mutating a shared frozen deepcopy.

For supported same-project scalar edits, the client derives changed canonical
nodes from its assembled candidate and verifies them against the committed
receipt using that retained index. Code reassignment removes the old scoped
authority key and inserts the new one. The resulting sealed index is retained
on the candidate, without activating its values or relabeling a bucket root as
a legacy transfer digest. Missing event/base bindings require recovery.

SnapshotManifest explicitly distinguishes `snapshot_canonical.v1` from
`project_bucket_root.v2`. The latter verifies a sealed project's indexed root
and scope/revision binding without hashing full JSON. It is not accepted for
ordinary view payloads or mutable JSON dictionaries. Until the encrypted cache
persists root identity and delta sequence, its disk activation rejects this
new envelope type before any write; existing canonical snapshots are unchanged.

Successive verified scalar candidates retain their full-transfer publication
anchor separately from the current financial revision and content delta
sequence. A successor store reuses identity maps after checking that only the
named leaf/source changed, retains the verified bucket index, and leaves its
baseline immutable. This in-memory candidate path does not yet activate the
root envelope in the cache or UI.

Grid's explicit authoritative reconciliation entry retains the existing column
schema and reconciles stable row identities with Qt insert/remove/move signals.
A single leaf moving down through unchanged rows moves once. Value changes emit
all affected roles, including colors and edit permissions; no main-model reset
is used. Selection follows Qt persistent identity, collapsed group identities
are retained, and spans/visibility/footer are refreshed. Scalar completion and
applied SSE callbacks now request a worker build bound to the committed project
root. That worker skips last-known publication, forced manifest revalidation
and sibling-view preloading. CloudAuthorityState rejects a different root before
publishing. An unchanged scope/grid/column context installs the result through
reconciliation; ordinary loads retain their existing installation path.
It currently receives complete display
ordering and still scans/rebuilds outline metadata on structural changes.

ProjectFactStore's indexed node reader reconstructs only the requested canonical
node and checks its retained hash. Source/leaf and auxiliary position maps avoid
enumerating all facts to gather a changed bucket. Metadata container splitting
shares the full encoder's path declaration. This reader prepares the persistence
path. The project-block helper writes only changed buckets through the cache's
compression/protection callback inside a caller-owned SQLite transaction. Its
previous head must be authenticated and read in that transaction; account scope,
project, publication anchor and consecutive delta sequence are checked. Initial
writes cover all 256 buckets. Reads require complete bucket coverage, scope and
node identity binding, and recompute the complete root against the authenticated
head. They return immutable canonical nodes, not an activated project view.
An independently protected layout stores node identities and container shape,
preserving collection order, empty containers and source-to-leaf references.
Its digest is bound into the returned cache head. Unchanged layouts are not
rewritten. Recovery verifies layout scope/digest, reconstructs canonical facts,
then verifies their root again; it does not trust source positions from disk.
Canonical complete v3 snapshots with v2 content roots now use these blocks in
VerifiedSnapshotStore. The protected head and optional preferences commit with
the blocks and layout in one transaction. Load reconstructs the store before
the existing canonical envelope verification. Scope clearing removes both
project tables; legacy root formats retain their prior whole-payload path.
Incremental root envelopes use `commit_project_candidate` with an explicit
verified base. The cache checks scope, publication anchor, consecutive delta
sequence and increasing event sequence, then compares the active disk key,
event sequence and protected head/root inside the write transaction. Changed
buckets and the new head commit together. Snapshot rows preserve the explicit
hash schema; restart restores the protected publication anchor/delta sequence.
Unqualified root activation remains rejected. The single-edit runtime ACK path
now commits a root-verified candidate when its cached object and invalidation
epoch still match, then retains it as validated memory authority. Missing scope
events still defer activation. Consuming a contiguous metadata-only notification
now advances a verified project cache's event cursor with a compare-and-swap
UPDATE, without rewriting protected content. The project must already cover
the observed stream position and remain validated; pending business publication
cannot gain authority from a metadata notification. An ACK arriving before a
metadata notification may advance only when its complete content receipt proves
the exact cached root, publication anchor and delta sequence, and the assembled
target verifies against the committed root. A mismatched business baseline or
legacy partial receipt still defers; event ordering alone never grants authority. Scoped
split-row SSE deltas now use the same scalar verifier/cache commit and emit local
candidate/applied markers. Events already covered by a validated project cursor
do not invalidate it again. These markers are local only; GUI installation uses
the expected-root worker and identity-preserving reconciliation. Project unpacking and view
assembly explicitly accept the root hash schema only with an immutable verified
ProjectFactStore. Derived views bind that schema in their source authority;
canonical legacy views keep their existing authority shape. Complete project
digest recomputation is not used to validate a root-backed view. Layout construction currently scans
identity lists and needs retained-layout optimization before performance claims.

Migration 073 separates a content head's incremental sequence/operation from
its full snapshot revision and transfer-hash anchor. Prepared patches are
immutable. Persistence uses all three baseline identities (publication,
sequence, root) for compare-and-swap, updating only named nodes in the caller's
transaction. Empty patches write nothing; full publication resets the sequence.
This storage primitive does not itself validate a business edit or publish its
outbox. The scalar path must assemble and validate every canonical node change
before using it with financial writes and delivery. Preparation requires the
server's canonical before-images for every existing affected node; omission
asserts a new identity. Each image must match its persisted node hash even when
the overall root is valid. Stale inputs, accidental insertion over an existing
node, duplicate or unrelated before-images fail without writes. This check
uses the already-read touched buckets and adds no SQL or whole-packet decode.

Scalar receipts also bind the actual project financial publication revision,
FLOW revision and server generation time as `project_scalar_binding.v1`.
These use existing financial reads; financial content versions remain distinct
from publication revisions. The desktop candidate assembler combines verified
leaf/source, supplier, edit-authority, financial and comparison changes with
those versions, updating native metadata and the shared financial row together.
It rejects incomplete or older bindings and strips the old bucket manifest.
This candidate is not an activated snapshot: the committed target-root and
event/cache activation checks are still required. Already immutable unchanged
subtrees are reused; complete baseline freezing/cache lifecycle qualification
remains part of P5.

Migration 074 permits both project root schemas without rewriting existing
heads. New full publications explicitly choose v2. Its declared metadata maps
split component revisions, native presentation fields, each dropdown source
and per-view context into independent nodes. Explicit empty-container nodes
preserve missing-versus-empty identity. Updating a revision or timestamp no
longer hashes the entire candidate directory; unchanged directories keep their
node hashes. The v1 verifier and incremental preparation retain their original
schema. This compatibility is a local test result, not a completed deployed
old-server rollback rehearsal.

Migration 075 adds a nullable `edit_metadata` map to project content heads.
Verified v2 full publication extracts at most eight mutable version/time/FLOW
identity nodes directly from the packet; it does not copy candidate directories,
source records or financial bodies. Existing heads are not eagerly expanded.
v1 publication clears this unsupported metadata. Incremental preparation checks
changed metadata against verified before-images, and CAS persistence advances
its target map in the same head write as the root/sequence. Financial/outbox
callers still need to supply the complete actual edit node set before this
storage path can drive desktop activation.

The staged scalar preparation locks at most the former/target project's
eligible v2 metadata heads in project order. Its internal publication derives
metadata before-images/upserts from those heads through the same bounded
function used by the desktop candidate assembler. The function checks matching
scope and native/component versions, nonnegative distinct-record counts,
monotonic target versions and a timezone-bound generation time. The desktop
also compares its leaf-derived count with this result. These metadata changes
remain internal preparation until all business nodes participate in root CAS;
they are not an independent success receipt or client activation authority.

Scalar publication now also prepares per-project financial node changes from
its existing before/after authority values. The full and incremental paths
share the same financial summary/cost-code node encoding. Display-only edits
retain exact financial values while binding the appropriate publication row.
Saved-ledger refresh retains only changed comparison before-images from its
existing read, with exact decimal strings and the comparison-summary hash node.
These internal changes add no database read and are not copied into the ACK;
complete leaf/source/authority coverage must join them before root activation.

For eligible v2 content baselines, scalar preparation point-reads the original
display leaf before typed writes. Contract display inputs are captured once
and reused after the leaf edit under the same dependency guard. The shared
leaf encoder matches complete JSON normalization and binds source identity,
leaf values and active cost-code authority; inactive leaves remain facts but
have no active cost-code route. Cross-project movement is not interpreted as
a same-project source deletion.

The staged `split_amount` path now combines complete metadata, financial,
comparison and same-project leaf/authority changes, verifies their before-images
and persists root CAS before the repository's audit/outbox transaction commits.
It returns `project_content_delta.v1` in the existing scoped ACK/SSE body, keeping
the full snapshot anchor separate. Same-key retries reuse that receipt without
advancing the sequence. Root publication for other fields and desktop root
verification/activation still require implementation and qualification.

Same-project supplier recognition and dynamic-cost membership edits now include
supplier-master and supplier-route nodes in the scalar content transaction.
The shared canonical node differ covers these bodies on server and client.
Server membership lookup is scoped to the current project, old/new supplier IDs,
and unchanged active peer leaves; it does not remove a master still used by a
sibling. Client activation continues to require exact base and target roots.
Cross-project movement still requires separate membership/identity coverage;
this extension is not a default-cutover or performance qualification.

A mutation scope acquired under an already-held covering dependency fence may
reuse its first scope derivation: those reads occurred while the transaction's
locks were held. ScopeGuard carries an internal locks_preheld observation from
acquire_scope only after transaction/connection, coverage and version checks.
New acquisition retains the post-wait ownership reread. Expansion and stale
transaction guards remain rejected; project authorization and typed-row locks
are unchanged. This removes duplicate reads, not concurrency protection.

Mutation batches consisting only of recognized-code classification and/or notes
now derive source/project ownership without separately expanding flow-number,
Ramp or ledger candidate dependencies. Mixed batches and candidate-changing
fields retain the normal candidate reads. Old/manual source ownership fences
are unchanged; financial write scope is still derived separately from reads.

The canonical financial CTE also supports exact row-ID scope, mutually exclusive
with project/record scope. Scalar financial leaf reads use this materialized
row input in a single statement, retaining identity-count and output uniqueness
checks in that statement. They do not first resolve source identity or collect
unmodified sibling rows. Canonical source/override/contract semantics are shared.

Financial baseline capture reads the publication header and requested immutable
project bodies in one statement. A parameterized lateral body read is gated by
whether the observed revision differs from the retained baseline; unchanged
revisions return only the header and reuse the prior immutable object. Empty
project requests still observe the publication revision without loading bodies.

Exact scalar display reads use the same canonical row-ID input and enforce the
requested source/record/project identity separately. They do not compute sibling
display facts or traverse ancestors; sibling project membership remains available
through its narrow identity query. Complete project display reads retain their
existing hierarchy behavior. Statement-level timings in the existing real Grid
integration test record hashes and relation names, never business parameters.

The singleton financial reader materializes its canonical one-row result before
joining dictionary, supplier and contract inputs to keep the planner's join
search bounded. The existing performance collector also reports a separate
serial SELECT/fetch connection probe outside operation timing. This contextual
measurement includes scheduling and driver overhead; never subtract it from
business latency or relabel cursor wall time as PostgreSQL execution time.
Read-only EXPLAIN measurements in the scalar contract tests distinguish server
planning from execution without persisting plans or bound business values.

The shared dialog-suppression test fixture does not require Qt in a server-only
environment. This only removes irrelevant dialog monkeypatching when PyQt6 is
absent; it does not skip GUI tests, provide a substitute runtime, or suppress
errors from an installed but broken Qt library.

Display reads use canonical facts directly after scope selection; they do not
rejoin the persisted leaf merely to retrieve identical identity/revision fields.
Exact edit reads filter the canonical singleton by its full organization,
project, source, record and row identity before display enrichment. Complete
project reads still retain recursive hierarchy selection and all reads retain
the separate sibling-project identity list. This keeps the same business
derivation while reducing the outer query's join-planning work.

Project source coverage uses migration 077's GIN expression index to select
relevant source-job evidence by exact JSON-encoded source/record pairs. The
function accepts only string identities, returns sorted unique tokens, has a
fixed pg_catalog search path and performs no table access. The index stores an
access representation only; historical job bodies remain authoritative.
Explicit empty scopes remain empty, and legacy project-scoped jobs retain their
own matching branch. A separate partial B-tree index makes legacy job lookup
available without evaluating large explicit scopes merely to exclude them;
actual index selection remains subject to database statistics and costing.
Large record arrays are expanded only after selection;
the materialized status relation omits arrays so nested-loop plans cannot copy
them once per matched record. Failed and coalesced-task checks are unchanged.

This index uses direct updates (`fastupdate=off`) to avoid a lookup backlog
immediately after imports. Its token derivation has an explicit planner cost
because sorting a bulk record array is not a trivial scalar operation. Measure
both import write cost and coverage lookup cost in staging. Apply 077 before
deploying the new reader; a prior application can leave these additive objects
in place during rollback. Index storage and disk recovery are separate metrics.

Dependency ownership reads include explicitly selected source identities even
when those sources have no projected or manual leaf. Flow-number and Ramp
absence protection is derived from this same result, without a second source
lookup. Candidate ledger closure and ownership validation after acquiring new
locks remain mandatory.

Ordinary financial leaf edits evaluate the before/after contributions through
`compute_project_financial_pair`. It prepares the captured budget, dictionary,
contract and manual-override rules once and uses the same calculation as full
project recomputation for both variants. Prepared inputs are local to the call;
they are never reused across transactions or dependency revisions. Each result
owns its allocation mapping, and the captured input records remain unchanged.

FLOW bucket-store replacement candidates retain the immutable row-position and
identity-order indexes when no identities are inserted or deleted. They copy
only the reference vector and replace known positions, without inspecting the
unchanged rows. Insert/delete candidates rebuild order as required. Activation
still requires validated scope, base/target roots, buckets and event authority;
the legacy runtime delta path is a separate compatibility implementation.

The dedicated complete FLOW reader does not serialize its intermediate result
for byte estimation. Final publication encoders enforce decoded and compressed
limits on the actual outgoing representation before returning a cacheable body.
Count/content verification still precedes publication; a capacity failure must
not leave a partial successful cache entry.

Explicit project financial-summary scopes read selected independent heads and
their matching publication/display bindings in the consistent read transaction.
They do not deserialize the organization catalog and filter it in Python.
Per-code detail bodies are excluded before summary display expansion. Legacy
storage keeps its scoped snapshot branch; organization-wide reads still validate
the complete publication count. Missing selected projects remain unavailable.

Organization financial summaries use that same head/publication reader without
a project predicate. They also remove per-code bodies before display expansion,
while retaining the full publication's row-count validation. Current display
overlays remain bound to their publication even when the financial head itself
does not advance after a note edit.


Explicit project selections in organization FLOW can retain scalar-edit bucket
baselines. Capture matches the organization, role, authorization identity,
selected projects and protocol, excluding source-filter variants. Publication
uses selection-bound before/after row images, financial summaries and generation
fences; it must not borrow the unfiltered organization cursor image. SSE retains
an organization receipt only when its entire summary project set is authorized
for that organization subscriber. Cache application still matches the exact
project selection, base root, target root and operation. Multiple selected heads
require separate receipts; their fan-out/ACK-byte budget needs qualification
before default activation. Source-filter deltas and cross-project moves remain
separate unfinished rollout work.

Equivalent scalar FLOW heads share project-generation reads within the capture
transaction. Project implicit/explicit selections also share financial-summary
reads, but the summary scope key remains part of that cache identity so project
and organization contexts cannot be interchanged. Separate heads, roots and
receipts retain their own scope bindings.

Scalar FLOW publication captures existing current-protocol heads for every stored
permission profile in the affected organization/read selection, not just the
mutating user's profile. Each head retains its own data fence, identity hash and
transactional publication. Wire receipts coalesce only identical content
transitions; profile-specific storage counters do not duplicate an otherwise
identical transition. Notification-only differences use the oldest admitted event
floor, with exact base root/revision and target root validation retained. This
read publication does not confer mutation permission.

New resolved source task scopes mark `work_counts_version=1`. Their durable
projection completion events expose separate `work_counts` for changed financial
leaf rows, financial write projects and comparison projects. Unknown counts are
omitted; they are not table cardinalities. Legacy tasks emit unchanged payloads
so historical event hashes and strict replay checks remain valid. The marker is
server-owned and cannot be supplied through public job enqueue.

`PostgresReadModelProvider.flow_source_patch_rows` reads current FLOW leaf images
for exact source/record pairs in one transaction-owned query. It shares scalar
FLOW detail semantics and preserves project/organization restrictions. Empty
pairs produce no query; absent/deleted sources produce no current row. This is an
internal image reader, not a completeness certificate or a committed delta; the
caller must own authorization, baseline fences and atomic publication.

FLOW baseline capture accepts an explicit changed-project set and returns current
intersecting read heads once each. Empty means no capture. This set is not a
financial write set or shared-flow closure. Call before input changes under the
owning protection; later publication must still lock and validate the captured
roots. Scalar editing delegates with a singleton project.

Migration 084 adds a staged source-operation before-image store. The internal
`prepare_source_flow_images` helper requires the caller's source import gate and
an existing matching import audit. It saves one checksummed gzip body containing
valid root/input bindings and content-deduplicated changed-row images; differing
project/organization cursor bindings remain distinct. Duplicate operation keys
cannot overwrite old state. It neither commits nor publishes. Ordinary and Ramp
v2 source imports call it after audit insertion and before any source overwrite,
under the existing import gate. Migration 083 and earlier skip preparation;
unchanged imports and imports without a valid complete read baseline save none.
Preparation and source/audit/job writes share rollback. Source completion
admission, consumption, retirement and client application remain required before
this candidate's source-delta path is ready for deployment.

`load_source_flow_preparation` validates the stored checksum, canonical encoding,
import/audit identity, source selection, scope identities, input bindings and
every referenced row image before returning an immutable candidate. Missing
preparation is distinct from corrupt preparation: the latter raises an explicit
read-model error. `read_source_flow_row_changes` then reads just those source
identities once per project selection and compares stable row IDs/digests to
produce unpublished before-images, upserts and deletes. Neither helper certifies
current input continuity or publishes heads/events. A caller must hold its
publication fence and still verify intervening input changes, current head roots,
context/aggregates and atomic outbox publication before using these differences.

Prepared v2 source tasks record `source_flow_dependency_step.v1` in their existing
`output_detail` at completion. It references the preparation hash and only the
global/project/comparison versions actually incremented by the fresh owning
guard; read-only dependencies are not writes. Borrowed/replayed guards cannot
invent another increment. Replaying the same persisted output retains its prior
step. This is dependency evidence, not a complete FLOW publication proof: source
and projection transitions and current head/context checks are still required.
Validate per-key contiguous revision intervals; task `finished_at` is not an
immutable ordering signal because recovery can replay a previously stored output.
Resolved vendor task scope/counts are persisted at completion after progress and
cancellation monitoring stop, so strict event replay sees the original scope.
Updating that task row in its handler would block its separate progress connection.

Prepared-source admission helpers separately verify dependency intervals and source
manifests under the caller's publication fence. Dependency admission requires all
five source tasks, bound to the same preparation/audit/batch, and exact contiguous
per-key increments; missing keys start at zero. Selected project scopes ignore
unrelated project changes, while organization scopes account for all projects.
Source admission verifies the immutable import event digest, exact base revision,
current source manifest and unchanged other sources. Ramp retains its explicit
legacy hash format. Neither helper alone admits projection revisions, current
heads, context or outbox writes; source completion integration is still pending.

Projection admission additionally checks the five successful source tasks against
their persisted output identities and the captured/current projection counters.
Each fresh stage advances its counter once; replay reuses that output. Other
counter changes disqualify the candidate. These small identity checks do not
construct a complete runtime and do not themselves publish a source delta.

`lock_source_flow_baselines` combines these three conditions under a non-writing
organization fence in the finalizer transaction, before any project/head locks.
It locks candidate content heads in scope-hash order and requires both the saved
root and saved data-input hash. A newer complete read or edit disqualifies that
head. Returned heads still need authoritative current context and verified row
differences before atomic patch/outbox publication; no source finalizer currently
invokes this path.

Source row differences include aggregate before/after values over every captured
affected source record, including unchanged sibling leaves. Reuse the full FLOW
footer function so original amounts count once per source identity and split
amounts retain the same cent rounding. Computing these totals from changed leaves
alone is invalid. These small values are inputs to future context publication;
they do not certify shared candidate dictionaries or publish the footer by themselves.

`read_transaction_flow_candidates` reuses complete-read candidate loaders on the
owning publication transaction. It reads common master catalogs once and each
distinct contract scope once; `None` and `()` retain their all/empty contract
semantics. The consumer must still bind row-specific contract scopes with the
existing contract binding function. The resulting base catalogs alone are not a
complete presentation context and this reader does not publish any delta.

`source_flow_publication.prepare_source_flow_contexts` combines admitted source
row totals with current transaction-owned financial summaries, FLOW rollups,
candidate catalogs and source coverage. Contract allocation scopes are bound
once per current project rather than by revisiting every leaf. Mutable metadata
and candidate/coverage references are updated together; the existing bucket
patch preparer supplies final count and content-root bindings. Coverage must be
complete. This preparation currently has no finalizer/outbox integration and
has not qualified all scope, empty-result or degraded-financial cases.

`persist_source_flow_scopes` prepares every admitted scope before writing any,
then uses the existing head CAS and bucket digest writer and binds each target
head to its current data inputs. It returns source patch bodies but neither
commits nor emits notifications. Its caller must retain admission locks and roll
back the complete transaction on any failure, including future outbox failures.
The returned source patch schema is not yet consumed by desktop clients and this
writer is not yet called by production source-task completion.

Source publication can append deterministic per-scope `source_flow_published`
events in the head-writing transaction. The append verifies the saved preparation,
scope binding and target head; replays must match content and full event identity.
NOTIFY follows only a newly inserted event and is delivered on transaction commit.
SSE removes source patches outside the subscriber's project scope and recomputes
the outgoing content hash. Finalizer recovery and desktop source-patch application
are still not connected; this is not yet an enabled import completion path.

`finalize_source_flow` now composes preparation loading, input/head admission,
row differences, context generation, head persistence and event append in a
caller-owned transaction. It returns explicit missing/not-admitted/published
states. Retries recover the original event sequences without rewriting heads;
each event declares the complete published scope set so a partial retained set
cannot certify completion. Recovery validates event content, identities and
actor binding. The desktop consumer and preparation retirement remain pending.

The existing compute runner now has a bounded post-commit source recovery step,
including idle drains. `BUSINESS_SOURCE_FLOW_DELTAS` gates it and remains off by
default until client qualification. Ready imports retain finalization status in
the project task's existing output detail. Failure preserves the successful
compute result, records a sanitized error type and schedules a 30-second retry;
terminal publication/admission outcomes are not retried every idle poll. Targeted
compute runs only drain operations associated with their explicit target jobs.
Project-output replay now checks its immutable persisted output before acquiring
write guards, preserving dependency revisions and finalization metadata.

The client source FLOW candidate builder reuses the scalar path's complete
candidate assembler and immutable row store. It replaces candidate directories
and source coverage in an isolated payload, checks every target shared-context
reference, applies upserts/deletions and verifies the resulting complete root.
Unchanged row objects remain shared; verification failure leaves the original
snapshot intact. The subscriber now verifies the source event digest, immutable
event identity, operation and scope binding before activating its exact-root
successor through the existing encrypted bucket cache. Epoch/base changes during
assembly prevent activation; duplicate covered events do not rewrite the cache.
Source notifications now carry a local verified display marker with upserts and
deletions. View authority checks the count/identity transition; the controller
reuses unchanged GridRow objects and the Qt reconciliation path rather than a
model reset, then reapplies local filters/grouping and binds the new footer.
Dropdown directories on unchanged display rows are rebound from the verified
successor. Each source is parsed once per rebind, equal shared objects are
retained, and changed display wrappers share their new directory while preserving
the prior generation. Business values and edit descriptors are not changed by
this presentation step. The preceding import/projection notification sequence
and full-scale performance still need qualification before enabling source deltas.

Source import and compute-job notifications are not legacy row patches. The SSE
enricher therefore does not build complete FLOW for them. The desktop legacy
row-patch handler rejects unsupported entity/field pairs before manifest I/O or
complete-row inventory construction. Ordinary invalidation notifications still
reach the window; avoiding redundant controller-scheduled refreshes throughout
an import remains a separate required validation.

With `BUSINESS_SOURCE_FLOW_DELTAS` enabled, source preparation also appends a
small scope-specific `source_flow_prepared.v1` event in the source transaction.
Its operation, preparation digest and exact complete base root permit a bounded
client wait, not financial authority. The subscriber verifies the event identity
and digest; only contiguous import/job notifications from the same operation are
coalesced. Other operations, gaps or expiry resume normal handling. The window
retains its verified surface and starts one five-second recovery timer, bound to
scope/runtime/state/view-generation/operation; progress does not extend it. A valid final source
delta cancels recovery and clears the pending state. The timeout is a failure
recovery bound, not a relaxed performance target or successful-completion claim.

Reconnection revalidation clears any preparation wait from the old stream.
A new view generation replaces its recovery timer; late callbacks from the old
generation cannot schedule a read in the new generation.

Complete FLOW reads use transaction-local `enable_nestloop=off` alongside the
existing `jit=off`. Materialized sibling/history sets must not be rescanned per
leaf when fresh or stale statistics underestimate the scope. PostgreSQL can
still use loops required by lateral dependencies. This setting applies to the
pooled complete-read transaction and expires on exit; ordinary paged/record
reads and subsequent pooled operations retain their original planner settings.
The full-scale fixture separately covers absent statistics and verifies pool
setting restoration. This does not waive the complete-load latency threshold.

The desktop factory now negotiates `normalized-row-arrays.v6` inside the existing
`flow_bundle.v1` response. v5 retains v4 row profiles and replaces each row's edit
binding list with groups `[entity_id, expected_revision, variable_payload,
template_indices]`. Only identical string-valued variable payloads are grouped;
other extensions remain separate. Decoding restores the same immutable edit
mapping before checking the unchanged row/content roots. Empty groups, duplicate
fields, invalid indices/revisions and payload field-key overrides are rejected.
An unrecognized legacy descriptor remains inline without loss. Manifest and
stream requests, including their retries, negotiate the same encoding. A
response using another encoding is rejected. The server retains v3/v4/v5 readers
and writers; deploy this matching server before distributing the new client.
v6 additionally replaces mirrored structure values with a per-row integer mask.
Bit positions follow header value-field order restricted to the fixed
`MIRRORED_STRUCTURE_FIELDS` wire allowlist. Only the same immutable value object
is aliased; missing or distinct values remain explicit. Decoding validates mask
range/type and null targets, restores structure after shared row profiles, and
then verifies the unchanged complete row/root. No source value or edit permission
is inferred from a similarly named field. This reduces duplicate client objects;
current full-load timing still fails the 15-second acceptance target.

FLOW authority builds legacy descriptors and retained bindings from one stream
of route specifications. Consumed complete normalization creates shared templates
only when a template is first encountered, and freezes each shared per-row
identity payload once; it does not first construct complete route dictionaries
for every field. Contract override and allocation-assignment revisions remain
distinct. This changes temporary construction only, not routes or content hashes.

Desktop FLOW row stores retain `FlowColumnValues` vectors using shared immutable
column layouts, including bundle decode, encrypted-block reopen and changed-row
activation. Layout catalogs are bounded to 256 shapes; extra shapes retain frozen
dictionary values without dropping fields. Unchanged rows and existing layouts
are reused by a delta. Runtime/presentation validation and the Grid adapter accept
this internal mapping alongside legacy dictionaries. Use the FLOW canonical
encoders (or `flow_json_default` for explicit JSON output), and `thaw_flow_value`
when a mutable draft is required; raw `json.dumps` cannot encode value vectors.
Wire formats, canonical hashes and encrypted cache plaintext remain compatible.
Complete bundle encoding can overlap PostgreSQL registration of its already-built
index. The encoder waits for successful registration immediately before emitting
`end`; a rejected input fence therefore cannot produce a complete candidate.
Encoding failure/cancellation joins or cancels the registration task, and only a
successful full body enters the existing cache. No client activates preceding
header/dictionary/row bytes without end, EOF and root verification.
Complete bucket-index construction uses the pinned `orjson` runtime through
`CanonicalJsonEncoder`. It preserves the existing sorted JSON bytes: floats
retain Python's canonical representation, compact edit bindings expand their
exact descriptors, and unsupported native values use the standard encoder.
A per-construction cache holds at most 256 immutable subtrees; incremental
hashing still uses the standard encoder and must yield identical roots.
Missing native support retains correctness through that standard path, but
does not qualify the faster timing. Install the pinned desktop/API requirements.
The FLOW Grid adapter formats declared table columns (including user-hidden
columns) rather than internal proof/structure fields. Raw values remain available
for edits, exports and attachment lookup. Contract candidates bind one row at a
time. Grid metadata retains immutable `FlowEditBindings`; removing a forbidden
raw-amount route filters its compact binding without expanding the remaining
routes. Other views retain their existing display-field behavior.
Packed FLOW display cells use `FlowDisplayCells` over the same source values.
Formatting occurs on lookup; a shared per-prepared-table LRU retains at most
4,096 rendered cells. Mapping enumeration still covers every declared column,
including hidden columns, so full export and local queries retain their scope.
Display aliases and private edits remain separate from authoritative values.
`FlowFieldSet` shares immutable permission-field profiles until a row-local
presentation change needs its own set. Filtering copies mutable overlays and
field sets instead of sharing draft edits with the complete base.
Packed FLOW Grid rows expose raw cells through `FlowCellOverlay`, a mutable
presentation mapping over the immutable verified column vector. Only private
markers, candidate bindings and draft overrides are stored separately. Deepcopy
retains the immutable base and isolates mutable presentation changes. Consumers
must use mapping access rather than require a concrete raw-cell `dict`.
The Grid's contract-candidate iterator opts into this representation; server and
legacy candidate consumers keep their existing dictionary behavior.
The existing isolated complete-FLOW PostgreSQL test can include real Grid-row
preparation with `COSTFLOW_MEASURE_FLOW_GRID=1`. It reports preparation time,
memory, complete row counts and request-through-preparation wall time separately;
this alone does not include widget installation or paint. Setting
`COSTFLOW_MEASURE_FLOW_WIDGET=1` additionally installs the rows in a real Grid,
shows and repaints it, checks the complete model count, and records widget memory
and continuous request-through-paint time in that isolated client process.
Neither functional success nor preparation-only numbers qualify P5 without
the full memory, timing and repeated-edit/switch acceptance evidence.

Pooled complete FLOW reads consume a named server cursor within the same
repeatable-read transaction. Its 1,000-row internal buffer is not a public
pagination contract. SQL-derived digest, footer and final details are built
in one pass, releasing raw rows as they are converted. Exceptions close the
cursor before the transaction exits; partial details never become a complete
snapshot. Query-runner adapters preserve their existing buffering semantics.
Ordinary bounded reads retain their existing cursor behavior.

Migration 085 adds a database-maintained `fingerprint_input_version` to source
rows. It is an internal validation token, not a source identity, financial
revision or editable value. INSERT and every UPDATE generate a fresh UUID,
including repeated writes in one transaction. Fingerprint jobs bind the token
and computed fingerprint together in `business_source_fingerprint_rows`.
Project input coverage reads only identity/deletion/batch metadata when that
binding matches. Missing/old/mismatched bindings use the existing full source
body and fingerprint validation, including detection of changed proof hashes.
Leaf/vendor generation, empty-source and source-inventory checks remain intact.
Both producer and reader detect schema capability, keeping older restored
schemas usable. No read silently backfills or rewrites a source/proof row.

The initial UUID default in 085 rewrites existing source storage and needs a
rehearsed lock window and disk/WAL headroom before deployment. It preserves
business fields and existing fingerprints; their null bindings retain full
validation until an ordinary fingerprint job recomputes them. Old-server
rollback can retain the additive columns and trigger: old readers validate
full bodies and old writers leave unbound proofs. The trigger/token approach
does not use transaction IDs or physical tuple locations as lasting identity
(see PostgreSQL [system columns](https://www.postgresql.org/docs/15/ddl-system-columns.html)).

Migration 086 keeps the FLOW node digest domain unchanged (exactly 64 lowercase
hexadecimal characters), replacing its quantified regex with a length check
and a negated invalid-character search. The replacement is validated before
the old constraint is removed, then renamed to the original constraint name.
Apply through the transactional migration runner. No business row/hash,
foreign key, bucket identity check, RLS policy or application format changes.
The ALTER/VALIDATE lock window must be rehearsed before production use; this
is not a disk-reclamation operation. Rollback before commit restores the old
constraint and data. Existing applications still see the same accepted values.

Source delta inventory/commit POST requests (`/source/inventory` and
`/source/delta`) have an explicit 8 MiB UTF-8 JSON limit. A snapshot import
retains the complete identity/hash inventory to detect deleted records, while
uploading only changed row bodies. A 40,000-record inventory therefore exceeds
the ordinary 1 MiB request limit even when only 200 bodies change. Desktop
encoding and API streaming enforce the same wire cap before parsing, including
missing or false Content-Length values. A server that advertises
`source.delta.gzip.v1` in the inventory response also accepts a lossless gzip/base64
commit envelope within that 8 MiB wire cap. Desktop compression is used only when
the ordinary commit exceeds the cap; old servers receive no new envelope.
The API checks import authorization before decompression, bounds expanded UTF-8
JSON to 128 MiB, rejects corrupt/truncated/trailing gzip data, then validates the
ordinary `SourceDeltaCommitRequest` and uses the same atomic transaction.
No intermediate partial import, truncation, split publication or automatic
retry is introduced. Other methods/routes retain their existing limits.
Inputs outside either bound fail with 413. This capacity correction preserves
source values, inventory/hash/revision checks, permissions and atomic publication;
it does not qualify source latency or a production proxy's configured capacity.

Source inventory comparison treats content fingerprints as a cache. Missing or
stale entries are compared against stored business/raw content in bounded batches
inside the same read-only repeatable-read transaction. Valid cached matches keep
the compact path; valid mismatches still require their bodies. Comparison does
not backfill fingerprints or mutate sources. Lark alias/cross-source collision
checks still run after matches are identified. New source identity/timestamp
metadata is significant and must not be dropped merely to reduce request size.

Source-timestamp refresh invalidation uses a metadata-only runtime epoch. It
fences older timestamp reads and rejected metadata candidates without expiring
the complete organization/project business snapshot that triggered the refresh.
Business/session invalidation still advances the metadata epoch through the
existing global authority counter. The internal `source_metadata` snapshot now
uses the same account/scope, manifest, completeness and content-hash checks as
other authority reads. The PostgreSQL reader binds page rows and their revision
in one read-only snapshot; page merging identifies each source by `source_key`.
A successful metadata-only source notification updates the labels and refreshes
the small verified metadata cache. Session loss clears those labels and fences
late callbacks; temporary read failure retains previously verified history.

Project-summary double-click navigation records its restorable cascade only
after the target project/view snapshot is installed. Cold-directory continuations
are bound to the originating session, project and view. The primary branch and
secondary project selection then reflect the installed scope; failed reads,
superseded choices and removed catalog projects cannot save a successful cascade.

Attachment downloads verify existing same-name files against the received bytes.
File counts alone do not prove completion. Different-content collisions fail
visibly, exclusive creation preserves concurrently created files, and secondary
supplier archives contain only files verified for that download task. Explicit
retry retains the original supplier destinations and successfully received files.
Browser qualification here is a local controlled HTTP source with an isolated
profile, not a third-party login or production download qualification.

Source FLOW publication retains the complete reader's project-row-count
authority evidence for unfiltered organization scopes as well as explicit
project scopes. Counts are read from current leaf rows under the existing
publication fence, with zeroes for catalog projects without rows. Organization
FLOW may also contain unrecognized-project rows, so the count map is not a
replacement for its complete row count. Incremental and fresh snapshots must
agree on their complete context and content root, including this evidence.


### Approved standard-name release verification scope

The default remains the full product Gate. For the explicitly approved standard-name
release, use the existing check.ps1 with -ValidationScope standard-names. The original
lane runner freezes exact selected and excluded cases before execution. Name import,
identity/navigation, display, review, shared editing/permission/SSE, history, real
PostgreSQL recovery and update compatibility remain required; unresolved relevant
cases are retained. Reviewed fixed-value financial formula and legacy L3 admission
branches that cannot enter the modified name/shared runtime path are excluded by
case, including passing variants of the same pure function. Their original failed
JUnit remains evidence; no financial rule or permission is changed. Supported
editor parameters, source-money/manual-field protection and PG history/ABA remain
required. An excluded case is not reported as passing or as a proven
baseline failure. Compile, maintained-test Ruff, touched-source Ruff, generated-doc
checks, exact clean commit/tree and real-PG no-skip requirements remain. Build must
explicitly request the same scope and validate its hash-bound selection. This scope
is not a waiver or whole-product qualification, and does not authorize installation,
publication, server deployment or production writes. Signing and upgrade/rollback
checks remain separate mandatory artifact stages after validation results are reported.

Cost Summary overlays the current active Project Info master name and display number
in its existing consistent read transaction. The new read-only `summary_project_number`
controls visible labels and ordering in both current cloud and legacy presenters.
`summary_project_id`, row keys, profile OCC and persisted financial values remain
unchanged; display-label updates do not require a financial recomputation.

After startup restores a legacy project ID, a verified project directory may follow
its canonical ID and load an independent current view even when an earlier forward
write remains unconfirmed. The original request is retained without replay; active,
queued and history operations still keep their existing fences. New explicit edits
use the newly verified view's identity and conflict checks.

File import distinguishes unavailable online permission verification from an
explicit server denial. Both stop the import; a network failure or timeout does
not claim that the account lacks permission.

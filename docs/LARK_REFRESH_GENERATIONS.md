# Automatic Lark refresh generations

A successful new Speed/Payment automatic collection supersedes the previous
collection for the same source and Request No., including a change from 2000
to 10000 with unchanged Submitted/Completed times, or a real decrease. Manual
file import retains strict ordering. A generation is CostFlow collection order,
not a Lark revision or freshness proof for an arbitrary uploaded file.

## Coordination

Migration `088_source_refresh_generations.sql` adds a `(org, source)` head and
durable collection runs. Existing revisions, inventories, delta uploads,
preview hashes, mutation idempotency and successful response snapshots remain
the write chain. Current source storage remains limited to org `local`.
Browser profiles, cookies and Lark credentials stay on the desktop.

The desktop calls `/source/refresh/begin` before opening/reloading Lark and
exporting. The server fixes its generation, source revision and export scope.
An active same-source run blocks another client. The 120-second lease renews
every 30 seconds, with a 30-minute hard deadline, through login, export, download,
queueing, parsing, preview and commit. Existing Speed all-tables export and its
one same-export download retry remain.

A successful download belongs to a UUID directory under the normal downloads
path. The exact file is hashed/bound and verified around parsing and before
commit. Failure never searches for or promotes an old file; a new generation
must export again. Same-content collections have different pending identities.
The first capture-bearing `/source/inventory` seals the complete normalized
manifest and artifact hash. Changing sealed inputs is rejected. Capture scope
is included in inventory/confirmation hashes and mutation request identity.
Only a server-validated persistent run creates the internal reconciliation
context; a client declaration alone cannot relax ordering.

Commit locks: existing idempotency lock → org import gate → refresh head →
source revision → existing source/manual/dependency locks. Begin uses org gate
→ head. Renew/close use head only. No DB transaction spans browser operations.
Database `clock_timestamp()` is checked after locks and at finalization, not
transaction-start `now()`. Commit admission requires a live short lease and
retains the head row lock through finalization. After admission that lock fences
successors; the blocked heartbeat is no longer required to renew the short
collection lease. Finalization checks the same run/generation/identity and the
original 30-minute hard deadline. It never admits an already-expired collector.
Source writes,
the original receipt and run success/head release share the same transaction
cursor. A failed final fence rolls back all of them. Expired/replaced runs cannot
renew or commit. A late old close cannot release a successor.

When coordination is enabled, every uncaptured legacy Lark inventory/preview/
commit is rejected, including after the active run has finished. Old automatic
and old manual requests cannot be distinguished safely. The updated explicit
manual-file entry sends `X-CostFlow-Lark-Import-Intent: manual_file`; the API
binds that intent into the inventory/receipt identity and applies strict source
ordering. It remains blocked by an active automatic run. The header is ignored
by older servers, preserving the old manual delta wire schema. Old raw-upload
pending operations are not silently upgraded; existing result lookup remains
available. A successful result is replayed; a known uncommitted old preview is
cancelled before a visible restart-to-delta message, while uncertain/validating
results retain their old identity for lookup. A not-found result also requires
explicit file reselection. Recovery never uploads or confirms the legacy file.
This is a normal-client mixing policy, not proof that a malicious client did
not mislabel an import as manual.

Identical successful retries return the original receipt before lease checks.
No-change and partial-conflict receipts also terminate their run without
inventing a source business revision. On uncertain commit response the desktop
checks the original result, never gives that file a new generation. If the
outcome remains uncertain, heartbeat stops and the server lease expires.

Same-batch same-number different business contents remain a conflict even when
event times differ. Equal duplicates may coalesce. Cross-source collisions,
occupied keys, multiple historical parents and tombstones are not silently
merged/restored. Automatic refresh is incremental: absence does not delete.

## Manual fields and totals

This is an independent rollout/rollback unit, disabled by default:
`BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED=1`. The generation flag does not
enable it. With the money unit disabled, modified rows retain legacy row-wide
amount protection and scalar amount publication; no new provenance is granted.
An amount edit while disabled removes any earlier auto tag so later re-enabling
cannot erase that intervening manual amount. Existing provenance/audit records
are retained. Change the setting consistently across API and workers after drain.

Source facts update in the existing parent; manual overlays remain separate.
New edits persist `__amount_origin_v1` in existing split-row override JSON, also
covered by undo history. Notes, recognition, vendor/contract and dynamic-inclusion
edits do not freeze otherwise automatic money. Explicit amount and structure
edits retain monetary values, including zero. Historical row-wide flags cannot
prove which field changed: `legacy_unknown` amounts/topology are retained and
identified in their tooltip. This also retains amounts that may historically
have been automatic: no claim is made that every non-manual amount refreshes.
Other source facts still update. No historical
production backfill or automatic redistribution is performed.

Provenance is read from persisted manual overlays, never source-upload raw JSON.
Client split mutations cannot submit `leaf_overrides_json`, `amount_origin` or
`__amount_origin_v1`. Explicit user structure writes are always marked modified
by the server; an uploaded `is_user_modified=false` cannot cancel protection.
Server-owned undo/redo restores recorded state, not client-supplied provenance.

If source total becomes 10000 while manual leaves total 2000, leaves remain
unchanged and publish the 8000 difference. This is a split warning, not a source
conflict. Old clients can render the existing total-mismatch tooltip; new clients
also show the explicit preserved difference. Warning flags follow the existing
projection and content-hash path.

With the money unit enabled, amount edits use the existing queued record publication, including when
`BUSINESS_SCALAR_EDIT_MODE=atomic_v1`: the current single-leaf delta cannot carry
changed sibling warnings. The UI follows the existing pending-job lifecycle;
the rebuilt record recomputes and clears the difference for all its leaves.
This trades the amount-edit fast path for consistent group publication. Notes
and other eligible scalar edits retain their existing fast path and derive
amount provenance from the manual overlay, not a projection-table column.

## Rollout / rollback — not executed here

1. Qualify migration/RLS and real PostgreSQL/API concurrency in isolation,
   including final-fence rollback and independent clients.
2. Apply the reviewed migration through the existing gate, then deploy the server
   with `BUSINESS_API_LARK_REFRESH_GENERATIONS_ENABLED=0` and
   `BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED=0`; ensure the generation feature
   is not explicitly present in configured features. Drain old workers
   before changing packed projection-row code.
3. Accept the coordination unit independently, then enable
   `BUSINESS_API_LARK_REFRESH_GENERATIONS_ENABLED=1`. `/ready` and capability
   advertisement require schema marker `costflow.lark-refresh.schema.v2`, exact
   columns/types/nullability/defaults, validated keys/checks, non-bypass business
   role privileges and the expected local-only RLS policy. Catalog errors/drift
   fail closed. This catalog query itself still requires real-PG qualification.
   Migration 088 is an unshipped candidate; never silently replace an already
   applied earlier candidate migration or delete its tables to obtain readiness.
4. Deploy the desktop. New desktop with old/disabled server visibly refuses
   automatic collection; the explicit new manual delta entry remains available.
   It never strips capture fields or falls back to raw import. When coordination
   is enabled, old clients' new uncaptured Lark writes are blocked even without
   an active run. Already-successful identical result replay performs no writes.
5. Separately accept provenance/undo, scalar-vs-record publication and the
   cross-client amount warning matrix before enabling
   `BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED=1` consistently on API/workers.
6. To roll back money behavior, drain pending publications, turn only its flag
   off consistently, and republish affected projections through the reviewed
   task path; a flag flip alone does not rewrite existing cached presentation.
   Keep provenance/history. To roll back coordination/server, stop new automatic
   collections and drain/expire runs first, leaving run/audit tables intact.
   New desktops fail visibly against old servers. Neither rollback clears old
   source conflicts or backfills legacy ownership.

This patch is independent of 2.4.7 acceptance, does not raise a client floor,
deploy, migrate, refresh production or clean historical conflicts. Synthetic
tests do not establish the screenshot's actual batch cause.

## Qualification limits

Fast tests cover domain rules, reconciliation with a no-I/O cursor, file binding
and presentation. Disposable PostgreSQL/API checks live in
`tests/test_source_generation_lease_postgres.py` and
`tests/test_source_generation_matrix_postgres.py`. They exercise actual migration
088/RLS/catalog readiness, lease fences and clock/lock admission, whole-import
rollback including head/run and source fingerprints/versions, manual versus old
automatic requests, TCP response-loss receipt recovery, and all four C/M flag
combinations through real queued projection publication. Money checks include
undo/redo, spoofed ownership rejection and edits made while M is disabled.

The separate `tests/test_source_generation_remaining_postgres.py` exercises
`atomic_v1` note/cost-code recognition and amount routing with M off/on through
real repository transactions, queue publication and idempotent readback. It also
runs the official SourceDeltaWorker, parser, RawFileImportClient and HTTPX
transport against loopback TCP, with real XLSX and SQLite pending identities.
One committed response is truncated: zero transport retries exercises the
worker's result recovery; the desktop default retry exercises identical commit
replay. Cancellation clears pending without a source commit. Cache invalidation
is observed as a callback; Qt repaint and desktop cache behavior are not tested.

An additional real 125-second observation leaves the 120-second server lease
and client 30-second heartbeat unchanged. Two synthetic authenticated HTTP
sessions alternate actual workbook imports (including a decrease), then verify
equal complete FLOW rows, amounts, revisions, hashes and event cursors. These
are explicit fresh reads against one server, not two real devices or live SSE
and local-cache convergence. Fixture projects must match the official parser's
address output and have the relevant publication scope prepared.

The retained Linux runs use synthetic bearer authentication and real database
session checks. Earlier lock/deadline faults shorten deadlines while retaining
the actual database wall clock; the unshortened heartbeat observation is idle,
not a load test or a 30-minute hard-cap qualification. Live Lark/browser export,
SSO/TLS, real-device cancel/repaint, project/vendor recognition moves, and a full
release gate remain unqualified. None of these tests identifies or cleans the
screenshot's historical conflicts.

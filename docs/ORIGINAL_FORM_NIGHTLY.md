# Default-off original-form continuation

This entry refreshes evidence for existing Payment/Speed source transactions.
It does not import API-only records, replace the base source table, invent a
supplier or map ADU contracts. Production scheduling remains disabled until a
separate approved configuration, migration and deployment acceptance.

## Shared implementation and actual entries

- Desktop source import already calls `continue_original_forms` after its
  source receipt. The desktop and server use the same 25-record Payment and
  250-record Speed limits and exact receipt-scope validator in
  `costflow.services.original_form_batches`.
- The authenticated `/source/refresh/original-forms` entry and the scheduled
  adapter both call `refresh_original_forms`. Both use `LarkNightlyCollector`'s
  evidence-only official reader, the same allowlist/projector and complete
  source binder, Payment supplier approval verifier and Speed currency verifier.
- Both persist through the original inventory comparison, delta preview,
  `PostgresBusinessRepository.import_source`, sealed source refresh lease,
  revision/content checks, business audit and ordinary compute queue. No second
  parser, source writer or projection implementation is introduced.
- When explicitly enabled and configured, an ordinary changed Payment/Speed
  source import queues its original-form follow-up in the same source commit.
  Replaying that import does not create another run. Original-form commits do
  not recursively create follow-ups. The existing per-source nightly clock
  also refreshes existing rows. These conservative runs inspect all current
  records of the selected source, rather than only changed records.

## Real authority, not a session substitute

`BUSINESS_API_ORIGINAL_FORM_RUNTIME_ENABLED` defaults off and requires the
existing API-sync, source-nightly and atomic-publication gates. The existing
source-refresh schema must pass its normal read-only structural/RLS checks.
Runtime flags install code; they do not grant access.

The configuration route is
`PUT /api-sources/{payment|speed_lark}/original-forms/nightly`. It requires a
current authenticated global administrator with an active real actor session,
source-import permission, an explicit revision, time zone/time, enabled state,
`protocol="source-config-original-forms-v1"`, and
`mode="refresh_existing_original_forms"`.

The configuration audit binds all registered original-form tables, their hashes,
the evidence protocol, existing-row-only scope and after-source-import trigger.
An old generic source configuration cannot authorize this writer. Every write
rechecks the same application's repository/schedule binding and the current
backend identity. A typed `ScheduledOriginalForms` capability additionally
binds the real claim, source, owner, fixed source snapshot, next exact chunk,
begin key and durable source-refresh lease. Its empty session is explicitly
distinguished from a human session. It creates no account or credential.
Ordinary empty-session capture, a callable, a stored marker, a wrong source,
changed owner, old audit or changed progress cannot substitute for this check.

## Durable bounded continuation and honest completion

Migration 093 extends the existing scheduler slot with one JSONB `progress`
field. It stores the immutable source snapshot and ordered record keys, exact
chunk begin keys and original successful receipts. It adds no new scheduler,
task framework or credential store. Migration 093 has only been applied in
disposable tests. Any existing production tables require explicit review;
unknown schema conflicts are not silently ignored.

Ordinary human refresh leases omit the new authorization field entirely, keeping
their persisted JSON readable by the previous `RefreshLease(**state)` decoder.
Scheduled leases necessarily contain that field. Before rolling back to a
pre-extension binary, drain or close active source-refresh heads while the
current runtime still has authority, then disable these explicit configurations
and verify no active scheduled head remains. If authority was already revoked
and the current runtime cannot close a head, rollback is blocked pending an
approved recovery. Keep historical receipts intact; an old binary cannot
operate on scheduled lease rows. Default-off behavior alone is not a rollback
plan for already-enabled runs.

Each chunk commits atomically through its own original source-refresh run.
The collection and provider calls remain outside the business write fence.
Receipt admission checks both the shared complete compact source proof and the
fixed scheduled scope under the original fence. Identity/configuration checks repeat
at final completion, so late revocation rolls back that chunk's business data,
audit, jobs and success receipt.

A lost response is resolved from its same mutation and refresh receipt. A
restart reads the original begin key before collecting another chunk. Expired
ephemeral capture reuse may create a fresh capture only after the old chunk is
known failed; there is one bounded retry. Authorization/provider denials are
not converted into missing records or retried through another identity. The
existing source claim attempt/deadline limits remain in force. Interrupted or
blocked work retains its progress instead of claiming all records completed.

Missing unique bindings, unverified Payment suppliers and observed unsupported
Speed currencies retain explicit pending input counts. They do not produce a
successful schedule publication. Collected chunks can still have genuine
successful compute jobs: the consumer proves their original refresh receipt,
business mutation and exact job ownership under current configuration rather
than fabricating a live source-import claim. All normal compute claim, cancel,
input-version and output guards remain required. A successful evidence refresh
does not imply every source was eligible for a contract or that every compute
job has finished. `GET` on the configuration prefix reports these separately.

## Source proof and performance boundary

The collection revision is not used alone as proof that source rows are
unchanged. Payment/Speed's normal source UPSERT and soft-delete paths advance it
under the existing input fence, but restored data and direct SQL can change a
row without advancing that revision. The complete compact proof includes every
active record key, original record identity, request number, PostgreSQL `xmin`
and migration-085 `fingerprint_input_version`, plus the collection revision.
It detects selected and unselected edits, inserts/deletes and new identity or
request-number ambiguity. Manual cells remain separate inputs and are never
replaced by this evidence writer.

Both human and scheduled refresh use the same repeatable-read preparation
outside the write fence, complete compact proof validation inside admission,
and selected-row content hashes. Only selected raw rows are loaded for normal
chunks. On a cold content-hash cache, missing hashes are prepared once outside
the fence in batches of at most 512 rows. Admission validates the complete
proof before installing them, so the ordinary content-root publication needs
only compact inventories, not a surprise full raw reload inside the fence.
The original mutation response records its before/after proof and pending
keys. Scheduler continuation validates those actual owned mutation/refresh
receipts, including nonincrementing audit-only receipts and an opening chunk
whose commit succeeded before the worker saved its progress. A foreign change
cannot be accepted merely because its collection revision is newer.

The ephemeral capture stores separately compressed records. Binding and cache
compression/selected decoding run off the event loop; a continuation does not
decompress the entire capture. Existing complete-capture byte limits remain
32 MiB compressed and 100 MiB expanded, with at most two entries and a 600-second
TTL. Initial official collection/binding still materializes the complete
allowlisted capture and the compact source identity inventory. These limits
are not a total RSS bound. Compact proofs and persisted progress are still
proportional to the complete source; this is not constant-cost chunking.

For N records and C chunks, the read-scaling tests expect at most 5N raw rows
(3N under the fence), including one cold preparation. Complete compact proof
scans remain 3C+2 total, 2C+2 under the fence, in addition to the original
content-root's compact inventories and schedule/receipt metadata reads.
Their JUnit `original_form_metrics` property reports returned raw rows and
serialized UTF-8 bytes, compact proof scans/rows/bytes, total/max fence time,
10 ms heartbeat lag and elapsed time. Instrumented time includes measurement
overhead; byte counts are encoded returned values, not network wire bytes.

The isolated small PostgreSQL run measured the expected linear raw reads:
501 Speed rows produced 2,505 raw row reads (1,503 fenced), 12,482,170 encoded
bytes, 11 compact proof scans (8 fenced), 3.41 seconds elapsed, a 0.668-second
maximum fence and 45.5 ms maximum heartbeat lag. For 26 Payment rows it measured
130 raw reads (78 fenced), 693,068 encoded bytes, 8 compact scans (6 fenced),
1.22 seconds elapsed, a 0.236-second maximum fence and 5.4 ms maximum lag.
These are local focused measurements with provider doubles, not extrapolated
25,000/5,000-row results or production service-level guarantees.

The 25,000-Speed/5,000-Payment cases require the explicit isolated serial
resource window `COSTFLOW_TEST_ORIGINAL_FORM_SCALE=1`; ordinary focused runs
skip those cases before setting up PostgreSQL. They measure the actual
original-form collect/commit/publication chain with official-reader/approval
test doubles and 4 KiB unrelated raw payload per source record. Downstream
compute terminal correctness is tested separately. Passing small continuation
tests does not establish these larger latency/memory budgets, real provider
rate limits, or a safe production enablement limit. Keep the runtime disabled
until representative scale acceptance is recorded. Existing limits are a
3,600-second collector deadline, 300-second publication deadline, and a
120-second renewable refresh lease with a 1,800-second hard deadline.

The formal PostgreSQL C lane forbids skips. It must set
`COSTFLOW_TEST_ORIGINAL_FORM_SCALE=1` and run both large parameters with all
assertions intact in its coordinated resource window. The default opt-in
skip is only for focused development runs, never an accepted formal Gate
exception or a substitute for measured scale results.

Live Payment throughput has a separate lower bound: a uniquely verified
approval normally requires at least three provider calls, each with the
retained 0.25-second pacing delay. At 5,000 records that is at least 3,750
seconds before network time, longer than one collection attempt. The existing
bounded retry must resume committed chunks; neither a fast database fixture
nor a small chunk size establishes one-attempt completion at that scale.

## Remaining boundaries

The old general FLOW nightly collector still refers to missing candidate
projection/mapping modules. This original-form entry does not repair or claim
completion of the basic Payment/Speed API source-row import. That writer needs
its own verified original mapping and permission-preserving integration.
Existing human source imports can trigger this follow-up after their normal
commit. ADU remains outside this SFH/source-evidence change.

Focused tests use explicit official-reader/approval doubles and disposable
PostgreSQL. Live provider access, installed-client convergence, final release
gate, production migration and enabling the clock are separate acceptance
steps, not implied by those tests.

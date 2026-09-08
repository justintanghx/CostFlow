# CostFlow 2.3.2 cloud latency investigation

Status: implementation and verification in progress. The production image has
not been changed by this investigation. Measurements below distinguish the
running production system from isolated local reproductions.

## User path and acceptance

The affected path is a source refresh, business edit, or import, followed by
durable jobs, authoritative project publication, and a client displaying that
publication. A successful write response alone is not completion. Financial
values, source text, recognition, permissions, optimistic concurrency, cancellation,
and independent-client convergence must remain correct.

The investigation includes source refresh, budgets, contract ledgers, financial
ledgers, suppliers, cost-code definitions, and project information. Their job
sets differ, but all affected cost results pass through project publication.
Ordinary edits must not wait for unrelated projects to recalculate; shared
directories must still reach every authorized project that uses them.

The current impact rules map these operations to the shared terminal:

| Operation | Work before project publication |
| --- | --- |
| Source refresh/import | Source fingerprints, split projection, supplier recognition and supplier rollup |
| Project directory import/edit | Project recognition, supplier recognition and supplier rollup |
| Supplier directory import/edit | Supplier recognition and supplier rollup |
| Cost-code definitions | Changed-source scan and affected project calculation |
| Contract ledger import | Contract rollup and affected project calculation |
| Budget import | Affected project calculation |
| Financial/payment ledger import | Contract rollup and affected project calculation |
| Project profile import/edit | Affected project calculation |
| Split-row edit | Split projection, supplier recognition and supplier rollup |

This is a source-backed route map, not a claim that every import dialog was
manually exercised. The retained source-import chain and typed project-area edit
provide real mutation-to-publication checks; HTTP/cache/Qt and independent-reader
checks cover delivery through the common terminal.

## Verified baseline

Source baseline: `7bd2a483dd4d0025c0040f8863dc92444c75d889`, tree
`7be1e9735abde49475b1e683061f8db5179fb8dd`. GitHub main and production image
labels both identified this source on 2026-09-08. The image digest was
`sha256:bb07652a28fc78c773c4a472d4c51e52831180cd6ee17688e4ce8366775bb56e`.

Production observations used read-only transactions and bounded SELECT/EXPLAIN
probes. No production job was enqueued, source changed, service restarted, or
database configuration changed. Temporary SET LOCAL comparisons applied only
to the diagnostic connection and were rolled back.

The representative workload subsequently reproduced the unresolved problem:
438 projects, 30,002 source records, 40,003 process leaves (50,003 physical
projection rows including split parents), 1,778 suppliers, 833 contracts,
278 cost codes and 97 current budget versions. Each synthetic budget has only
one effective row; this matches version counts, not all production budget detail.
On Python 3.13.15 / PostgreSQL 15.8 / JIT off, the original shipping source
`7bd2a483` required **389.437 seconds** for initial full publication and
**215.222 seconds** for 19 financial plus 419 directory-only publications.
Financial preparation took 1.901 seconds during the full publication. The
separate source fingerprint phase took 14.429 seconds. Complete publication
and independent-reader checks passed, including all 419 unchanged business
hashes; the 60-second performance criterion failed. This local reproduction
uses matching runtime versions and representative directory counts, not a
production data copy or a measurement of WAN or GUI latency.

The same fixed workload at `97405d89` subsequently measured **116.055 seconds**
for full publication and **67.382 seconds** for the directory batch, reductions
of 70.2% and 68.7% against shipping. Both still fail the 60-second criterion.
The source fingerprint phase was separately 1.539 seconds. All 419 unchanged
business hashes and independent fact readbacks passed. These are measured local
runs, not a production latency promise; the financial preparation was 1.038
seconds in this run. The representative typed project-area edit took 0.555
seconds to commit and 2.289 seconds through two independent readers.

The remaining full-publication stages included 43.204 seconds of fact
preparation, 24.674 seconds of temporary compaction, 17.845 seconds of final
binding and 19.635 seconds of snapshot INSERTs. Preparation includes packing
and SQL; the nested timings must not all be added. The directory batch still
prepared 419 candidate packages for 18.704 seconds, bound 438 packages for
19.490 seconds and inserted their snapshots for 20.621 seconds. This justifies
evaluating less eager publication in addition to the completed local fixes;
see [client assembly and publication boundaries](CLOUD_PUBLICATION_CLIENT_BOUNDARY.md).

The first repaired candidate
`0e2ec822` still required **372.955 seconds** for full publication and
**184.889 seconds** for 19 financial plus 419 directory-only publications.
This is a performance failure, despite complete fact/hash correctness.

The same workload at `f87ec3c9` subsequently measured **198.448 seconds** for
initial full publication and **131.636 seconds** for the 19 financial plus
419 directory-only batch. These are separate measurements: 131.636 seconds is
not the full-publication time. Relative to the first repaired candidate above,
the improvements were 46.8% and 28.8%, respectively; both remain performance
failures. Against the original shipping baseline, the reductions are 49.0%
and 38.8%. The source fingerprint phase
was separately 3.049 seconds. All 419 unchanged business hashes matched and
independent readers verified the published facts.

The later full-publication profile recorded contract-scope SQL at 2.573 seconds,
process-cost scope SQL at 18.738 seconds, snapshot INSERTs at 31.144 seconds,
packing at 18.119 seconds, and encoding at 47.560 seconds. Financial preparation
took 1.413 seconds. For the directory batch, candidate preparation was 39.271
seconds, binding was 47.342 seconds, and snapshot INSERTs were 33.335 seconds;
the preparation and binding totals include their respective hash/encoding work.
These results justify continued work on repeated packet processing and storage,
rather than claiming that the remaining delay is financial arithmetic.

The full-publication profile attributed 73.332 seconds to 438 contract-scope
queries, 41.575 seconds to process-cost scope queries, 37.971 seconds to snapshot
INSERTs, 93.688 seconds to encoding, and 30.974 seconds to packing. Nested stage
timings overlap and must not all be summed. Typical complete packets were about
1.18 MB before gzip: roughly half was row mutation authority. The actual current
generation's aggregate gzip size was 34,282,227 bytes. The financial rollup
preparation itself took 1.788 seconds. The dominant work is preparing and
persisting complete authoritative display inputs, not adding the monetary values.

The representative typed project-area mutation took 0.803 seconds to commit,
3.289 seconds from submission to completed publication, and 3.906 seconds from
submission through two independent providers' correct readback. These timings
exclude real WAN and GUI latency. The source fingerprint phase was separately
4.344 seconds; neither publication timing includes the entire source-import chain.

A later production read-only probe found why the contract-scope query remained
slow: `coalesce(is_deleted,0)=0` obscured column statistics, estimating 8 and 12
rows where the two tables actually supplied 833 and 778. A nested-loop join
discarded 647,313 pairings even for a project with no matching contracts.
Expanding just those two predicates to `(is_deleted=0 OR is_deleted IS NULL)`
preserved the complete raw, reconciled and final-scope results, and selected a
hash join. Execution fell from approximately 129–238 ms to 2.3–3.1 ms across
empty, one-row and 46-row scopes. A preceding materialization-only variant did
not improve performance and was not adopted. No database setting or index was
changed for either probe.

| Observation | Measured baseline | Interpretation |
| --- | --- | --- |
| Latest 25,106-row source import | Created 10:43:41 UTC; executor drained 10:48:22 UTC | About 281 seconds to drain; this does not include subsequent desktop rendering |
| Global bootstrap | Queued 09:38:55 UTC; executor drained 09:44:09 UTC | About 315 seconds for the publication workload |
| Fingerprint result / affected projects | 26 changed rows / 19 projects | Input size alone does not describe the derived publication work |
| Financial output revisions | 19 projects advanced; 419 retained their prior financial revision | The financial calculation was scoped |
| Client publication heads | All 438 projects advanced | Shared-directory changes still regenerated unrelated projects' complete packets |
| Current metadata barrier | One project 0.130 s; all 438 projects 0.272 s | This already optimized metadata query was not the measured minute-scale bottleneck |
| Real SplitEngine, local | 40,000 recognitions in 5.742 s | Recognition alone does not explain the wait; this excludes PostgreSQL and publication |
| Largest production project preparation | 930 included fact leaves: prepare 2.195 s, compact 0.414 s, bind 0.893 s | Repeating work across projects materially increases total latency |
| Shared candidate-directory preparation | 6.087 s | Three contract pages accounted for most SQL time |
| Contract page, production | Approximately 1.6 s per 251 rows | Repeated vendor/project/contract-line scans; JIT on/off did not explain it |
| Complete contract directory, production read-only old/new comparison | 833 contracts, 4 pages: 5.9656 s to 0.2093 s | Same repeatable-read transaction; complete payload/hash equality; each repeated directory scan changed from 251 loops to 1 |
| Encoder profile, local 1,000 leaves with authority | Boundary scanner 1.881 / 2.198 s | About 86% in Python boundary checking; C JSON encoding approximately 0.130 s |
| Full local PostgreSQL publication, 438 projects / 30,000 generated source rows | 224.759 s | A complete local reproduction of minute-scale publication latency |
| Same local data, directory change with 19 financial / 419 candidate-only projects | 166.570 s; 3,883 SQL calls | Encoding ran 876 times for 66.691 s; writing 438 JSON payloads took 23.417 s |
| First integrated repair, same directory-change workload | 104.447 s | 419 unchanged business hashes matched; still failed the 60-second performance acceptance, so work continued |
| Shared-directory/SQL repair, same Windows workload | Full publication 182.753 s; directory update 76.140 s | Directory update improved 54.3% from 166.570 s, but still exceeded 60 s; Linux runtime comparison remains necessary |
| Typed project-area edit, same 438-project fixture | Commit 0.360 s; submission to completed publication 2.043 s | One successful job; new area value verified separately by authoritative readback; readback time excluded |
| Source fingerprints, isolated 30,000-row PostgreSQL comparison | 74.1567 s to 4.4918 s | INSERT count 30,000 to 300; all fingerprints and 301 checkpoint values match |
| Supplier recognition persistence, isolated 5,000-row comparison | 10.559 s to 4.622 s | Identical stored fields; 5,000 awaited writes become 50 pipelined batches |
| Supplier rollup persistence, isolated 5,000-row comparison | 11.013 s to 3.681 s | Identical stored fields; original financial numeric types and checkpoints retained |
| Payment facts, largest production project, read-only SQL comparison | 420.595 ms to 20.037 ms | All 874 grouped rows matched; select 1,042 project leaves before joining sources instead of probing all 34,176 sources |

One large production packet contained approximately 4.24 MB of row mutation
authority, compared with 0.95 MB of leaves and 0.93 MB of source records. Source
row counts therefore substantially understate the objects being copied,
validated, serialized, and persisted. These timings measure that application
work as well as SQL; they are not a benchmark of a simple database aggregate.

`business_project_rollup_outputs.row_count` counts the complete financial snapshot,
including unchanged rows copied forward. It must not be reported as the number
of projects whose financial formulas were recomputed. The financial revision
inside each project's values and the separate publication heads establish that
distinction.

## Root causes and changes under verification

1. **Misleading job completion time.** PostgreSQL `now()` remains the transaction
   start time. A long calculation transaction consequently recorded completion
   near its start. A real PostgreSQL regression reproduced a completion timestamp
   preceding actual handler completion by 41.67 seconds, including lock waiting.
   Claims and successful completion now record wall-clock timestamps; each
   attempt emits a bounded `compute_job_finished` event with job type, status,
   and monotonic elapsed milliseconds. The durable result remains transactional.
2. **Repeated processing for directory-only publications.** A supplier-directory
   change republished 419 projects whose financial results were unchanged. The
   existing path copied and reconstructed their row authority, reread the shared
   project directory, serialized temporary packets, decoded them, copied them
   again, and encoded final packets. The repair reuses already verified immutable
   business authority and transaction-local shared inputs where valid. Contract
   choices, failure coverage, per-project financial identity, and hash validation
   remain authoritative.
3. **Expensive bounded JSON scanning.** The protection against oversized JSON and
   long uninterrupted encoder calls visited enormous numbers of repeated scalar
   nodes in Python. The repair optimizes that scanner while retaining bounded
   encoder calls, compressed/uncompressed byte limits, and exact JSON semantics.
4. **Contract directory lookup multiplication.** Contract pages repeatedly
   scanned the same 1,778 supplier rows, 439 project rows, and 2,449 contract lines.
   The repair batches those lookups for the current page while preserving manual
   override, explicit identity, normalized-name matching, and scoped pagination.
5. **Unrelated source scans in project queries.** PostgreSQL could choose all
   source records as the outer side of a join even when a payment calculation
   requested one project. Materializing the selected project leaves first made
   that measured query about 21 times faster without changing its result. The
   all-project query became slower under that plan, so the optimization belongs
   only on the single-project path. The original recursive scope behavior stays
   intact; production contains six leaf-parent relationships that must not be
   silently discarded by a simplification.
6. **One database round trip per source fingerprint.** A full source fingerprint
   pass performed 30,000 awaited INSERTs for 30,000 rows. Inserting the same
   values in batches of 100 removes almost all those round trips while retaining
   each existing checkpoint, exact fingerprint hashing, replay identity,
   scoped deletion, and transactional cancellation. This phase is outside the
   publication-only timings above and must not be counted twice.

Supplier recognition and supplier rollup persistence also waited separately for
each row. Their original typed INSERT parameters now use psycopg's pipelined
`executemany` in groups of 100. This reduces awaited round trips; unlike the
fingerprint `unnest` change, it does not reduce the number of SQL INSERT
statements executed by PostgreSQL. A 251-row real source import verifies all
five actual job types, exact progress checkpoints, source coverage, financial
results, and complete fact identity through two independent providers.

Publication also reuses its already encoded JSON bytes for PostgreSQL storage,
avoiding another full Python JSON traversal inside the async parameter adapter.
Both the stored JSONB and gzip representation still reproduce the same content
hash. A 438-insert adapter-only comparison saved about 2.4 seconds; this alone
does not explain or eliminate the much larger database write cost. A separate
temporary-table compression experiment was insufficient to justify changing
production compression settings or adding a migration.

The representative-packet storage probe subsequently separated the costs:
passing the 1.18 MB packet as PostgreSQL JSONB consumed approximately 68 ms of
database CPU before storage, while passing the same bytes as bytea took about
7 ms. An ordinary local round trip was 0.37 ms. Logged dual-storage INSERTs took
83.5 ms with pglz and 67.6 ms with lz4; the latter increased the compressed JSONB
column size by about 21%. Disabling TOAST compression increased storage and WAL
substantially without improving the complete INSERT. These were isolated,
rolled-back schema experiments, not applied database changes. JSONB conversion
is a measured application-storage cost, separate from financial SQL aggregation.

Packing also deep-copied nested scope values before its final JSON round trip
already detached every input. Removing those redundant copies preserves the
same normalized Decimal/date representation and independent input/output trees.
An eight-pair packet comparison preserved every output field and showed lower
CPU in seven pairs; exact gains were noisy, so the integrated workload remains
the performance authority. Fifteen focused fact/view checks passed.

Increasing worker concurrency alone would not remove these repeated costs and
could increase memory consumption and lock contention. The first intervention
is to remove measured redundant work, then measure the unchanged concurrency
contract under the complete workload.

The recursive cost-scope parent join also scanned all 49,531 projection rows for
some singleton projects. A read-only comparison restricted its parent relation
to every row of the selected source records, retaining parents and siblings in
other projects. Complete raw and scope hashes matched. The largest scope fell
from 138–144 ms to 104–115 ms, and a scope with a leaf-parent relationship from
56 ms to 21–23 ms. Small scopes regressed by less than 1 ms because their old
indexed parent lookup was already cheap. The all-project path is unchanged.

## Avoiding unchanged master imports

A real secure file-import reproduction found that re-importing the same supplier
workbook with a new idempotency key changed no business fields, source records,
dropdown options, or financial values, but advanced both supplier row revisions,
changed the shared candidate-directory hash, and ran three downstream jobs. All
three published project heads advanced. Replaying the same logical confirmation
was already idempotent; this defect concerns a new logical import of equal data.
The historical production directory change lacks before/after master rows, so
this reproduction does not establish the cause of that particular event.

The current repair compares the actual final fields written by each project,
supplier, or cost-code UPSERT, including its existing default/ownership and
restore rules. Only changed input rows advance their master revisions. An import
with no changed rows retains its namespace and global dependency revisions,
records a successful independent audit/history entry, and queues no calculation.
The desktop reports the unchanged files and avoids reloading the current page
when every confirmed file is unchanged. A mixed batch still refreshes after a
real change. A project-master change also limits its source/financial scope to
the changed resolved project identities and genuine shared-record dependencies.

The existing ordered handling of repeated supplier/code identities is retained;
this is not a new deduplication policy. Two conflicting rows in the same file
can still perform real intermediate changes. `rows_changed` counts changed
input rows; `rows_imported` retains the existing processed-row count. Final
confirmation also rechecks the three master import namespace revisions under
the existing organization lock, so an intervening file import produces the
existing conflict response instead of overwriting from an old preview.

The importer, existing ownership/default/cancel behavior and Qt checks passed
120 focused cases. Separate Python 3.13 / PostgreSQL 15.8 runs verified all
three namespaces through real HTTP imports, durable jobs and two readers.
In the small equal-supplier-file reproduction, jobs fell from three to zero,
no project head advanced, and entry through independent readback fell from
0.8746 to 0.1925 seconds. This is not a full-import latency projection. The
retained product gate remains pending.

## Editing and connection state

The grid already displays an accepted input synchronously. A stored edit and a
verified calculated result are separate later terminals. The reproduced defect
was that unavailable-result responses during publication were labeled as a
failed connection. During SSE
gap reconciliation they could also emit a false disconnect or escape the
listener's verification-recovery handler.

The server now returns `runtime_snapshot_pending` only when durable active or
retryable work explains every missing or stale project generation. A malformed
packet, uncovered dead/cancelled job, or missing head without recoverable work
remains `runtime_snapshot_unavailable`; it is not described as normal computing.
The client now keeps normal publication waiting separate from transport failure,
preserves the verified surface as read-only while freshness is unconfirmed, and
displays "Saved. Confirming the latest cloud results" after the generic mutation
acknowledgment. Pending responses do not consume the transport reconnect limit.
The original revision, cursor, hash, and optimistic-concurrency guards remain.
Same-revision snapshot reloads must finish pending page revalidation before
editing resumes. A valid publication event bypasses the existing retry timer.

Focused PostgreSQL/read-model/API/runtime checks passed 195 cases; separate Qt
checks exercised input, acknowledgment, pending-result and recovery states, and
37 SSE checks covered repeated failure/pending transitions. These focused runs
overlap and must not be summed as a distinct-test total. No polling interval was shortened.
The existing transfer preparation poll can add up to approximately one second;
that scheduling fact is not proof of the user's particular delay. The available
desktop error log predates the reported edit, so earlier TLS/timeouts cannot be
attributed to that episode. Live WAN and GUI latency remain to be measured on
the installed candidate.

A separate real recognized-cost-code mutation traversed the actual source import,
split-row identity, mutation endpoint and four downstream jobs. With 438 project
directory entries, 1,778 suppliers, 833 contracts, 278 codes, and one published
project containing 251 source records, acknowledgment took 0.287 seconds,
acknowledgment to publication took 2.803 seconds, and submission through two
independent providers' correct readback took 3.770 seconds. The source rows and
unrelated leaves were unchanged; the old/new cost-code allocations differed by
exactly the edited amount. This is a representative-directory single-project edit,
not a 30,000-row import, a full 438-project publication, or a WAN/GUI measurement.

A separate real PostgreSQL/HTTP diagnosis established another cause of save
waiting: while a global publisher was deliberately paused inside its actual
encoding worker, PostgreSQL identified that publisher as the ordinary editor's
lock blocker. The edit had neither acknowledged nor persisted. Releasing the
publisher allowed its commit and the independent HTTP edit to complete; the
new field value was then read back. This proves the current organization-lock
coupling, not the duration or cause of the user's particular incident. Moving
the exclusive gate after existing comparison/head/counter writes creates a
lock-order cycle with normal editors or other publishers. That proposed change
was rejected; this long global lock is still unresolved.

## Further publication work

The current project-only encoder emits canonical JSON, hashes the same bytes it
compresses, and validates canonical stored bytes without serializing the same
fact tree a second time. Legacy spellings retain semantic-hash verification and
all identity/source/leaf validation. Real Linux packet measurements reduced
compact-plus-bind from 120.87 to 103.15 ms; legacy first-read processing is slower
than the canonical path. One hundred focused cases and five PostgreSQL/HTTP/Qt
cases passed, including bounded encoding, cancellation and independent readers.

Batch publication also reads physical FLOW identities in one grouped query,
retaining distinct source-record counting, inactive-dynamic records, deletion
and empty-project behavior. Twenty-six grouped identity and publication checks
passed. Neither these focused checks nor individual stage gains establish that
the remaining whole-publication performance problem is solved.

## Verification record

The isolated PostgreSQL workload uses a task-owned PostgreSQL container limited
to two CPUs and 2 GiB, with loopback-only access. Performance workloads run
serially: separate test schemas still share database advisory-lock identities.
The production server and local container are different environments; local
ratios are not an installed-production latency guarantee.

Production readback additionally confirmed Python 3.13.15 with the exact pinned
dependencies, PostgreSQL 15.8, and service connections with JIT disabled. The
first local experiments used PostgreSQL 16.15; its test fixture also replaced
connection options and left JIT enabled. Those measurements remain comparative
diagnostic evidence, but the final workload and gate use a separate PostgreSQL
15.8 container with JIT disabled. No production setting was changed to create
that alignment.

The initial 30,000-row fixture matches project and row counts, but has only three
supplier directory entries, three cost codes, and no contracts. It therefore measures publication
mechanics, not the full production directory payload. A later representative
fixture includes split rows, 278 cost codes, and larger supplier/contract
directories as reported above. It still does not reproduce every production
budget detail, source text distribution, WAN condition, or competing user load.

Four focused failures also reproduce in an independent archive of the untouched
baseline commit. Two fixtures omitted the now-required authoritative
`scope_cost_code`; one asserted obsolete non-editability for an off-process
contract association. These tests now assert the existing typed route and
revision. The display registry also omitted the already-shipping
`op_attributed_contract` grid column, despite its existing formatter and mutation
route; that missing local registry field is restored. All supported wire
contracts retain their shipped field lists because existing desktops compare
those contracts for equality. No assertion was waived.

Initial focused evidence: two real PostgreSQL timing regressions pass after
failing on the baseline; 107 existing runner/cancellation checks pass. The
existing 40,000-recognition test, 16 cache/SSE checks, and five desktop edit and
repaint checks passed before the performance implementation. These results are
not substitutes for the final candidate gate or the complete operation-to-client
benchmark.

Final before/after workloads, correctness checks, retained gate identity,
independent review, and production application/rollback instructions will be
recorded here after the source is stable.

## Project calculation eligibility under discussion

The user proposed a separate "whether to calculate" project setting. This is
independent of the existing "whether to display" setting. The current global
default Cost Summary set contains exactly 108 projects; a production read-only
count found 15,207 process leaves and 12,201 distinct source records in that set.
Personal filters and account permissions were not used to establish this count.

The proposal would initialize those 108 projects as enabled, retain disabled
projects' previously published facts and manual edits without advancing them,
and rebuild only a re-enabled project from current inputs. It would reduce work,
but does not by itself establish instantaneous edits or remove the measured
query and publication inefficiencies. No calculation-eligibility field or
lifecycle behavior has been implemented by this investigation at this point.

Implementing that lifecycle would require coordinated changes to publication,
directory invalidation, bootstrap readiness, zero-project handling, and the
project/type/owner scopes shown in analysis. Raw imported records and project
recognition candidates must remain complete; excluding a project from heavy
calculation is not authority to delete its source or misassign its records.

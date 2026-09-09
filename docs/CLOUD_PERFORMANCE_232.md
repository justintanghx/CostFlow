# CostFlow 2.3.2 cloud latency investigation

## September 9 production read regression and availability recovery

The `95d623fb` candidate passed its retained gate, but the subsequent production
business smoke failed the 15-second Cost Summary read. Deployment readiness and
six project-view convergence checks did not establish summary availability.
Production therefore returned to the `eager` publication policy on the same
2.3.3 image, without restoring a database or discarding intervening user writes.
Two authenticated public HTTPS summary requests then returned 108 projects in
3.961 and 2.359 seconds. Those are read timings, not import or GUI edit timings.
Client-feed publication remains a separate, unfinished acceptance step.

The latest isolated data copy reproduced an approximately 78-second PostgreSQL
status query. For each of 438 projects it scanned 2,220 historical financial jobs,
repeatedly fetching wide TOAST-backed project scopes: about 2.9 million shared
block accesses, with no temporary-file spill. An operation-id index trial did
not resolve this cost and was not applied to production.

The shared status reader now materializes actual pending jobs before checking
project membership. Terminal coverage is converted to an object once per project;
covered terminal jobs are filtered before their historical project scopes are
read. The existing status, dependency, coalescence, proof/hash and input-version
checks remain. The durable real-PostgreSQL regression failed on the old query
with 83,378 shared-block accesses and passes the unchanged 5,000-block bound,
including new pending work and an uncovered failure on independent projects.
The actual 438-project query plan executes in 3.987 seconds; transmitting and
validating complete proofs adds time. This local snapshot still had a legitimate
pending job during that measurement, so it is not a ready-summary latency claim.

The isolated restore had copied immutable financial revision 47 without its
publication counter, which remained 46. Its first normal recovery attempt
correctly failed on the duplicate snapshot key. After restoring that local
counter consistently, the normal queue/worker path published revision 48.
Two independent read-only providers then returned all 108 displayed summary
projects in 8.264 and 7.832 seconds with identical complete content hashes.
All 438 projects still participate; these measurements exclude WAN and GUI time.

The shared deployment controller also verifies the restarted containers before
running the unchanged vendor validator through `compose exec -T business_api`.
A second `compose run` inherited the live service's static IP and caused the
first deployment failure. Its replacement keeps full vendor verification and
container/image checks; it does not relax the deployment result requirements.
Forward repair also accepts an explicitly expected running version 2.3.3 under
the fixed 059 candidate profile. It binds recovery to that observed process and
image, retaining signed-source, migration-ledger, backup and maintenance checks;
it never represents the already deployed candidate as version 2.3.2.

## September 9 successor candidate: remaining full-gate findings

The complete gate on `00a037ff` was **failed**, not qualified for release:
A had 5,733 cases, no failures/errors and one existing opt-in SQLite oracle
skip; all 796 cases in 86 isolated B modules passed; C had 382 cases with
four failures. The failures exposed an intermittent cross-project ledger lock
timeout and three input-coverage timeouts. The following repairs are in the
2.3.3 candidate; production deployment and the final candidate gate remain
separate acceptance steps.

Actual PostgreSQL plans identified two remaining read costs. The legacy
project-job branch copied four large task rows, containing 56,000 JSON record
references, once for each of 2,002 records just to discard them as record-scoped
jobs. That branch consumed 4.36 seconds out of a 4.76-second pending-job query.
It now materializes only the thin unscoped-job rows once. The durable regression
uses 4,000 records and the unchanged eight-second SQL deadline: the old query
timed out and the repaired query passed, including its failed-job and explicit
empty-record correctness assertions.

The source lookup could also choose an import-date index constrained only by
source key, discarding an average 999 rows per lookup. Coverage now obtains
the actual selected record identities and supplies their cardinality as typed
arrays, allowing a bulk source join instead of that per-record limited scan.
Leaf aggregation still covers every sibling of the exact source identity.
The 30,000-source/40,000-leaf cold cases retain their five-second SQL deadline;
no index, planner setting, ANALYZE command or timeout increase is used by this
repair.

The concurrent-ledger failure was reproduced deterministically by pausing a
project A code edit while it held its transaction locks. Project B's unrelated
Ramp ledger commit then failed at the existing two-second lock deadline.
Recognized-code and remark edits now omit the flow-number/Ramp candidate locks
because neither edit changes matching candidates. Exact record/project locks,
old/new ownership checks, expected revisions and candidate-changing mutation
fences remain. The five-project concurrent batches, paused-transaction case,
and foreign-code ledger-preview cases passed together. Another 45 focused
tests passed across dependency scopes, source readiness, publication and the
two-desktop path.

The real automatic SSE path exposed an ACK ordering defect: an own notification
started the view read before the HTTP save response arrived. Reusing that read
did not bind the newly verified ACK to its generation, so a normal pending
response discarded the permission to continue editing. The retained read now
gets the same verified ACK binding as a newly started read. Foreign events,
stream gaps, session changes and invalid receipts still retire that permission.

Two actual Qt windows with independent users/caches, loopback HTTP, automatic
SSE, real PostgreSQL OCC, four imported records and real background jobs passed
the code/amount editing path. One run measured 1.4 ms/0.6 ms input returns,
0.308 s code ACK plus next-record editability, 0.236 s amount ACK, and 3.898 s
until both windows received updated results. The maximum Qt heartbeat gap was
23 ms. Raw source rows remained unchanged; independent clients converged on
the same project-view hashes. These are small-fixture local measurements, not
WAN/full-data latency promises. Amount edits retain their existing financial
revalidation fence; the code/remark continuation contract is not extended to
amounts by this repair.

The earlier approximately 32-second refresh submitted **all 30,000 rows** in
snapshot mode, of which the first 1,000 changed. Those changes touched all
438 projects. It was not a 1,000-row incremental request or a one-project
benchmark.

Two complete normal runs on `f9dc4c35` now distinguish those request modes.
The actual 1,000-row incremental request acknowledged in 3.523 seconds and
reached two consistent 108-project summaries in 60.620 seconds. Its initial
30,000-row import reached the same terminal in 54.530 seconds. A subsequent
full-snapshot run, with 1,000 changed rows, acknowledged in 9.948 seconds and
reached summaries in 64.262 seconds; its initial import took 111.011 seconds.
All 16 runtime module hashes matched their launch bindings. Both runs retained
raw fields, manual edits, OCC/history and independent-reader convergence, with
matching financial/summary hashes and no diagnostic SQL or observed exceptions.
These are isolated service measurements, excluding upload, HTTP, WAN and Qt.

The same initial fixture slowing from 55 to 111 seconds prevents treating the
earlier timing as a stable guarantee. CPU and SQL stages both slowed, including
unchanged supplier processing; a machine/runtime contribution is plausible but
has not been proven. The incremental request still touches all 438 projects,
so fewer submitted rows mainly reduce admission work, not downstream scope.

Under these slower conditions, both existing cold-coverage regressions again
timed out at their unchanged five-second SQL deadline on `f9dc4c35`. A bounded
set-based experiment passed both cases and all four coverage correctness cases.
Coverage now materializes the selected sibling-leaf aggregate once and joins
fingerprint/vendor rows by their full unique identities, avoiding three sets of
per-record probes. Missing-leaf identities still cannot borrow fingerprint or
vendor proof. This follow-up changes only the shared coverage query; its final
normal benchmark and retained gate are separate from `f9dc4c35`.

The resulting `42ddd44c` normal incremental run acknowledged the initial import
in 13.137 seconds and reached two summaries in 103.362 seconds; the subsequent
1,000-row update acknowledged in 3.054 seconds and reached financial readiness
in 55.660 seconds and summaries in 59.270 seconds. All 16 runtime module hashes,
raw/manual/OCC/history checks and independent readers matched; no diagnostic SQL
ran. The 35 focused coverage, ledger-readiness and publication cases passed.
The initial-import 60-second target is not met in this slower run.

The immutable image built from `42ddd44c` also passed real application startup
and the retained 059 rehearsal database: an actual financial job and two demanded
packets preserved all seven raw/master/manual table hashes, the accepted project
profile write and financial values. Independent readers agreed across five views
of both projects. This small-fixture image qualification is not a WAN benchmark.
Its subsequent full gate exposed a release-document version mismatch in lane A
(5,733 cases, one failure, one existing opt-in skip). That known-red gate was
stopped during B; C did not run. The documentation correction requires a new
candidate identity and final gate; neither this image nor the old gate is a
completed release qualification.

Status: implementation and verification in progress. The production image has
not been changed by this investigation. Measurements below distinguish the
running production system from isolated local reproductions.

Earlier source-import checkpoint: `42661f6d` reached financial readiness
in **52.966 seconds** and two complete 108-project summaries in **55.171 seconds**.
Its source import acknowledgement was 6.721 seconds. The preceding `2ba4febe`
run regressed to 278.754 seconds because another cold query took 226.346 seconds;
the repaired query took 2.898 seconds in this normal run. All 438 projects still
calculate; calculation eligibility has not been added. Financial readiness now
met the 60-second criterion in that run; the later variability above remains
unresolved. The complete audited run, including
subsequent requested detail and independent-reader validation, took 60.770 seconds.
The observed 3.695-second edit acknowledgement during final publication remains
a performance debt. Qualification and rollout are separate from these service
benchmark results.

Both the earlier 66.024-second run and the current 52.966-second financial terminal
use deferred publication and have zero project packets. Only the subsequently
requested project is packaged.
Demand-based preparation is therefore already included in this measurement;
its benefit must not be counted again as an unimplemented future saving.

The new slow query is `project_input_coverage`. A controlled cold-table
regression reproduced a five-second timeout, and the estimated plan showed a
one-record estimate leading to repeated evaluation of the entire grouped-leaf
aggregate inside a nested loop. The repair uses record-correlated leaf
aggregation and unique source/fingerprint/vendor identity lookups. Existing
indexes cover the full identities; no migration or planner configuration is
needed. With 30,000 sources, 40,000 leaves and 30,000 rows in each recognition
table, all four tables lacking statistics, project and explicit-record queries
took 2.553 and 2.771 seconds. Seventeen real PostgreSQL coverage and ledger
readiness tests passed. The subsequent `42661f6d` complete import ran without
diagnostic SQL or statistics controls on Python 3.13.15 / PostgreSQL 15.8 / JIT
off with 2 CPU / 2 GiB. All 16 imported module hashes matched the frozen source.

The `2ba4febe` update of 1,000 sources reached financial readiness in 32.534
seconds and both summaries in 34.625 seconds. Initial and updated financial
hashes, manual inputs, raw fields, revisions, history and independent readers
matched the earlier checkpoints. Correctness passing does not excuse the
initial-import performance regression. The repaired `42661f6d` update reached
financial readiness in 29.877 seconds, both summaries in 31.799 seconds, and the
audited terminal in 37.431 seconds. Initial and updated financial and summary
hashes match `2ba4febe`; all raw/manual/revision/history and two-reader checks pass.

The refresh input needs a precise qualification: it submits the complete
30,000-row source snapshot again, with 1,000 changed rows. Those changed rows
reference all 438 projects, including their natural split siblings. This is
neither a 1,000-row request nor a single-project workload. Its 31.799-second
summary terminal cannot predict a single project's edit latency or by itself
prove unnecessary recalculation of unrelated projects. The exact bound driver
and its input generator were rechecked; the separate
`42661f6d-refresh-input-clarification.json` preserves this clarification without
rewriting the original timing receipts. Acquisition, upload, HTTP and desktop
rendering remain outside these service measurements.

### Desktop entry verification

The real Grid / HTTP / PostgreSQL / server SSE integration now covers both FLOW
and COST_CODE. After the first recognized-code edit is acknowledged, an independent
source record remains editable while its derived publication is pending, including
after the first operation's job event. Both edits survive final calculation and
regrouping; their physical leaf identities and field revisions match their receipts.
The original source rows and verified old snapshot remain unchanged. A separate
reader verifies the final content and event sequence; COST_CODE uses a separate
desktop runtime assembling the same project-facts contract.

In the focused run, Grid input returned in 1.2 ms (FLOW) / 1.4 ms (COST_CODE), and
the next record was editable after 399 / 400 ms. This is a two-record fixture with
in-process HTTP, local PostgreSQL, and explicitly delivered server events and jobs.
It measures the real edit entry and continuation path, not WAN latency, production
load, final aggregate readiness, or every editable field. The receipt is
`client-code-entry-flow-and-cost-code-verified.xml` in the task evidence directory.

The interrupted `d188500b` retained gate is not a pass. Its five lane-A failures
were test-contract mismatches; the long Qt shard also reproduced a fixture that
scheduled window deletion without delivering DeferredDelete. A regression failed
on the old fixture, and explicit deletion-event delivery fixes that test lifecycle.
The unchanged product's full cloud-view Qt shard then passed all 212 selected
cases in 385 seconds. These focused results do not replace the final candidate
gate or establish a production GUI memory defect.

### Actual 058/059 and old-process recovery rehearsal

The isolated database `costflow_perf_059_rehearsal_20260909` was verified absent,
created from `template0`, and populated from the reviewed empty legacy schema,
001–012 SQL and the real 013–058 migration application function. Its 46-entry
ledger was read back; this reconstructs the current domain, not a historical
production backup. The real shipping image then imported three sources, produced
four natural leaves across two projects, and served identical complete packets
to independent readers.

The actual fixed candidate deployment SQL was tested with an injected failure
immediately before its final COMMIT, followed by the unchanged successful SQL
and a same-hash retry. Complete schema and ledger contracts matched after rollback;
106 business tables retained their data through the upgrade. Nullable seals and
the existing structure, RLS and grants passed the actual readback checks.

The candidate process repaired old unsealed financial output, materialized a
requested project and served five matching views to two readers. A second
project's pending materialization made the old-worker handoff precondition false.
The operator sequence then used the candidate in eager mode to settle that work
and publish all active project packets before starting the old process. A real
project-profile edit accepted during this sequence survived an actual old-worker
calculation and the subsequent candidate bootstrap/materialization. Both projects
passed independent five-view reads; no pending jobs remained. This verifies the
documented operator sequence, not an automatic queue-conversion command.

Evidence is retained under `42661f6d-059-*` in the task's external evidence directory.
The candidate process used the frozen checkout mounted read-only into the pinned
Linux runtime. Immutable candidate-image qualification, the final product gate,
signing and production deployment remain separate requirements.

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

Real source-import/edit regression testing also found a stale-input hazard:
after a source amount changed from 100 to 200, an automatic leaf could still
carry 100 and the old row revision. Its first cost-code edit then acknowledged
success while copying 100 into a manual split. Both first materialization and
restored automatic-input paths now compare every consumed leaf's source batch
with the active source before writing. A stale leaf returns
`409 split_projection_pending`; rejected edits leave source, split, revision,
audit, event and job state unchanged. Once the real projection catches up,
the edit preserves 200 and two independent providers agree on the final facts.

Overlapping edits exposed a separate scheduling error. Publication ordering
previously considered prerequisites within the same operation, allowing an older
project publication to run before a later operation's queued input jobs in that
project. Complete-source validation correctly rejected that partial state, but
the runner consumed a failure attempt. Publication admission now waits for
intersecting input stages across operations. A waiting global publication also
allows those newer prerequisites to run. The worker rechecks after acquiring
its actual input scope, covering an edit committed between claim and scope lock.
Only that verified wait returns to the queue without spending an attempt; the
update requires the same unexpired lease, attempt and uncancelled running state.
Expired or reclaimed ownership cannot change the job. Actual computation errors,
terminal input failures and cancellation retain their existing failure behavior.
Focused PostgreSQL tests cover the interleaved edit through two independent
readers, scope separation, the claim/lock race and ownership/cancellation races.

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

Production-shape calibration on September 9 found 97 current budget versions
with 20,254 recognition entries, of which 20,247 contain a cost code. Their
snapshot payloads total 19,242,238 bytes. The timing fixture's 97 one-row budgets
therefore substantially underrepresent budget preparation. Its financial stage
timings must not be described as production computation times. The production
counts also found no saved ledger records, 833 active contract headers, and 761
active lines under active headers; the fixture has 833 synthetic contract lines.

A bounded production read-only measurement of shipping `_load_p1_project_financial_facts`
then completed in 5.820 seconds (3.014 seconds of process CPU), with 438 projects,
97 current budgets and 10,762 resulting cost-code fact rows. Budget allocation
took 0.987 seconds, per-project financial formulas 1.083 seconds, and canonical
FLOW SQL execution 2.713 seconds. The entire probe including result hashing and
rollback took 6.468 seconds. Eleven shipping source files were verified against
Git after allowing only their confirmed CRLF line endings. A read-only repeatable
read transaction, five-second statement timeout and eight-second process deadline
bounded the probe. This is one instrumented production core measurement, excluding
outer preparation, completeness checks, ledger refresh, publishing and delivery.
It does not replace the representative before/after pair or prove a 5.820-second
user-visible result.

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

The first retained gate at `32c8edab` (source unchanged from `97405d89`) completed
with a failed terminal: lane A had 11 failures, 5,623 passes and one skip; isolated
lane B passed all 736 tests; PostgreSQL lane C had 15 failures and 277 passes.
Compile, gating Ruff checks and generated-document consistency passed. Two lane A
failures and one lane C failure are branch-related test-interface mismatches.
Other failures include stale shipping-version fixtures, certificate diagnostic
formatting, and an uninitialized public acceptance schema in the new local test
database. These are being repaired and rechecked without weakening the retained
assertions. Focused results do not replace this failed gate or establish that the
remaining publication and editing latency is resolved.

## Financial-first qualification

The opt-in `deferred_v1` publication path now separates financial input seals
from requested project packets. Migration 059 preserves old financial rows with
nullable proof columns. Default eager operation and queued-job mode identities
remain available. Detailed boundaries are documented in
[CLOUD_PUBLICATION_CLIENT_BOUNDARY.md](CLOUD_PUBLICATION_CLIENT_BOUNDARY.md).

Two initial real PostgreSQL scenarios pass: complete financial publication with
zero packets followed by exactly one requested packet and two matching readers;
and a queued packet target superseded by a real directory edit without a false
head. An unrelated project's typed edit advances the overall financial output
while preserving the requested project's proof, financial-value revision and
entire packet. The retained candidate gate is pending.

The first deferred representative run uses the same 438 projects, 30,002 source
records, 40,003 process leaves, 1,778 vendors, 833 contracts, 278 cost codes and
97 single-row budgets as the earlier Linux/PostgreSQL 15.8 benchmark. Its real
financial worker completed in 7.825 seconds with zero project packets. The first
requested project's worker took 2.112 seconds; admission through two independent
readers and all five local view assemblers took 2.970 seconds and produced exactly
one packet. The 11.911-second validation terminal includes additional full-value
hash checks and is not a measured GUI or HTTP response time. The unchanged
synthetic display criteria select zero Cost Summary rows, so this run establishes
financial publication and requested-project timing, not a populated summary's
user-visible latency. The separate real API test exercises a populated summary.

The new terminal deliberately omits the other 437 unrequested packets. It must
not be described as a faster completion of the old benchmark's entire 438-packet
output. Production-shaped budget entries, concurrent recognized-code saving,
old/new complete financial value comparison and source-import upstream stages
remain separate qualification requirements. The observed global lock acquisition
through worker return is 7.770 seconds; this upper bound is not yet a measured
concurrent edit wait.

A subsequent count-calibrated run uses 20,254 synthetic budget entries, of which
20,247 carry the same cost code. It does not reproduce production's distribution
of project/cost-code facts. Its natural concurrent test submitted a real typed
recognized-code edit immediately after the global financial lock was acquired,
without pausing the worker. Saving waited 8.910 seconds while the financial worker
took 8.595 seconds; the edit's four queued computation stages then took another
7.509 seconds. All persisted input and OCC checks passed, but editing latency
remains unacceptable. Read/compute preparation must be separated from the final
locked publication, with current input-version and prerequisite revalidation
before committing. This further lock repair is not yet qualified.

In the same fixture, the input-coverage SQL was independently compared in one
read-only snapshot. Replacing a lateral aggregate per source record with one
grouped aggregate preserved every returned row and full hash, including leaves
belonging to other projects in the same record. Three interleaved runs reduced
the full-scope median from 3.429 to 2.588 seconds; the single-project case was
unchanged at approximately 0.010 seconds. The grouped query is now implemented.
This improvement is not sufficient to resolve the measured global edit wait.

The separate edit-response repair permits serial recognized-code and remark
edits only from verified authority or the same client's valid acknowledgment.
An in-flight request, unknown automatic sibling revision, session/event gap or
conflict keeps the appropriate cells fenced. Failed input remains until the
user retries/corrects that cell or explicitly selects its verified cloud value.
Focused real Qt model tests and separate real PostgreSQL source-staleness tests
pass; this is not yet a direct Qt-to-HTTP end-to-end acceptance result. That real
chain exposed another defect: a typed publication wait inside the FLOW event
enricher terminated an already-open SSE stream. The server now preserves the
original durable event without an embedded manifest for these two explicit
pending types. Corruption, authorization and other unavailable errors still
fail. Client acknowledgment/event identity and unverified observation cursors are
validated separately against the real restricted event payload. A subsequent
real Grid-to-HTTP-to-PostgreSQL/SSE scenario passes two consecutive recognized-code
edits, drains all eight actual edit jobs, preserves every raw source field, and
verifies both displayed and normalized codes plus OCC in a fresh snapshot. A
second independent provider returns the same final HTTP hash and sequence. This
scenario exposed and fixed fresh acknowledgment cleanup replacing a pure code
with its descriptive display text. The final three real/fresh-ACK checks passed
in 16.28 seconds; that test-run duration is not an edit latency measurement.

The original materializer also held its project guard while preparing the packet.
A natural same-project edit in the 438-project fixture waited 1.643 seconds while
materialization took 1.720 seconds. The revised worker prepares in an unlocked
read-only snapshot and only then begins guarded validation/publication. Initial
real PostgreSQL tests verify F/M publication, stale preparation rollback with
attempt refund, unchanged raw records, independent readers and lease/cancellation
fences. Representative measurements must still cover edits both during preparation
and immediately after the final locks are acquired. Measuring only the unlocked
phase would not establish responsive editing throughout publication.

The next representative run calibrates the 20,254 budget entries across multiple
codes, producing 10,978 financial cost-code facts (production's read-only count
was 10,762; distributions are not identical). The shipping image's complete
financial values, including each financial-value revision, exactly match the new
publisher on the same fixture. The old-image reference runs its real financial
prepare/publish transaction and rolls it back; it does not build all 438 packets.
The new financial worker takes 16.146 seconds and produces zero packets; the
requested project takes 1.669 seconds. These are different output terminals from
the earlier full 438-packet benchmark.

Performance is still RED. A recognized-code edit submitted immediately after
the final financial dependency locks were acquired waited 5.402 seconds. Initial
uncontended lock acquisition through worker return was 5.182 seconds. The
financial publisher alone took 2.112 seconds, including 438 snapshot inserts;
final version checks, scope/proof work and writes remain optimization targets.
The same-process preparation-time edit took 5.203 seconds despite no final guard
being acquired; that harness shares a Python event loop for API and worker, unlike
production's separate processes. An independent-process probe is required before
attributing that delay to the production API. A later repeated-edit assertion
stopped the run before its final materializer-lock measurement; the run is not an
overall passing terminal.

An independent-process follow-up, matching production's API/worker separation,
passes the complete persistence/recovery/readback terminal. Saving takes 0.810
seconds idle, 0.965 seconds during financial preparation and 1.065 seconds after
the final materializer locks are acquired. The materializer holds the gate through
commit for 0.458 seconds. The stale financial preparation rolls back instead of
publishing over the edit. Its worker event loop pauses for up to 4.692 seconds,
explaining why the earlier shared-event-loop harness delayed its own editor.
These results isolate the remaining long financial commit lock; they do not
replace the separate 5.402-second final-financial-lock observation.
The independent process invokes the actual API repository service; these timings
exclude HTTP transport, SSE delivery, WAN latency and Qt rendering. The real
HTTP/SSE/Qt correctness scenario above supplies separate evidence for those paths.

The earlier repeated-edit mismatch was isolated to the prepared fixture's
fabricated `record_id`: it seeds the integer row index, while an actual FLOW
rebuild derives the canonical ID from the record key. The ACK, authoritative
value, persisted value and revision all agree. That historical fixture remains
unchanged for its paired timing/financial comparison; real source identity and
manual-edit preservation must be established through the genuine source-import
path, not by treating the artificial IDs as production data.

Real batch-history regression also exposed a readiness error: a duplicate
financial job cancelled by the transaction's legitimate job coalescer was
misclassified as failed work. The reader now follows the same retained-job
identity checks as the worker. Five real HTTP/PostgreSQL states pass: queued and
running retained work remain typed pending and then publish successfully; an
actual cancellation request, dead retained job or cross-operation forged link
remains unavailable without repeated GETs creating work.

Terminal requested-project preparation failures expose a dedicated typed repair state.
The actual ordinary-editor HTTP/SSE/Qt toolbar path passes both failed and
cancelled preparation cases: the grid stays read-only until explicit recalculation
publishes the financial result and a new requested packet; another independent
provider returns the same complete hash. Session/scope/generation/event changes
invalidate the toolbar's one-use retry capability. Upstream failures and generic
unavailable responses do not grant it. This real path also caught the adapter
sending an array inside the server's string-only `scope` field, causing HTTP 422.
The project list now uses the existing top-level request field. The two complete
recovery scenarios passed in 20.53 seconds, with 42 focused Qt/job-response checks
and three actual request-model checks; these test durations are not user latency.

## Full source-import path

A frozen `e3aed90f` run used the real `SourceImportRequest` service to create
30,000 source rows and 40,000 natural leaves, then manually edited a recognized
code and refreshed 1,000 other sources. All 438 projects remained in calculation;
the existing display flag selected 108 actual Cost Summary rows. Both summary
providers and both requested-project packet providers agreed. Raw source values,
manual row identity, OCC and history survived the refresh exactly, and the total
amount increased by exactly 1,000. This fixture produced 1,314 financial facts;
it is distinct from the multi-code budget fixture above.

The initial import observed 475.990 seconds to financial readiness, including
406.189 seconds in vendor resolution. Another focused test overlapped part of
that initial run, so those timings are not qualified as an exclusive benchmark.
A live observation found a long-running source/leaf SELECT without a wait event,
but did not retain enough SQL identity to attribute it to a specific helper.

The subsequent refresh ran exclusively: service acknowledgment took 5.230
seconds, financial readiness arrived at 38.332 seconds from entry, and both
actual summary readers finished by 40.299 seconds. Its jobs took 0.333 seconds
for fingerprinting, 0.933 for splitting, 2.614 for vendor resolution, 13.102
for supplier rollups and 15.959 for financial publication. Requested-project
persistence took another 1.871 seconds. These measurements exclude acquisition,
upload, HTTP and desktop rendering. The remaining source-read, supplier and
financial bottlenecks require further work; earlier financial-only measurements
do not establish an acceptable complete import terminal.

The `a1702e9f` source writer pipelines its unchanged UPSERT in batches of at most 100
rows, preserving all 34 parameter expressions and the original transaction,
normalization, audit and manifest rules. Real 251-row tests verify three batches,
duplicate-key ordering, replay, stable source identities and complete rollback
when storage rejects the second batch.
The broader source regression also caught an unchanged import that restores a
supplier being incorrectly required to create a new FLOW output. That repair
now reuses existing FLOW only under the organization guard, with no same-operation
FLOW prerequisite and complete, batch-current source/leaf coverage. The real
cross-source case retains all source and leaf fields while running only vendor,
supplier and financial jobs. Missing, extra or stale leaves and genuine missing
FLOW prerequisites still fail before publication.

An exclusive, instrumented run at `a1702e9f` subsequently completed this same
real source path. Initial import reached financial readiness in **469.346 seconds**
and two actual 108-row summaries in **471.474 seconds**. The 1,000-row refresh
reached those terminals in **39.545** and **41.584 seconds**. All source counts,
amounts, manual identities/OCC/history, financial readiness and two independent
requested-packet readers passed; the performance result remains unacceptable.
Unlike the earlier initial run, this run had no overlapping tests or benchmarks.

The observed initial bottlenecks were:

| Actual stage | Measured work | Consequence |
| --- | --- | --- |
| Source acknowledgment, 11.515 s | 30,000 UPSERTs in 300 `executemany` calls: 6.956 s; two audit writes: 1.710 s | The organization gate remained held for 11.410 s |
| Vendor resolution, 410.879 s | `supplement_refresh_suppliers`' exact source/leaf/manual-exclusion payee SELECT: **395.038 s**; projected-source read: 0.559 s | Its organization gate remained held for 410.859 s |
| Supplier rollup, 13.295 s | Canonical read: 1.285 s; Python grouping: 0.217 s; 41,779 rows inserted in 418 batches: **9.010 s** | Grouping is a small part of this stage; the gate remained held for 13.170 s |

Stage and nested query timings are not additive. Source, vendor and supplier
insert observations showed substantial client-process CPU inside `executemany`.
The loaded driver was psycopg 3.2.3 with the binary implementation and libpq 17;
this was not a missing binary-driver fallback. The observer recorded SQL shapes,
counts and actual transaction completion without inserting diagnostic SQL into
the measured path. It did not separately capture the import's authoritative
source-hash CPU time. A previous isolated query probe ran the payee SELECT quickly
after other reads and automatic statistics maintenance, so it does not establish
the execution plan of this slow initial statement.

The `26fe2b15` candidate selects eligible leaves before joining payee sources and uses
one parameterized multi-row INSERT per bounded batch for the measured write
paths. All values remain bound parameters; conflict resolution, transaction
ownership, audit, source identity and cancellation checkpoints remain with their
existing callers.

The candidate passed 68 focused checks (37 real PostgreSQL, 31 pure), including
the complete 251-row source/job/two-reader path, unchanged-refresh supplier
restoration, exact old/new payee selection, source and financial later-batch
rollback, complete dependency-version fences, independent proof validation and
bounded prepared capacity. Compilation and focused lint checks passed.

Its exclusive full-source run reached financial readiness in **316.645 seconds**
and two 108-row summaries in **319.080 seconds**. The exact payee SELECT still
took **254.652 seconds**: materializing eligible leaves did not resolve the
minute-scale query. Vendor and supplier INSERT time did improve to 2.637 and
2.928 seconds respectively. Source acknowledgment remained 11.087 seconds;
the actual source content hash took 0.756 seconds. The 1,000-row refresh reached
financial readiness in 30.435 seconds and both summaries in 32.406 seconds.
All complete financial hashes matched `a1702e9f`, and raw/manual/OCC/history and
two-reader checks passed. This remains a performance failure.

In the separate 438-project/20,254-budget-entry fixture, initial financial
publication took 14.707 seconds and produced zero project packets. One requested
packet took 1.562 seconds. An independent API-service edit during final financial
publication still needed **3.695 seconds**, including 2.926 seconds waiting for
the dependency gate. The financial transaction held that gate for 3.612 seconds.
Three serial edits during unlocked preparation returned in 0.902/0.611/0.632
seconds; stale preparation rolled back and the finite queue drain converged
across two readers. These service measurements exclude HTTP, WAN and Qt latency.

### Supplier query plan and controlled statistics

The first actual-helper diagnostic found the source table had already been
automatically analyzed: the same query completed in 0.347 seconds. Earlier
isolated fast probes also overlapped automatic analysis. Neither fast result
explains the slow statement's execution plan.

A separate controlled experiment retained the real 30,000-source/40,000-leaf
fixture, runtime role, RLS and bound parameters. Only the disposable test tables
had automatic analysis disabled; their owner subsequently analyzed the leaf
table and then the source table. No production setting changed. With source
statistics absent, the original plan estimated one source row, scanned by
`source_key` alone and put `record_key` in a join filter against a repeatedly
scanned leaf CTE. This can pair 30,000 sources with 40,000 leaves. The candidate
uses a correlated `LATERAL ... LIMIT 1` lookup through the existing unique
`(source_key, record_key)` identity, bounding each leaf's source lookup.

| Statistics state | Original default query | Candidate default query |
| --- | --- | --- |
| Neither table analyzed | Timed out after 60.007 s | 0.340 s |
| Only leaf table analyzed | Timed out after 60.008 s | 0.297 s |
| Both tables analyzed | 0.143 s | 0.328 s |

All three cells returned the same 1,778 complete typed rows and hash. For the
two timeouts, unchanged original SQL with nested loops disabled supplied the
explicitly diagnostic semantic oracle; default planner settings were restored
before running the candidate. This establishes the query-plan failure and
candidate equivalence, not a new complete-import timing. The candidate's full
source path, final publication-lock improvement, final product gate and
production rollout still require qualification.

The retained PostgreSQL regression creates 30,000 sources and 40,000 leaves
before source statistics exist, then calls the real restricted-role supplier
helper with a five-second statement bound. The prior SQL failed with a real
timeout at 5.002 seconds; the candidate SELECT completed in 0.245 seconds and
created the expected supplier and audit without changing source/leaf counts.
All nine supplier tests and three neighboring source-import tests passed,
including the existing full-row differential/manual/source-scope cases.

A separate complete-vector microbenchmark checked 60,877 dependency keys in
sparse and dense revision tables. Pre-encoding one JSON object reduced four
validation calls, including encoding, from 1.088 to 0.835 seconds (sparse) and
1.857 to 1.319 seconds (dense). Replacing acquisition's two full-vector reads
with two independent boolean checks was slower. All key/change/zero/missing,
large-integer and malformed-guard cases agreed. These warm temporary-table
results do not establish a final-lock improvement; acquisition remains unchanged.

## Normal source-import verification after the cold-query repair

The exclusive `5a5689ca` run used the normal `SourceImportRequest` pipeline on
Python 3.13.15 / PostgreSQL 15.8 / JIT off: 438 projects, 30,000 source records,
40,000 eligible leaves (50,000 physical projection rows), 1,778 suppliers,
833 contracts and 278 cost codes. It used no diagnostic EXPLAIN, ANALYZE or
table statistics controls. The source and loaded-module hashes are bound in
`5a5689ca-observed-real-source-438-30000-40000.binding.json`; the observations,
upstream profile and terminal receipt share that prefix in the task's external
evidence directory. This fixture has 1,314 financial facts and is distinct from
the separate 20,254-budget-entry publication/concurrent-edit fixture.

| Real user-service path | Initial 30,000-row import | Update of 1,000 records |
| --- | ---: | ---: |
| Source acknowledgment | 13.846 s | 6.210 s |
| Entry to financial readiness | 66.024 s | 33.429 s |
| Entry to two complete 108-project summaries | 68.088 s | 35.753 s |
| Requested-project packet persistence | 2.052 s | 1.908 s |
| Complete audited terminal | 73.908 s | 41.560 s |

The supplier-recognition job fell from 265.156 to 9.167 seconds. Its payee
SELECT fell from 254.652 to 0.382 seconds; the whole supplement helper took
0.411 seconds. Source acknowledgment regressed from the prior run's 11.087
seconds to 13.846 seconds, and update readiness from 30.435 to 33.429 seconds;
the query repair does not justify hiding that variation. Initial and updated
complete financial and summary hashes match the earlier run. A real manual
cost-code edit, original source fields, optimistic revisions, history and two
independent readers remain correct. The updated amount is 31,000, exactly 1,000
above the initial total; the project and source/leaf counts remain unchanged.

The upstream profile identifies further measured work. Initial source writes
use 300 real multi-row INSERTs for 30,000 rows, taking 7.626 seconds. Two audit
writes take 2.128 seconds in total; full source SELECT/fetch takes 1.077 seconds,
and content hashing takes 0.934 seconds. Fingerprinting already uses UNNEST:
its 300 data INSERTs take 0.707 seconds within a 5.289-second job. Split
projection already uses COPY, but its final update of every newly written
row's output revision takes 4.244 seconds within a 13.401-second job. The
observer does not separately time COPY itself. Nested intervals are not
additive, and asynchronous CPU intervals can include other running tasks.

These measurements prioritize source persistence and the redundant leaf
revision update. The 66.024-second initial result still fails the 60-second
criterion; a separate final-financial-publication edit remains measured at
3.695 seconds. None of these local results establish production, WAN or GUI
latency, and the production service remains unchanged.

The next FLOW change reserves its existing transactional revision before COPY
only when a validated local global guard already excludes other publishers.
COPY then writes the final revision directly. Project-scoped work still prepares
with revision zero and acquires the shared publication counter at the end, so
unrelated projects can prepare concurrently. Empty scopes, the final complete
input validation and atomic output publication remain unchanged. Eight real
PostgreSQL checks pass, including real COPY commit, cancellation and error
rollback, independent readers seeing the old complete generation before commit,
and scoped/global lock ordering. Another 32 focused pure checks pass. Its
whole-import performance effect has not yet been measured.

The cancellation monitor also stops replaying every missed 50-ms observation
after a delayed query or event-loop stall. Its normal polling interval, durable
lease SQL and failure propagation are unchanged. A delayed-observation
regression fails on the old scheduling with five immediate observations and
passes with at most two; all nine existing monitor/progress tests pass,
including the real-asyncio cancellation timing budget. That budget test uses
fake database controls and is not a PostgreSQL latency measurement. No overall
performance improvement is attributed to this scheduling change yet.

An external three-way comparison then kept the complete source-import method
and changed only its writer dispatch. For 30,000 records, original 100-row
VALUES batches acknowledged in 13.867 seconds; 1,000-row VALUES batches were
slower at 14.998 seconds. COPY into a connection-private temporary table followed
by the original INSERT/ON CONFLICT acknowledged in 7.900 seconds. Its table
creation, transmission and final INSERT took 0.046, 0.572 and 1.735 seconds.
Source RLS remained enabled and applied to the final destination INSERT;
COPY did not bypass it by writing directly to the source table.

All stored source fields and types matched across these alternatives. The
1,251-row semantic lane also verified normalized duplicate handling, replay,
a later NOT NULL failure, interruption during COPY, rollback of all ten import
tables and successful retry. The prototype collected all normalized parameters,
adding a 9.6 MB parameter-container allocation at 30,000 rows; that is not the
implementation selected for the unbounded request list. The product change
streams the original 34-parameter normalization iterator for at least 1,000
changed rows, yields every 100 rows and retains the original VALUES path for
smaller changes. Its actual full-import result must be measured separately.

The actual streaming implementation passes nine pure contracts and eleven
real PostgreSQL checks. Both 1,251- and 30,000-record cases compare every stored
column, nested JSON and Python value type against the unchanged VALUES writer
inside a rolled-back savepoint. A later destination constraint failure, an
exception during COPY and real task cancellation each preserve all ten import
tables; the single-slot connection pool is reusable and its temporary table is
gone. Retry, idempotent replay, unchanged imports, the original 251-row path,
scoped refresh, interleaved source/projection work and independent readers pass.
The larger contract test's 144-second call is repeated full-state verification,
not an import acknowledgment or performance result.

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

Calculation eligibility and demand-based packet preparation are separate gates:
an enabled but unopened project updates affected financial values without
automatically producing a detail packet. A detail request for an enabled
project may prepare one current packet shared by readers of the same target.
The disabled-project lifecycle remains a proposal; the financial-first,
requested-project packet path is already implemented behind deferred mode.

Implementing that lifecycle would require coordinated changes to publication,
directory invalidation, bootstrap readiness, zero-project handling, and the
project/type/owner scopes shown in analysis. Raw imported records and project
recognition candidates must remain complete; excluding a project from heavy
calculation is not authority to delete its source or misassign its records.

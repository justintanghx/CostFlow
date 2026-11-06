# Cloud publication and client assembly

Status: implementation under qualification, 2026-09-09. The financial-first
path is opt-in and has real PostgreSQL and initial representative timing evidence.
A concurrent edit in the initial implementation waited 8.910 seconds for its
global publication lock and 1.643 seconds during one project's materialization.
Two-phase preparation now passes real PostgreSQL/API/Qt consistency and race
checks, but a representative budget fixture at `26fe2b15` still shows 3.695 seconds
of independent API-service edit delay during final financial publication.
An exclusive real source-import run also found a single supplier-supplement
SELECT taking 254.652 seconds while its job held the organization gate. A
controlled diagnosis traced this to a source/leaf join that repeatedly scans
the leaf set when source statistics are absent. A lookup using the existing
unique record identity completed in about 0.3 seconds in all three tested
statistics states with identical results. The subsequent normal import at
`5a5689ca`, without diagnostic planner or statistics settings, reduced that
SELECT to 0.382 seconds and initial financial readiness from 316.645 to 66.024
seconds. Updating 1,000 source records reached financial readiness in 33.429
seconds. Complete financial hashes, manual edits and two readers agree with
the earlier implementation; all 438 projects still calculate. Initial readiness
already has zero project packets: only the subsequently requested P1 is
materialized. The saving from demand-based packets is already included in
66.024 seconds. A later run exposed a second cold query: source-input coverage
took 226.346 seconds and regressed initial readiness to 278.754 seconds.
Record-correlated coverage lookups reduced that query to 2.898 seconds in the
normal `42661f6d` run. Financial readiness is now 52.966 seconds and two summaries
55.171 seconds; a 1,000-source update reaches readiness in 29.877 seconds. All
438 projects, complete financial hashes, manual inputs and independent readers
remain covered. Final lock optimization, the final product gate and production
rollout are incomplete. Broader catalog
separation and browser assembly below remain design proposals. Measured repairs
are recorded in [CLOUD_PERFORMANCE_232.md](CLOUD_PERFORMANCE_232.md).

The normal source-refresh benchmark resubmits all 30,000 source rows, with
1,000 changes distributed across all 438 projects. Its latest two-summary
terminal is 31.799 seconds. Describing it simply as a "1,000-row update" omits
both the request size and dependency scope. It does not measure a single-project
edit or the time until the desktop can accept the next input.

## Finding

The measured 1.4–1.9 seconds is financial-rollup preparation in an initial light
budget fixture, not the complete source-import computation. Recognition, persistence,
input verification, publication and delivery are additional work. The shipping
representative publication took 389.437 seconds, largely in repeated per-project
queries, object processing, hashing/compression and JSONB persistence.

The fixture has 97 budget versions with one recognition row each. A subsequent
production read-only count found 97 current versions containing 20,254 recognition
entries (20,247 with a cost code) and 19,242,238 bytes of budget snapshots. Thus
the 1.4–1.9-second stage is not a measured production financial-computation time.
One bounded production read-only run of the shipping P1 core subsequently took
5.820 seconds for all 438 projects: budget allocation used 0.987 seconds, the
per-project financial formula used 1.083 seconds, and the canonical FLOW SQL
execute used 2.713 seconds. This seven-SELECT core produced 10,762 cost-code
fact rows. It excludes outer rollup preparation, completeness verification,
ledger refresh, persistence, packet publication and client delivery; it is not
a measured early-summary terminal. No production data or setting was changed.

Moving display preparation to desktop and browser clients is appropriate, but
the useful change is to stop eagerly producing complete presentation inputs for
every project after a shared change. Sending the entire current workload to
every client would multiply memory and CPU costs.

Shipping 2.3.2 already assembles five single-project views on the desktop:
cost code, fee category, supplier, summary detail and payment. Its
`PROJECT_FACT_VIEW_KEYS` path in `costflow/services/cloud_runtime.py` downloads
verified project facts and calls the existing local materializers. Those
already-local operations must not be counted as a new saving.

The shipping default global Cost Summary follows a different path. Its provider reads
the latest complete financial rollup, but `require_runtime_project_inputs`
first expands the organization scope to every active project and calls
`read_project_generations`. All projects must have ready facts and no matching
pending work. The publication transaction also commits the financial output
only after every fact package has been prepared and stored. Both couplings must
change before an early financial result can reach the home page.

## Implemented qualification path

`BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1` binds newly queued financial
jobs to the new path. The default remains `eager`; existing queued jobs retain
their mode. Migration 059 adds nullable input seals to immutable financial
snapshot rows. It does not rewrite existing amounts or declare old rows sealed.

The deployment entry now has a fixed `financial-input-seals-059` candidate
profile for the signed 2.3.2 path. It verifies the image's exact SQL member,
the complete predecessor ledger, the nullable seal structure and existing
permissions; same-hash retries retain structural verification. The expected
old 2.3.2 version is independently checked against its actual package and
readiness. The default deployment catalog stays 045–058. Focused checks and an
isolated real 46-entry predecessor-ledger upgrade now pass, including an injected
pre-COMMIT failure, complete rollback, successful apply and same-hash retry.
Actual old-image and candidate processes also passed the forward/recovery/forward
sequence while retaining an accepted project-profile edit and all business inputs.
Before the old worker resumed, the candidate settled pending materialization and
regenerated complete eager packets for every active project. This is a verified
operator sequence; immutable candidate-image and full deployment qualification
remain separate. See the linked performance report for scope and evidence.

The financial transaction checks source coverage, ledger comparisons and the
complete dependency scope, then publishes financial values and an input proof.
Summary readiness checks those seals and unresolved jobs, without requiring
project fact packets. A requested project's fact job is admitted once per
organization/project/input hash/financial-value revision/schema target. Changes
to another project's financial output do not by themselves invalidate that
target. The worker rechecks the target under the actual dependency locks and
either publishes one complete packet or records an explicit superseded result.
Failed/cancelled work and unsealed inputs cannot appear as a successful result.

The follow-up implementation reads and prepares financial values or a requested
packet in a read-only repeatable-read transaction without business advisory
locks. Packet binding, hashing and compression also finish there. It ends that
transaction before acquiring the existing dependency locks in a fresh transaction.
The final transaction compares the complete captured input-version vector before
its own version increments, rechecks scope, financial baseline and prerequisites,
then publishes atomically. A changed input returns only the still-owned live
attempt to its queue; it neither publishes stale work nor spends a failure retry.
The required final reads and writes still take time under those locks, so both
preparation-time and publication-time concurrent edit latency need measurement.

The existing `project_facts.v1` wire contract and desktop view assemblers are
preserved. Cold preparation uses the existing typed `runtime_transfer_pending`
response. API reads retain authorization before admission; financial values,
custom cells and OCC descriptors are read in one repeatable-read snapshot.
Physical FLOW cursors use the actual FLOW publication generation.

The first real PostgreSQL tests show: two projects' financial results can be
sealed with zero project heads or packets; two requests for one project produce
one job and one packet; two independent readers obtain equal hashes and all five
views; an unrelated project edit advances the financial snapshot while keeping
the first project's complete packet unchanged. A directory edit supersedes an
older queued target without creating a false head, then produces the updated
requested packet. These small correctness scenarios are not latency evidence
for a complete import, a WAN connection or a browser implementation.

## Public precedents

- Microsoft described client-side estimation and a browser calculation engine
  in its 2020 [Excel for the Web engineering update](https://techcommunity.microsoft.com/blog/excelblog/excel-for-the-web/1522225).
  Local feedback proceeds while changes are synchronized with the server. This
  historical design description is not a current function-coverage guarantee.
- Figma documented multi-minute prototype loading and replaced whole-document
  loading with [subscriptions to needed document subtrees](https://www.figma.com/blog/incremental-frame-loading/).
  A subscription receives its initial snapshot and subsequent changes; unused
  screens are evicted. The transferable principle is bounded, demand-based data.
- Linear's August 2026 [delta-sync read-path report](https://linear.app/now/rebuilding-delta-sync-read-path)
  describes local client databases, ordered change checkpoints, and filtering
  by permissions/subscriptions before fetching large payloads. Its large-scale
  auxiliary index is not justified by CostFlow's workload; the relevant lesson
  is to process and transfer only applicable changes.
- [PostgREST's table API](https://docs.postgrest.org/en/v14/references/api/tables_views.html)
  supports row and column selection and returning the changed representation.
  PostgreSQL access does not inherently require regenerating a whole workspace
  after one edited field.

These are documented examples with different domains, not claims that every
collaboration product uses one algorithm or never experiences latency.

## Proposed ownership

| Concern | Cloud responsibility | Desktop and future web responsibility |
| --- | --- | --- |
| Original data and manual changes | Durable records, audit, identity and deletion semantics | Authorized local cache; pending user input until acknowledged |
| Recognition and financial meaning | Versioned authoritative recognition, allocations, amounts and complete totals | Display verified results; optional clearly pending local previews |
| Permissions and conflicts | Authorize every read and write; validate actual entity and field revisions | Apply server-provided rules; show conflicts without silent overwrite |
| Presentation | Supply compact facts, shared catalogs and their version relationships | Build rows, trees, labels, filters and charts on demand |
| Synchronization | Ordered durable changes, scope filtering and reconnect recovery | Apply each revision once, retain cursor only after validation, repair gaps |

Client caches must be bound to account/permission scope, project, input
generation and interpretation version. Losing a cache is recoverable from the
server; a cache must not become the only durable copy of an acknowledged edit.
Different clients may temporarily be at different revisions, but must produce
the same result for the same verified generation. Monetary rounding, ordering
and null handling need shared fixtures across Python and browser implementations.

## Intended user path

An explicit continuous-edit session is a further proposal, not a currently
implemented draft mode. Existing paste/replace operations already use the
atomic `/mutations/batch` path: permissions, optimistic revisions, audit and
history are transactional, and compatible jobs are coalesced within the batch.
Ordinary separate cell edits still submit separate requests and create their
own jobs. Delaying a dialog refresh does not postpone those writes or jobs.
The existing pending-request store covers an already sent request with an
unknown result; it is not a persistent multi-edit draft store. A future draft
session can reuse the batch endpoint, but must define submit/discard, original
verified revisions, local pending presentation and whole-batch conflict recovery.
Batching reduces repeated computation rounds; it does not remove required
recognition and rollup stages or promise one job for mixed incompatible changes.

Local project calculation is suitable for immediate previews if input snapshot,
rule version, precision and rounding are bound together. Identical code alone
cannot reconcile clients holding different input versions. Server persistence,
conflict checks and final shared financial authority remain separate from a
client preview. No change to ordinary automatic-save semantics is implemented
by this proposal.

1. An edit immediately changes the local draft. The client sends the small typed
   change with its expected revision and idempotency identity.
2. The server validates and commits the change, returns the authoritative changed
   record and revision, and identifies affected dependencies. Saving does not
   wait for unrelated project presentations.
3. Financial publication updates the affected values and a complete summary
   generation. The global summary waits only for its actual dependencies.
4. Clients subscribed to an affected project receive its changes. Unopened
   projects do not require every view to be built before the current page works.
5. Shared cost-code/project/supplier catalogs are separately versioned and
   fetched when changed. A project packet references the appropriate catalog
   generation instead of duplicating it across hundreds of packages.
6. Desktop background workers and browser workers assemble needed views with
   bounded caches and table virtualization. Full-dataset aggregates remain
   authoritative; a partial page is never represented as a complete total.

This is independent of the proposed `whether to calculate` project lifecycle.
An enabled but unopened project can have current financial facts without an
eagerly materialized screen. A disabled project's frozen results require their
own explicitly defined lifecycle, regardless of whether anybody opens it.

## Correctness requirements before implementation

An early financial-ready stage needs a persisted input-generation and
completeness proof. A later project view must not combine financial generation
R with source or recognition generation R+1. Summary readiness must retain
source coverage, financial identity, physical FLOW identity and failure
coverage instead of simply removing the existing guard.

The existing full worker transaction provides rollback, cancellation and atomic
head publication. Splitting that transaction changes those mechanisms and needs
an explicit replay/cancel/stale-generation protocol. Ordinary contention must
not consume the normal three failure attempts and leave a healthy project dead.

Moving the existing exclusive organization gate after comparison/head/counter
writes is invalid: editors acquire the gate first and can then wait for those
rows, creating a lock-order cycle. Retrying an entire hundred-second publication
on every edit would also risk starvation. These shortcuts are not adopted.

Row authority contains substantial repetition, but each record still has its
own entity, allowed actions and field revisions. A server-declared template can
be mechanically expanded. A client cannot infer permissions from a similar
display row or use one row revision for amount, remark, supplier and contract
overrides. Any new encoding must preserve these distinctions and support a
tested old-client transition. Gzip already compresses repeated text, so raw
byte reductions alone do not prove a CPU or network improvement.

A lossless reference-deduplication experiment on the existing 1.18 MB project
packet confirmed that limitation. The complete HTTP gzip envelope fell from
76,293 bytes to 75,638 with whole-row references or 74,391 with field references:
only 0.9% and 2.5%. Server encoding CPU and extra heap allocation increased, and
the complete client-materialization sweep showed no consistent total CPU benefit.
All facts, hashes, permissions, field revisions, five client views and six native
views remained equal. Three interleaved rounds showed warmup drift, so the exact
CPU ratios are exploratory. This encoding is not adopted. The result does not
test or reject avoiding unrequested projects and sharing independently versioned
catalogs; those eliminate work across packets, rather than compressing one packet.

## Required evidence

The 2.3.3 candidate additionally exercises two real Qt windows over loopback
HTTP and the unmodified automatic SSE listener, with separate users/caches,
production PostgreSQL OCC, real source import and worker publication. This
uncovered and repaired the own-SSE-before-ACK retained-read generation race.
The prior manually delivered SSE test did not cover that ordering. Small-fixture
code input/ACK/continuation and amount input/ACK are measured separately from
the final verified project result. Amounts still require their existing
financial revalidation; the narrow pending-input exception remains limited to
recognized code and remarks. Production/WAN and final-release acceptance are
separate from this local integration result.

Compare the complete existing and proposed user paths on the same representative
data and constrained runtime, including a cold client, reconnect, a large
project, repeated same-file imports, and two independent clients. Measure input
feedback, durable acknowledgment, first usable summary, selected-project
freshness, full background completion, browser/desktop memory and worst-case
main-thread blocking separately. Check all financial values, source text,
authority, revisions and cancellation results, not only rendered totals.

No new component or migration should be selected merely because a much larger
product uses it. The first experiment should demonstrate less total preparation
and no global readiness dependency for an unrelated presentation, while keeping
the current database and authoritative business rules.

## First-load publication recovery

An explicit HTTP 503 `runtime_snapshot_pending` or `runtime_transfer_pending`
response keeps the visible view in a publication-wait state. Its read retries
continue with backoff capped at 30 seconds even when the first load has no
verified cached surface. Each callback remains bound to the exact runtime,
authority state, request generation, scope and visible view; navigation,
session changes, shutdown or a successful newer read retire it. Other uncached
failures retain the existing three-retry limit. These retries only read the
authoritative view and never replay an import or enqueue a calculation.

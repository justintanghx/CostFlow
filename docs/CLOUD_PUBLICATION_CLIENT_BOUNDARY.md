# Cloud publication and client assembly

Status: design evaluation, 2026-09-09. This document does not describe an
implemented protocol or authorize a production change. Measured repairs and
their remaining failures are recorded in [CLOUD_PERFORMANCE_232.md](CLOUD_PERFORMANCE_232.md).

## Finding

The measured 1.4–1.9 seconds is financial-rollup preparation in the representative
workload, not the complete source-import computation. Recognition, persistence,
input verification, publication and delivery are additional work. The shipping
representative publication took 389.437 seconds, largely in repeated per-project
queries, object processing, hashing/compression and JSONB persistence.

Moving display preparation to desktop and browser clients is appropriate, but
the useful change is to stop eagerly producing complete presentation inputs for
every project after a shared change. Sending the entire current workload to
every client would multiply memory and CPU costs.

Shipping 2.3.2 already assembles five single-project views on the desktop:
cost code, fee category, supplier, summary detail and payment. Its
`PROJECT_FACT_VIEW_KEYS` path in `costflow/services/cloud_runtime.py` downloads
verified project facts and calls the existing local materializers. Those
already-local operations must not be counted as a new saving.

The default global Cost Summary follows a different path. Its provider reads
the latest complete financial rollup, but `require_runtime_project_inputs`
first expands the organization scope to every active project and calls
`read_project_generations`. All projects must have ready facts and no matching
pending work. The publication transaction also commits the financial output
only after every fact package has been prepared and stored. Both couplings must
change before an early financial result can reach the home page.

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

## Required evidence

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

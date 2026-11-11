# Repeated Workflow loading repair

Source baseline: `7595b9955795b7482e3c84c37f9a5c03fb6f8410`.
This candidate addresses redundant cache reads and synchronous display preparation.
It does not change business calculations, permissions, or transport negotiation.

## Confirmed defects

The snapshot worker first restores a verified last-known preview. Revalidating
an existing view then creates an authority fence. Previously this self-created
fence prevented the same load cycle from reusing its preview. The shipping
non-root protocol also reassembled an already complete cached table through its
pagination fallback. A deterministic test reproduced three complete bucket reads
for one unchanged revisit. Root protocol reproduced two reads.

The runtime now reuses same-generation verified memory for the read-only preview,
carries that candidate only across its own revalidation fence, and avoids
reassembling an already complete immutable store. The online manifest comparison,
session and permission checks, concurrent-event fence, and legacy full-row hash
verification remain in force. A changed revision still loads new data. Offline
preview does not become a current or writable snapshot.

Cached navigation also previously prepared the entire FLOW display synchronously
on the GUI thread when its display could not be reused. The shipping protocol and
a retained write error both reach this path. The existing snapshot worker now
handles needed cache preparation. Every FLOW cached restore, including a reused
display, passes its current-session checks before publication. Pending writes and
their errors must not be cleared to make navigation faster.

The shipping tuple-row display can now reuse the existing retained projection,
bound to the exact validated snapshot, its complete facts, current display
configuration and local filters. A strong snapshot reference prevents object-ID
reuse. Edits, pending writes, errors, query state and authority changes retain
their existing invalidation rules. Only one projection generation is retained.

Changing only local filters reuses the complete canonical base rows and their
isolated display children. It does not reuse a previously filtered source as the
complete table. Changed subsets rebuild group headers, record-deduplicated
amounts, filtered metadata and footer totals. The same generation retains at
most one complete display alongside the current subset. Clearing a filter can
restore its verified headers, totals and metadata without rebuilding all rows;
the exact ordered source identities and unchanged display/authority context
must match. Edits and unknown model changes invalidate this complete display
too. This is display reuse, not renewed permission or an editable cache lease.
Canonical row count, unique IDs and metadata coverage must match; otherwise
preparation falls back to the original conversion. Keeping the complete current
generation before applying filters also avoids a second full child copy on GUI
publication. Raw row data and nested editable display data remain isolated.

Contract candidate binding memoizes normalized cost codes and source keys only
within one conversion, with a 4,096-entry bound per memo. Candidate content still
comes from that conversion's current catalog. Allocation-line candidates skip
the legacy cost-code choice calculation they would otherwise discard. Wire
identities, candidate revisions and money calculations are unchanged.

Pure grouping and split-visibility changes now compare a canonical-base identity
in that same projection. This preserves exact snapshot, scope, version, columns,
language, hidden-column and administrator context, while excluding only the two
presentation flags from base reuse. The full display key still includes both
flags; private display rows, group metadata and totals are prepared for the new
settings. Edits, errors, pending writes, query and authority changes still prevent
reuse. The existing count, unique-ID and metadata fallback checks remain.

Completed cached workers clear their snapshot, preparation and runtime references
and detach from their owner after finishing. Queued cleanup also handles an owner
that has already deleted its Qt child. This prevents repeated navigation from
retaining finished workers and old tables without changing external wait callers.

Both cached preparation entrances check the current account, session, scope,
metadata identity and runtime authority before and after preparation. These
checks retain the existing distinction between organization-wide reads and
project-scoped editing. Invalidation during a failed preparation must retire
the visible worker and request current authority instead of leaving a loading
indicator indefinitely.

## Incident evidence and limits

Read-only observations on 2026-11-04, UTC:

| Time | Observation |
| --- | --- |
| 15:26:18, 15:26:48 | Organization FLOW manifest requests ended with nginx 499 and zero body bytes; the client recorded a response-header timeout. |
| 15:27:16 | A later manifest completed, 605 bytes. |
| 15:27:18–15:28:00 | Snapshot response began and nginx completed sending 16,222,538 bytes. |
| 15:28:57 | FLOW preferences response completed. The preceding interval also includes client receive/decoding/verification work; existing logs do not separate each component. |
| 15:30:46 | Local cache activated ready revision `flow:215:4002`, sequence 4002, 50,223 rows. Its 256 buckets occupy 49,197,424 bytes. |
| 15:42:18, 15:42:45 | Python-only live samples showed an SSE listener and the GUI thread, without a snapshot worker. GUI samples were in cell flags and the native event loop; this does not identify the native caller. |

These observations do not establish that SQL consumed ten minutes, nor that the
whole incident was a download. Cache activation alone does not establish that
the interface finished painting. The residual native UI stall needs installed
client qualification; no native accessibility cause has been proven.

The shipping factory enables bundle/profile encoding but leaves root and bucket
row protocol flags disabled. Root-only benchmark results therefore cannot be
claimed for the shipping configuration. The server already uses its independent
manifest cache; evicting a payload alone does not force manifest reconstruction.

## Verification

- Runtime regression: `tests/test_flow_revisit_snapshot_cache.py` covers both
  protocols, warm revisit, a new runtime using the disk cache, changed revisions,
  event/session/permission changes, offline reads, and independent clients.
- GUI regression: `tests/test_flow_revisit_gui.py` exercises real cached
  navigation, filter-only reuse, display isolation, worker/publication authority,
  completed-worker lifetime and owner-close ordering.
- Existing independent-window and close tests wait for the asynchronous cached
  snapshot to become ready before submitting edits. Their original edit, session,
  close and transport assertions remain in place.
- Optional full GUI navigation measurement:
  `COSTFLOW_MEASURE_FLOW_REOPEN=1` selects 40,003 synthetic rows in
  `test_revisiting_loaded_view_is_local_and_does_not_download_again[legacy]`.
  It exercises the shipping tuple path with real Qt navigation and a fake runtime;
  it does not measure production HTTP transfer or installed-client acceptance.
- Optional runtime measurement:
  `COSTFLOW_MEASURE_FLOW_REVISIT_CACHE=1` selects 50,000 synthetic rows without
  increasing the ordinary regression size.
- The measured shipping-protocol 50,000-row warm recheck took 5.52 seconds with
  zero full disk-bucket reads. This includes retained integrity checks, excludes
  GUI painting, and is a local synthetic measurement, not a production SLA.

The 37 focused runtime checks and an independent six-scenario review passed.
GUI and real-runtime authorization regressions passed 30 checks; existing
related worker, read-recovery and cached-navigation checks passed 35 with one
skip. These include preservation of active and queued edits, preparation-thread
identity, session changes and invalidation combined with display failure.

Further focused checks cover complete private-child retention across a filtered
revisit, nonzero grouped amounts and record deduplication, raw/display alias
isolation, and owner destruction before queued worker cleanup. The large
synthetic shipping-path diagnostic measured 519ms for an unchanged revisit,
718ms for an established filtered revisit and 4,158ms after changing filters. Those stages
performed no new snapshot reads or raw-row conversion. They are measurements
under the current development-machine load, not installed-client qualification.

The large run exhausted the asynchronous completion wait after a deliberate cell
patch invalidated the display cache and after changing grouping. Bounded further
observation reached both business terminals, at 20.51s and 17.55s respectively;
all original value, grouping, snapshot-read and session-invalidation assertions
ran successfully. The final test still fails on the two original readiness
results. Diagnostic observation does not turn that failure into a passing
performance result. The baseline performed this rebuild inside
the synchronous navigation call and had no three-second timing assertion there.
The current helper's event processing can itself cross its deadline, so even a
true readiness result is not a strict wall-clock latency bound.

The existing data-path plan sets tighter targets (memory FLOW reopen at most
300ms, local filter P95 at most 200ms). This work does not claim those targets are
met. In particular, one filter measurement is not a P95 measurement, and no local
synthetic run substitutes for the plan's real-session and network conditions.

The retained full product Gate and installed-client/release acceptance are
recorded separately in the task handoff. Do not treat focused results as a
completed release or proof that the entire observed ten-minute wait has been
eliminated.

A follow-up shipping-path synthetic measurement verified zero raw conversions
when changing grouping: total completion was4.62s instead of the preceding17.55s
measurement. The remaining cost is display construction; the original readiness
assertion still fails. A deliberate cell-patch rebuild remains17.51s and also
fails the initial readiness check. All later original business assertions pass.
The new six presentation/protocol cases first reproduced the raw reconversion;
the repaired GUI/authority suite passed80 cases. Twelve final presentation cases
also verify nonzero deduplicated totals, group counts, metadata, no new snapshot
reads and edit invalidation. These results do not qualify the overall performance
targets or an installed client.

## Full rebuild follow-up

FLOW conversion now prepares schema-dependent alias routes once per Grid rather
than testing absent alias columns for every row. The bounded plans retain the
column layout and overlay field/deletion shape, never field values or authority.
The resolver supplies the exact source overrides directly to `FlowDisplayCells`,
including nonreflexive values, while the ordinary display-value API retains its
previous behavior. Compatibility dictionaries use the existing immutable column
packing and lazy display classes, so copying display rows can share verified
facts while edits remain private. Unknown layouts retain the ordinary resolver.
The 256-layout bounds, scope/version checks and edit invalidation remain intact.

The deferred worker cleanup checks the canonical worker type independently of
an instrumented constructor factory. Financial failure coverage changes the
working selection before injecting a footer failure: an unchanged selection can
legitimately reuse its verified footer. Failure visibility, snapshot preservation
and recovery assertions remain enforced.

A read-only replay used the previously identified 50,223-row encrypted local
cache scope. Existing DPAPI decoding and bucket/order validation ran in memory;
the live SQLite connection was read-only and closed before preparation. No
business values were exported. All actual source values were already immutable
columns, so eager formatting of compatibility dictionaries does not explain that
real dataset. Profiles instead identified repeated alias resolution, candidate
binding and display-row copying. The candidate matched all 50,223 reference
display-value maps and exact alias overrides, all grouped headers/totals and
private-overlay isolation. This is an offline all-column Chinese, non-admin
reference context, not authenticated installed-client acceptance.

Two prior ABBA replays showed lower raw-conversion times. The final exact-source
replay was noisy: baseline raw conversion was 19.12/18.41s and candidate was
16.09/19.90s; display preparation was 6.57/6.98s and 6.59/8.16s respectively.
These samples do not establish a stable latency improvement or a display-copy
gain. A separate generic-copy optimization was rejected after its real-data
comparison failed to establish a benefit; the original copy semantics remain.

The final 40,003-row synthetic shipping-path measurement completed an unchanged
revisit in 891ms, existing filtered revisits in 756/148ms, and a changed-filter
revisit in 6.18s. A deliberate cell-patch invalidation still required a complete
rebuild, completing in 14.19s versus the preceding 17.51s measurement. Changing
grouping completed in 4.33s with zero raw conversions. Both rebuild/grouping
stages exceeded the original initial readiness check, so the test remains RED.
All later original value, grouping, snapshot-read and invalidation assertions
passed. No readiness threshold was raised. These observations leave both the
performance budgets and the original installed-client stall unqualified.

The next converter follow-up extends the same bounded schema plan with column
positions. Exact immutable-column/overlay types can read current values directly
without repeating membership and layout lookups for every visible cell. Plans
still contain no values and account for overlay overrides and deleted fields;
custom subclasses and unknown layouts use the ordinary mapping path. Link
normalization also reuses at most 4,096 exact string inputs within one conversion.
Non-string inputs, rejected URLs and the existing normalization rules retain
their behavior. Both caches end with that preparation; version and edit
invalidation remain unchanged.

An exact-reference ABBA comparison against the preceding candidate again matched
all 50,223 actual value maps and alias overrides, persisted-link results, group
headers/totals and private overlays. Raw conversion was 14.07/10.98s for the
reference and 10.05/9.60s for the candidate. Display construction was unchanged
and varied from 3.86 to 5.45s; these measurements do not establish a copy-speed
gain or an installed-client SLA. The latest 40,003-row synthetic run measured
578ms for an unchanged revisit, 438/109ms for established filtered revisits,
4.98s for a changed filter, 6.90s after deliberate cell-patch invalidation and
2.59s for grouping. The edit stage still failed the original initial readiness
check; grouping passed it in this sample. All later original business assertions
passed. Its edit preparation comprised 3.27s conversion, 2.87s display creation
and 0.72s publication. These residual costs remain part of the performance gap.

Only directly relevant checks were repeated for this follow-up: 16 conversion,
alias, link/cache-bound and copy cases, plus 12 existing authority/context fences.
The retained product Gate on the preceding commit is recorded separately; its
results cannot qualify this newer source, and no duplicate full Gate was started.

## Bounded row invalidation

A single `dataChanged` repaint previously discarded both the display and the
complete canonical preparation. FLOW now still discards direct display reuse,
but can retain one same-snapshot preparation with at most 256 explicitly affected
canonical row identities. Before use, the existing complete-row, scope, session,
runtime-currentness, metadata and presentation-context checks still apply.
Queued/unconfirmed writes and errors continue to disallow reuse. A snapshot or
canonical-context change, model reset, group-header/unknown change or a larger
batch takes the full reconstruction path.

Affected rows are reconstructed from the verified snapshot on the existing
worker, including cases where the visible model shared a canonical row object.
Their old private display children are discarded. Untouched children from this
same generation can be reused; grouping and monetary summaries are recalculated
from the reconstructed canonical rows. The invalidated display is never shown as
current. This is a same-snapshot repaint optimization; it does not reuse old
facts after a server revision change or preserve unsubmitted private cell values
across navigation. Existing pending-write preservation remains separate.

The two cache/authorization modules passed 105 cases, including ten new cases
covering both protocols, grouped/flat models, nonzero deduplicated totals and
unsafe-change fallbacks. A separate 257-row case passed the 256-row bound. Only
these directly related regressions and the existing navigation case were run;
the broad suite and active full Gate were not restarted.

The unchanged 40,003-row navigation test now passed both original initial
readiness checks: private-cell invalidation completed in 2.907s and grouping in
1.885s. The affected-row conversion handled one row; the preceding 6.902s sample
reconverted all rows. After the test's injected financial failure, other private
children were no longer retained, so the repaired path conservatively copied
them again instead of reviving a failed financial surface. Normal reopen was
365ms, established filtered revisits 338/78ms, and changed filtering 3.185s.
As before, readiness-helper event processing can overrun its deadline; one
passing run is not a latency distribution or proof of every data-path budget.

A separate read-only offline comparison used the same 50,223-row encrypted
cache and a non-authoritative dataclass carrier, never admitted to application
state or displayed in a client. Both the edited canonical and display row were
restored correctly, all grouping totals and metadata matched, and 50,222
untouched display children retained their identity. One row was converted and
one private child copied: preparation took 617ms versus 10.07s for a complete
preparation in that process. Those numbers exclude live authorization and GUI
publication. Installed-client acceptance and full-product qualification remain
separate; this change does not claim that the entire incident is resolved.

## Integrated 2.4.26 candidate and receipt compatibility

The separate performance integration starts at merge `5f07f5cf`: its parents
are performance `a2df4be8` and the fixed release baseline `36f55ef6`. This keeps
the release's budget recovery and release-controller work alongside the idle
receipt, permission-refresh, bounded-search and verified-cache changes. It does
not replace or publish the independent signed `36f55ef6` assets.

The compact receipt client requires the matching server route
`POST /mutations/receipt/compact`. Apply and verify the complete database
migration set, including the persistent receipt and event-scope migrations
047/050/071, before deploying a server that retains both receipt interfaces.
Verify that server with the isolated PostgreSQL/API tests before distributing
the new client. A missing or failing compact endpoint preserves pending work;
the client does not fall back to uploading the original business payload.

Legacy receipts whose original event scope cannot be proven remain pending
for non-administrators. An existing event with the same event sequence may fill
a legacy NULL scope, and explicit organization scope remains valid. A current
row's project cannot replace missing evidence of its previous project. This
conservative 503 response can leave individual old requests unconfirmed; it
does not authorize replay, clear their original input or lock unrelated views.

The normal source-Qt measurement of integrated `5f07f5cf` used the unchanged
50,212-row encrypted cache, loopback authority and no detailed phase probes.
First data paint was 56.42 seconds; filtering plus restoring the complete table
was 0.744 seconds. A preceding instrumented `a2df4be8` sample was 48.77 seconds
and 0.754 seconds respectively. These single runs do not establish a stable
first-paint improvement. The whole-run event-loop budgets still fail. Neither
source-Qt run is frozen-client, real-account or two-computer acceptance.

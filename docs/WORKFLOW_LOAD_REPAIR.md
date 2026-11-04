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
a retained write error both reach this path. A three-row real Qt navigation test
records the actual preparation thread; a separate root-protocol case verifies
the existing immediate reuse path. The existing snapshot worker now handles the
preparation needed for cache restoration. Publication must still belong to the
current navigation generation and authority. Pending writes and their errors
must not be cleared to make navigation faster.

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
  navigation and the worker/publication boundary.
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

The retained full product Gate and installed-client/release acceptance are
recorded separately in the task handoff. Do not treat focused results as a
completed release or proof that the entire observed ten-minute wait has been
eliminated.

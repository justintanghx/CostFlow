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

# Shared source-authoritative budget rules

The user's 2026-10-22 clarification supersedes earlier child-wins budget rules
and the conclusion in the d847 same-grid compatibility checkpoint. Matching an
old function is not evidence that its financial result is correct.

Acquisition channels obtain and normalize values. A qualified manual workbook
and the same API grid use `build_version_payload`, shared row recognition,
`budget_rows_by_project_and_code`, `reconciled_budget_allocation` and the same
financial projection. Channel provenance can differ; source version and manual
baseline held equal must produce equal business identities and amounts.

## Authority and diagnostics

* The version's qualified source summary is the project budget. A detail sum
  cannot replace it, including when the source summary is an explicit zero.
* Each entered parent and child retains its own value, including zero. An Excel
  outline, recognition change or quantity/price cell does not authorize replacing
  a parent or adding its uncoded breakdown a second time.
* Missing parent scopes may have derived displays from the nearest entered
  descendants. `source_present` distinguishes these from entered source values;
  derived scopes do not determine the project summary.
* `allocated_total` retains its legacy wire name but is a diagnostic finest-detail
  check only. Diagnostics retain source locations, parent/detail differences and
  the calculated-minus-source difference. Text and color explain discrepancies;
  no balancing, scaling or allocation occurs.
* For example, source summary 600 with parents 200/320 and children 80/400 keeps
  all five source values. The finest-detail check is 480. It does not turn the
  project into 480, nor cause the parent/child amounts to be summed together.

## Shared readers and persistence

`budget_scope_values` supplies source-preserving per-scope displays to server
facts, desktop subjects, indicators and new report snapshots. Financial facts
v15 separate `source_budget_amount`/`has_source_budget`, per-scope `budget_amount`,
and non-overlapping `own_budget_amount`/`has_own_budget`. The latter uses the
nearest entered scope frontier for additive category/footer contributions, not
as a replacement for the source project total. Payment explicitly carries both
the display and contribution fields. The report reader consumes the frozen
project summary rather than summing overlapping source amounts.

Budget widgets use actual current versions; retired/history rows cannot become
current authority. Source/detail discrepancies, including offsetting parent
differences with a zero project difference, remain warnings. Existing manual
pending/incurred overrides remain separate from source budgets.

Current readers and note refresh reject facts from the former v12 policy. Before
any future deployment, scoped authoritative projections must be rebuilt and
verified under v16; this change executes no production rebuild or migration.
New local report snapshots use schema 7 and can freeze `source_budget_total`.
Historical schema 4/5 snapshots are untouched on read. Pre-v4 compatibility
normalization retains its old calculation and normalizes to schema 5, rather
than applying the new rule to historical evidence.

## Qualification boundary and channel audit

The focused budget tests compare manual XLSX parsing with the complete API grid,
shared normalization, source values, diagnostics, server financial facts,
desktop rows, Payment adapter rows, snapshots and manual pending overlays.
The approved single-project cached source replay additionally verifies equal
manual/API business results and desktop/server source amounts. Its payload and
financial explanation remain only in the approved private shadow directory.

This is not a claim of three-channel real end-to-end acceptance for every
domain. FLOW API normalization wraps the frozen import transformer; browser
exports remain files entering the manual import pipeline. Budget API now wraps
the manual version builder. Contract and name-library API staging still have
channel-specific acquisition/identity adapters; their persisted merge, manual
ownership and financial output need the planned M3/M4 same-source tests. No
unproven business rule in those domains is changed by this budget fix.

Original M2 is still open for original-export/outline/UI value comparison and
the remaining formal budget sheet/version assignments, including SFH per-sheet
project roles. A browser formula observation is not a numeric grid comparison.
This increment enables neither production publication nor nightly scheduling.

## Desktop project directory

The complete, verified Project Info directory supplies the project identity,
display number, name and classification used by budget search and the shared
project navigation. The directory is bound to the current account, organization
and transport epoch; an unavailable directory is distinct from a verified empty
one. The selected snapshot and navigation scope still restrict displayed rows.

Budget versions supply amounts and action descriptors. A directory project
without a version in the current snapshot remains searchable with a blank
amount. Historical budget identities outside the active directory remain
accessible and are marked separately. A directory refresh changes display
labels without rewriting version data, source aliases or manual allocations.

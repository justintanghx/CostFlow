# Project footer rows cannot inherit a trade Cost Code

The reported 63 Irving case was reproduced from its existing current budget
cache in a forced read-only production transaction. The raw source is 375 rows;
row 368 has code 33-80-0000 and amount 11,000. Uncoded rows 369–374 had automatic
recognition for the same communications trade. No manual override marker was
present on those rows. This is a shared importer/recognition defect, not an API
acquisition issue.

## Verified numerical trace

| Source row | Source role/label | Amount incorrectly added to communications |
| --- | --- | ---: |
| 369 | Uncoded trade subtotal | 2,873,756.91 |
| 370 | Indirect Cost | 143,687.85 |
| 371 | Contingency (5%-10%) | 143,687.85 |
| 372 | From Material Team | 764,315.78 |
| 373–374 | Management Fee / Insurance, blank amounts | 0 |

These four positive amounts total **3,925,448.39**. The deployed per-code result
for communications is 11,000 + 3,925,448.39 = **3,936,448.39**. The deployed
allocation reproduces the screenshot's **6,826,655.85** exactly. Removing only
the wrongly inherited tail in memory produces the old algorithm's diagnostic
2,901,207.46; this is still 116,237.29 below the source project total. Thus the
reported excess is exactly 3,925,448.39 − 116,237.29 = **3,809,211.10**.

The remaining source/detail difference is not permission to balance a budget.
The source project total **3,017,444.75**, every entered parent and child, and
all original footer cells remain intact. The d232 source-authority rule applies;
the old diagnostic amount must not become a replacement project budget.

## Shared narrow boundary

`budget_footer_row_roles` qualifies non-detail rows in a terminal project-fee/
reference block after the final ordinary trade and before the selected summary.
Multiple explicit project-fee/reference labels and no ordinary named, quantified
or unlabelled amount-bearing line inside the block are required. Explicit numeric
zero is present, not blank. Construction Contingency/Admin, Contractor Overhead,
Reference and Unclassify Cost from accounting are recognized labels in this
qualified context, including percentage suffixes on fee labels.

A labelled interim Total immediately before that block stops trade inheritance;
it does not stop reading. Explicitly coded fees after it remain financial rows
with their own identities. The final selected summary may have no Total label;
its role must already be qualified outside this classifier, never inferred from
being the first/last Total, row position, bold/color or a largest amount. Source
totals and all fee cells remain unchanged, including inconsistent displayed sums.

An adjacent unlabelled amount can be classified as the trade subtotal only if
it is the **single** row between the final coded row and the fee block, has no
name/quantity/unit/rate, and its nonzero amount agrees with at least two explicit
L1 source summaries. There is no backward scan over unproven amount-only rows.
Unknown structures keep their previous recognition and remain unqualified.
This classifier uses neither amount size, color, sheet title nor row numbers.

Manual/workbook, crawler-workbook and provider grids use the same recognition
function. The current projection also filters stale *automatic* cached footer
recognition, so re-uploading or deleting a budget is unnecessary. Manual
assignments remain explicit; they cannot become inheritance anchors for the
rest of the project footer. Fees without an explicit code are retained in the
source grid/project total, not guessed into the last trade.

Current desktop recognition/merges/groups are derived again using the same
roles. Editing any classification input, including quantity/rate zero or a
manually assigned row's description, refreshes recognition and layout while
preserving the manual assignment. Historical versions remain unchanged.

## Safe existing-data rebuild and release boundary

No source version, audit row or historical record is rewritten by reading or
rebuilding a projection. Financial facts now require schema **v16**, preventing
old contaminated facts from being accepted as current. The integration owner
must forward-port this increment after d232 and the separate level-rule patch,
then rebuild current outputs with existing revision/concurrency guards. A
changed source/manual baseline must abort/requeue a stale rebuild. Rebuilds must
not write corrected recognition back into an old source version automatically.

The candidate pure module was replayed against the same revision-77 cache in a
one-off server process: communications used only row 368 at 11,000, project
total remained 3,017,444.75, source hash and stored manual data were unchanged.
No candidate module was installed and no production writes occurred. Tests use
only the user-provided failing tail and synthetic context; they include actual
manual XLSX/provider parity, current/historical UI behavior, explicit zero,
unproven 500/600 breakdowns and SQLite readback. This does not qualify other
budget versions or complete original API milestone M2.

The four additional user-supplied footer layouts are covered with synthetic
trade context through real XLSX ingestion and the same provider/recognition/
projection path. They are shape regressions, not identification or acceptance of
four real projects. Unlabelled amount-bearing breakdowns below coded fees, even
zero, stay unqualified rather than being silently discarded as project totals.

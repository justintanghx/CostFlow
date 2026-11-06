# Bounded manual budget workbooks

The raw import entry checks a dedicated budget XLSX profile before opening any
workbook or allocating a rectangular grid. Other import families retain their
existing archive limits. This is a local candidate, not deployment acceptance.

The budget profile permits 128 MiB expanded and 128 worksheets, with the existing
100:1 compression bound. It also requires at most 512 members, 8 MiB per member,
100,000 total coordinate rows, 128 columns, 250,000 cells per worksheet and
4,000,000 rectangular cells across the workbook. Duplicate ZIP names, encrypted
members, unsafe member paths, DTD/entities, oversized XML trees/depth and external
package dependencies are rejected. Ordinary inert HTTP(S) hyperlinks remain
allowed. Worksheet dimensions are derived from actual cells and merged ranges;
a false `A1` dimension cannot hide a far-away coordinate.

The reader loads openpyxl metadata in read-only mode and holds one worksheet's
sparse cells/formula cache at a time. It neither repairs nor saves the input and
never executes external formulas, macros, hyperlinks or linked workbooks. Only
selected rich grids survive the worksheet iteration. One parser may run per API
process; competing imports fail promptly instead of queueing an unbounded number
of in-memory workbooks. Inspection checks a 30-second deadline between bounded
members. Scans check 180 seconds between worksheets and every 1,024 formula reads;
each worksheet allows at most 1,000,000 reads and 64 formula-dependency levels.
These are cooperative deadlines and structural allocation bounds, not an OS RSS
limit. Worker count and measured memory remain deployment acceptance concerns.

## Explicit version selection

A workbook with more than eight sheets requires an explicit selection. Each
preview may select at most eight worksheets, 500,000 total grid cells and 24 MiB
of serialized parsed state. JSON size is counted incrementally; it is not built
unbounded before checking the limit. A full offline scan retains diagnostics,
not rich grids, and caps its report at 32 MiB.

The existing `X-CostFlow-Column-Mapping` JSON header can carry the following
budget-specific shape. Coordinates are one-based. The existing 8 KiB header
limit also applies; smaller groups may be required. The generic raw-file client
already serializes this header with ASCII-safe JSON.

```json
{
  "file_sha256": "<64 lowercase hex characters from the exact original file>",
  "sheets": [
    {
      "sheet_name": "Sample project - confirmed version",
      "project_id": "<verified stable project ID>",
      "budget_column": 6,
      "summary_row": 375
    }
  ]
}
```

The selection must match the file hash and request project scope exactly. A
project may occur only once. Before writes, resolved identities must still equal
the selected stable IDs; two versions resolving to one project are rejected
instead of allowing the final worksheet to silently win. No new grant, session
or project resolution fallback is introduced. A changed file requires a new
request identity. Unknown earlier requests are neither cancelled nor replayed.

The desktop budget picker supplies this explicit selection through the existing
raw-import contract after local file, worksheet, project, amount-column and
summary-row review. The selected active project ID is checked exactly, without
name/number resolution, and checked again after project locks are acquired.
Missing/deleted projects, duplicate selected versions or a changed file are
rejected before a budget version is written. Real deployment and acceptance of
the final combined candidate remain separate from isolated checks.

## Headers and monetary authority

Budget recognition examines the first 32 rows and joins an identified Cost Code
header with its immediately following header rows. Cost Estimate, Current Budget
and Total Budget remain separate source columns. Multiple amount candidates
require a choice; sparse Current Budget is not silently zeroed, overlaid on
another column, or chosen because its title sounds newer. All original parent,
child, repeated-code, fee and zero cells remain in the selected source snapshot.

An explicit selected summary is passed to the shared version builder. A largest
amount or a detail sum cannot replace that selected source total. The preview
report counts **budget versions** separately from overlapping source coded rows.
A scan's largest-amount/leaf checks are labelled heuristics and never establish
the formal version, project ownership or qualified project amount. Old/reference/
copy/working title markers are review evidence, not exclusion rules.

The scalar calculator supports percentage postfixes and source ROUNDUP formulas
(away from zero, with omitted digits following the existing zero-digit default). Unsupported syntax,
external/cross-sheet dependencies, source errors and cycles propagate as missing
through dependent totals, so SUM cannot silently produce a partial financial
total. Legitimate all-blank scalar inputs remain blank. Standalone uncoded,
unlabelled comparison checks are retained as non-monetary diagnostics; they
cannot qualify a selected summary or a dependent amount. Uncached array outputs
remain unavailable; the original formula is retained for review.

Any new controlled preview still needs current session, permission, project and
revision checks, source/version/column/summary review, and the normal separate
confirmation. This candidate performs no deployment, upload, server preview,
financial write or publication. The original legacy small single-column import
path remains compatible; it is not a qualification of historical workbook totals.

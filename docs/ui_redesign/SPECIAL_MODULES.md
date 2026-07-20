# Special Business Modules

This document defines labor analysis, contract ledger, worker maintenance,
supplier maintenance and shared right-click actions.

## Labor Analysis

Labor analysis reads source flow text and payee names. It is not a separate
manual timesheet module by default.

### Source Fields

- `flow_transactions.payee`
- `flow_transactions.desc_reason`
- `flow_transactions.desc_details`
- `flow_transactions.sw_cost_code`
- `flow_transactions.amount`
- leaf `SplitRow.project_name`

### Examples to Support

- `Julio Cesar Chavez labor 1-15 Jan 11 days *300+1 day 3h*450`
- `Bin He labor 1-31 Dec 23 days*350(including 2 days missed from last month)`
- `6 days at 715 sunnyvale saratoga rd|3 days at 1250|13 days at 150|0.5 day at 2469|0.5 day at 20115-22`

### Recognition Output

Each parsed atomic labor entry stores:

- Trade.
- Worker name.
- Project token.
- Project ID.
- Date range.
- Days.
- Hours.
- Day rate.
- Hour rate.
- Total labor cost.
- Scope cost code.
- Flow cost code.
- Source request no.
- Confidence.
- Recognition state.

### Recognition Strategy

1. Worker name from `payee`.
2. Worker name from leading text in reason/details.
3. Trade keywords, such as `labor`, `carpenter`, `plumber`.
4. Date pattern recognition.
5. Rate pattern recognition:
   - `days * rate`
   - `day h * rate`
   - `hours * hourly_rate`
6. Project token recognition after `at`.
7. If text describes multiple projects, split into multiple atomic entries.
8. Low-confidence rows enter pending confirmation.

### User Confirmation

Users can correct:

- Worker.
- Trade.
- Project.
- Days/hours.
- Rate.
- Scope cost code.
- Recognition state.

Confirmed edits write audit logs.

## Worker Maintenance

The worker table maintains:

- Worker name.
- Trade.
- Day rate.
- Hour rate.
- Scope cost code.
- Effective date.
- Notes.

The same worker name can appear multiple times with different trades or cost
codes.

Worker maintenance can improve future labor recognition but must not silently
rewrite already confirmed labor entries.

## Contract Ledger

The contract ledger supports manual entry and flexible Excel/CSV import.

### Required Columns

- Contract no.
- Contract name.
- Vendor.
- Contract amount.
- Contract split cost code.
- Contract split amount.
- Payment terms.
- Signed date.
- Remark.

### Extended Columns

- Contract plan no.
- Contract plan name.
- Project ID.
- Project name.
- Contract type.
- Contract status.
- Contract kind.
- Attachment URL.

### Import Rules

- Scan file and detect headers.
- Ask user to confirm column mapping.
- Ask user to confirm project mapping.
- Ask user to confirm vendor mapping.
- Resolve vendor from explicit supplier/vendor/awarded-bidder columns before
  using `Parent items`; `Parent items` is only a fallback when no explicit
  supplier value exists.
- Match contract split cost code to `scope_cost_code`.
- If only `flow_cost_code` is present, ask user to confirm conversion.
- Duplicate contract no prompts update, skip or import as new revision.

## Supplier Maintenance

Supplier maintenance shows:

- Vendor ID.
- Vendor name.
- Raw Lark/Ramp payee names mapped to that vendor.
- Mapping state.
- Flow count.
- Split amount total.
- Last updated by.

Editing a supplier mapping writes the authoritative PostgreSQL
`vendor_mapping`, appends audit/change events and queues the server recognition
and projection jobs. It never updates a local `flow_transactions` business
cache.

## Shared Right-Click Actions

### Translate

Supported selection modes:

- Single cell.
- Drag-selected cells.
- Ctrl-selected cells.

Translation result is cached. It does not overwrite the original value unless
the user explicitly writes it back.

### Download

Supported selection modes:

- Single row.
- Multi-cell selection mapped to involved rows.
- Ctrl-selected rows/cells.

Downloads use source URLs and update `downloads_index` or a future cloud
download log.

### AI Analyze

Supported selection modes:

- Single row.
- Multiple rows.
- Multiple selected cells.

AI input must include trace fields such as `record_key`, source fields and
split row identifiers, not only visible text.

### Modify Details

Manual cells show audit history. Formula cells show formula lineage. Override
cells show both.

## Validation

- Labor parser never silently drops ambiguous text.
- Contract ledger import never writes rows before column/project/vendor mapping
  is confirmed.
- Contract ledger import does not auto-generate recognized split
  project/code/amount detail lines when source project, contract scope or vendor
  is missing; existing user-owned lines are preserved.
- Supplier mapping changes are immediately reflected in supplier view and flow
  details after refresh.
- Right-click actions respect user permissions.

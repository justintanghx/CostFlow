# Formulas and Lineage

This document freezes project-level formulas, split rollups and formula lineage
rules for the redesign.

## Core Inputs

Formula services operate on these normalized inputs:

- `flow_transactions`
- `Record`
- leaf `SplitRow`
- `project_mapping`
- `vendor_mapping`
- `project_master`
- `project_profile`
- `budget_rows`
- `contract_ledger`
- `contract_ledger_lines`
- `project_cost_overrides`
- source filters: `source_key`, `flow_type`, `status`

Parent split rows are display structure only. Amount rollups must use leaf rows.

## Project Assignment

Project assignment priority:

1. User-confirmed `project_mapping`.
2. `flow_transactions.recognized_project_id`.
3. `SplitRow.project_name`.
4. `Record.sw_project_addr`.
5. `Record.desc_project_addr`.
6. Unconfirmed section.

Blank source project text, unmatched tokens and tokens mapped to no Project
master row go to the bottom unconfirmed section.

## Leaf Split Rule

A split row is a leaf if no visible child row points to it as parent. All project
or cost-code amount rollups must use leaf split rows to avoid double counting.

## Cost Summary Formulas

### Budget Amount

`summary_budget_amount = sum(budget_rows.budget_amount where budget_rows.project_id = project_id)`

This is project-level only.

### Area

If `project_area_type = building_area`:

`summary_area = building_area`

If `project_area_type = living_area`:

`summary_area = living_area`

If area is blank or zero, unit metrics are blank and lineage explains the
missing area.

### Budget Unit Metric

`summary_budget_unit_metric = summary_budget_amount / summary_area`

Return blank on zero/blank area.

### Uncontracted Direct Payment Amount

`uncontracted_direct_payment_amount = sum(leaf split_amount where project matches current project and no contract ledger link exists)`

Important:

- Use leaf `split_amount`, not full `flow_amount`.
- A multi-project flow contributes only the split amount for the current project.
- Parent rows do not contribute.

### Signed Contract Amount

`signed_contract_amount = sum(contract_ledger.contract_amount where project matches and contract_status in {signed, closed})`

If a contract has explicit split lines, project/cost-code rollups use
`contract_ledger_lines.split_amount` where appropriate.

### Incurred Cost

`summary_incurred_cost = signed_contract_amount + uncontracted_direct_payment_amount`

### Pending Cost

Default:

`default_pending_cost = max(summary_budget_amount - summary_incurred_cost, 0)`

Displayed value:

`summary_pending_cost = override_pending_cost if present else default_pending_cost`

Lineage must show both the default and override when an override exists.

### Dynamic Cost

`summary_dynamic_cost = summary_incurred_cost + summary_pending_cost`

### Dynamic Unit Metric

`summary_dynamic_unit_metric = summary_dynamic_cost / summary_area`

Return blank on zero/blank area.

### Budget Overrun

`summary_budget_overrun = max(summary_dynamic_cost - summary_budget_amount, 0)`

In the subject hierarchy display, L1 and L2 rows treat a missing budget as zero
for overrun/remaining display when dynamic cost exists. L3 rows keep overrun and
remaining blank because they are leaf detail display rows, not the summary level
used for budget exception review.

### Paid Amount

`summary_paid_amount = sum(leaf split_amount where project matches current project and source filters match)`

The paid amount uses split amount, not full flow amount.

### Paid / Dynamic Ratio

`summary_paid_dynamic_ratio = summary_paid_amount / summary_dynamic_cost`

Return blank on zero/blank dynamic cost.

### Remaining Payment

`summary_remaining_payment = summary_dynamic_cost - summary_paid_amount`

If negative, mark as possible overpayment.

## Project Info Formulas

`main_building_area = main_living_area + main_garage_area`

`adu_building_area = adu_living_area + adu_garage_area`

`building_area = main_building_area + adu_building_area`

`living_area = main_living_area + adu_living_area`

`garage_area = main_garage_area + adu_garage_area`

`porch_balcony_deck_area = main_porch_area + main_balcony_deck_area + adu_porch_area + adu_balcony_deck_area`

`exterior_wall_area = main_exterior_wall_area + adu_exterior_wall_area`

`roof_area = main_roof_area + adu_roof_area`

`show_in_cost_summary` controls only the Cost Summary view: explicit `是` shows
the project, explicit `否` hides it, and blank defaults to `是` when the project
has a cost owner and `否` otherwise.

## Cost Code View

Main grouping is `scope_cost_code`.

Flow detail can show `flow_cost_code`.

If `flow_cost_code` cannot be mapped to `scope_cost_code`, the row goes to an
unmatched cost-code section and must not be silently dropped.

## Contract Planning View

Contract amount / uncontracted payment amount:

- If a row is linked to a contract, show contract amount.
- If not linked, show leaf split amount as uncontracted payment.

Paid amount uses source split rows.

Remaining unpaid:

`remaining_unpaid = contract_amount_or_uncontracted_payment - paid_amount`

## Supplier View

Supplier grouping priority:

1. User-confirmed `vendor_mapping`.
2. `flow_transactions.recognized_vendor_id`.
3. Vendor resolver result from `payee`.
4. Unconfirmed supplier section.

## Fee Category View

Classification priority:

1. Confirmed labor entries -> Labor.
2. Contract-linked signed amounts -> Contract.
3. Scope cost-code rules -> Labor, Material or Other.
4. Unknown -> Other.

## Labor Rollups

Labor parser produces atomic `labor_entries`. Analysis rollups sum:

`labor_total_hours = sum(labor_hours)`

`labor_total_cost = sum(labor_total_cost or labor_days * labor_day_rate or labor_hours * labor_hour_rate)`

Worker name recognition priority:

1. `payee`.
2. leading name in `desc_reason` or `desc_details`.
3. user confirmation.

Conflicts between `payee` and parsed text enter pending confirmation.

## Formula Lineage Requirements

Every formula cell must expose:

- Field key.
- Display label.
- Formula.
- Current value.
- Input values.
- Source filters.
- Included record keys.
- Included split row ids.
- Included budget row ids.
- Included contract ids.
- Included override ids.
- Warnings and missing data.

Manual override fields must expose:

- Default value.
- Override value.
- User.
- Timestamp.
- Reason.
- Audit log entries.

## Conflict and Source Refresh Lineage

If a source refresh changes a cell that a user manually edited:

1. Show local edited value.
2. Show incoming source value.
3. Show source version.
4. Ask whether to keep local, accept source, or create a new version.
5. Write `conflict_log`.

## Validation Examples

- A flow split across three projects contributes only each project's leaf
  `split_amount`.
- Parent L1/L2 rows never contribute to totals when children exist.
- A missing project token remains visible in the unconfirmed section.
- A missing area does not crash metric formulas.
- A manually overridden pending cost still shows the default pending cost in
  lineage.

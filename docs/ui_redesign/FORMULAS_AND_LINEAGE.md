# Formulas and Lineage

This document freezes the **CostFlow 2.2.2 shipping** project-level formulas,
split rollups and formula lineage rules. PostgreSQL is the sole shared-business
authority. Desktop SQLite rows, presenters, caches and fallback calculations
must not supply or repair shared-business formula inputs.

The formula Oracle is composite:

- CostFlow 2.1.27 supplies only project/address, vendor-name and cost-code
  recognition (including normalization, matching, thresholds, methods and
  states).
- The mature CostFlow 2.2.0 P1 path supplies parsing-after-normalization,
  splitting, Decimal allocation/rounding, contract/payment attribution,
  lifecycle and financial formulas.
- Traceable approved 2.2.2 changes apply last, including PostgreSQL authority,
  hidden UUID ownership, Ramp identity v2 and the remaining-payment clamp.

## Core Inputs

Server-side formula jobs operate on authoritative PostgreSQL facts and
projections corresponding to:

- `source_transactions`
- authoritative parent records
- authoritative leaf split rows
- `project_mapping`
- `vendor_mapping`
- `project_master`
- `project_profile`
- `budget_rows`
- `contract_ledger`
- `contract_ledger_lines`
- `project_cost_overrides` (non-financial summary fields and notes only)
- `cost_code_overrides` (active L1/L2 pending locks, retained inactive L3 history and pending notes)
- source filters: `source_key`, `flow_type`, `status`

Parent split rows are display structure only. Amount rollups must use leaf rows.
The client may filter, sort and format a server-verified snapshot; it must not
recompute recognition, split ownership or shared financial projections.

## Project Assignment

Project assignment priority:

1. User-confirmed `project_mapping`.
2. `source_transactions.recognized_project_uid`.
3. Authoritative leaf-split project ownership.
4. Source project/address fields.
5. Unconfirmed section.

Blank source project text, unmatched tokens and tokens mapped to no Project
master row go to the bottom unconfirmed section.

Automatic project/address, vendor and cost-code recognition follows the frozen
2.1.27 recognition profile. Project/vendor numbers remain display-only; stable
UUIDs carry internal ownership.

## Leaf Split Rule

A split row is a leaf if no visible child row points to it as parent. All project
or cost-code amount rollups must use leaf split rows to avoid double counting.

## Cost Summary Formulas

### Budget Amount

For each project/cost-code scope, at most one current workbook budget version
may be selected by the authoritative version contract:

`budget_by_code = sum(current_budget_rows.budget_amount)`

When no current workbook version exists, use active legacy `cloud_budget_rows`;
when neither authority has a row, `budget_by_code` and
`summary_budget_amount` are zero.  A current workbook version always takes
precedence over legacy rows.

Multiple current budget versions are a fail-closed data-integrity error; the
service must not silently select “latest”.

When the one current workbook has an authoritative project total but no
recognized cost-code rows, the total remains project-level authority.  P1
derives the project's pending/dynamic/remaining/overrun/surplus values from
that total and does not fabricate a cost-code allocation.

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

### Paid Amount

`paid_by_code = sum(eligible attributed leaf payment net amount)`

Important:

- Use leaf `split_amount`, not full `flow_amount`.
- A multi-project flow contributes only the split amount for the current project.
- Parent rows do not contribute.
- Refunds retain their sign.
- The common eligibility rule below applies to both a parent and every payment
  child.

### Contract Commitment

`contract_commitment_by_code = sum(eligible signed/closed contract commitment)`

If a contract has explicit split lines, project/cost-code rollups use
`contract_ledger_lines.split_amount` where appropriate.

### Incurred Cost

For a cost code with contract commitment:

`incurred_by_code = max(contract_commitment_by_code, attributed_paid_by_code)`

For a cost code without contract commitment:

`incurred_by_code = attributed_paid_by_code`

`summary_incurred_cost = sum(incurred_by_code)`

This avoids both double-counting commitment plus payments and the obsolete
migration-time “incurred equals paid” cloud-read formula.

### Pending Cost

For each active forecast Cost Code scope `c` (L1 or L2):

`default_pending(c) = max(scope_budget(c) - scope_incurred(c), 0)`

`dynamic(c) = scope_incurred(c) + effective_pending(c)`

Entered source budgets, including zero, remain unchanged at each scope; only
missing scopes derive displays from nearest entered descendants. Incurred facts
roll upward additively. L1/L2 forecast values describe overlapping complete scopes and
must never be added to one another. Project pending is the sum of independent
L1 facts once; the retired project-level pending override is audit history only.

`unincurred` is an organization/project/code-scoped L1/L2 manual lock. Editing L2 propagates only
to unlocked L1; editing L1 locks only L1. A manually edited ancestor is never
changed by a later descendant edit. There is no downward allocation. Clearing
pending persists an explicit numeric-zero lock, which is rendered blank but
keeps `dynamic = incurred + 0` and cannot be overwritten by later child edits.
A locked L1/L2 that differs from its remaining non-zero active direct-child pending
total receives a visible warning without blocking the write; when every direct
child is zero/blank, the warning is suppressed. `unincurred_remark` changes only the note.
L3 pending, overrun and surplus remain null; old L3 locks are retained as history
and never affect current ancestors, project totals or dynamic cost. Its budget
and incurred remain visible, and current L3 dynamic equals incurred. Current
pending writes reject L3. Automatic incurred and dynamic cannot be directly
overridden; the separate `incurred_manual` field retains its own contract.
Fee Category does not receive an allocation of these hierarchical pending
facts. Category headers and details retain only directly classifiable own
budget and own incurred values; pending, dynamic, overrun and surplus remain
blank and are excluded from its footer. No synthetic unallocated category is
created. Cost reports use the same boundary: fee-category tables and pies show
budget versus incurred and label category forecast fields unavailable, while
project totals and Cost Code L1 dynamic sections keep their authoritative
hierarchical calculations.

Duplicate identities, unknown field keys, cross-project rows, non-standard
levels, and non-numeric or non-finite values fail closed. The override receipt
records its revision and `footer_own` amounts rather than asking the desktop to
infer them.
The Cost Code contract-amount cell is deliberately an `X / Y` display value;
its numeric footer comes only from the authoritative `footer_own` fact.
Display-only detail copies are not parsed as currency when such an owner
exists, while malformed unowned numeric values still fail closed.

### Dynamic Cost

`summary_dynamic_cost = summary_incurred_cost + summary_pending_cost`

### Dynamic Unit Metric

`summary_dynamic_unit_metric = summary_dynamic_cost / summary_area`

Return blank on zero/blank area.

### Budget Overrun

`summary_budget_overrun = max(summary_dynamic_cost - summary_budget_amount, 0)`

The corresponding budget surplus/balance is:

`max(summary_budget_amount - summary_dynamic_cost, 0)`

Cost-code, project and higher-level rows must aggregate the same persisted P1
facts. A missing current workbook budget follows the explicit legacy-row/zero
fallback; an ambiguous current budget is never coerced or guessed.

### Remaining Payment

`summary_remaining_payment = max(summary_dynamic_cost - summary_paid_amount, 0)`

Overpayment remains visible in payment/detail lineage but never makes remaining
payment negative.

### Paid / Dynamic Ratio

`summary_paid_dynamic_ratio = summary_paid_amount / summary_dynamic_cost`

Return blank on zero/blank dynamic cost.

### Shared Eligibility / Dynamic-Cost Exclusion

A source parent marked “include in dynamic cost = no” remains queryable. That
parent and all of its payment children are excluded from:

- incurred cost;
- paid amount;
- pending cost;
- dynamic cost;
- remaining payment;
- overrun/surplus; and
- report totals.

Rejected/recalled and `Payment - Project Expense (Soft Cost)` source records
default to “include in dynamic cost = no”, but an explicit user yes/no choice
wins. Every financial projection uses this one effective server-side
eligibility rule.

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

`remaining_unpaid = max(contract_amount_or_uncontracted_payment - paid_amount, 0)`

The project/cost-summary “remaining payment” field separately uses
`max(dynamic_cost - paid_amount, 0)`.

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

Applied Amount follows the mature worker display rule. Match
`recognized_name`, falling back to `worker_name`; within one normalized worker
group, persistent row order shows the amount only on the first trade row.
`_wk_match_key` remains hidden and lets the footer count that amount exactly
once. Distinct worker-name groups and distinct suppliers are never merged by
this display de-duplication. `wk_applied_amount` is derived and read-only.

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

Source refresh/import never overwrites a user-authored overlay. The server:

1. builds a preview against an authoritative base/collection revision;
2. shows source old/new values and every affected manual overlay;
3. blocks confirmation for unresolved one-to-many, many-to-one or duplicate
   ambiguity;
4. revalidates the preview token and locked source/overlay state at confirm;
5. appends PostgreSQL audit/revision evidence.

For Ramp `complete_form`, a missing prior row may be tombstoned only within the
uploaded `form_key` provenance. Its manual overlay remains inactive historical
state and is never physically deleted. A missing row that still has active
manual overlay is fail-closed until an explicit retire-resolution UI contract
is approved; current confirmation must not retire it silently. Amount-only
proportional rebasing is allowed only for an unambiguous one-to-one identity,
non-zero old amount, conserved active manual leaves and explicit preview
confirmation; it uses the 2.2.0 Decimal rounding/residual rule.

## Validation Examples

- A flow split across three projects contributes only each project's leaf
  `split_amount`.
- Direct incurred facts attached to L1/L2 contribute once and roll upward; a
  project/footer total consumes only independent L1 envelopes.
- A missing project token remains visible in the unconfirmed section.
- A missing area does not crash metric formulas.
- A manually overridden pending cost still shows the default pending cost in
  lineage.
- A contract/payment cost code contributes `max(commitment, paid)`, not their
  sum.
- A “dynamic cost = no” parent and its payment children contribute zero to all
  financial summaries while remaining queryable.
- Remaining payment never becomes negative.

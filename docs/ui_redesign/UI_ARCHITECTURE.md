# UI Architecture for the CostFlow Redesign

This document defines screens, buttons, menus, view-specific toolbars, right-click
actions and independent scoped windows for the CostFlow 2.2.2 cloud client.
PostgreSQL is the sole shared-business authority; the UI issues API
mutations/import confirmations and renders revision/hash-verified snapshots.

## Placement Standards

CostFlow must avoid duplicated buttons with different logic.

### Global Menus

Global menus contain actions that affect the whole application or shared data.

The top-level Download action is immediately to the right of AI and directly
opens the download controls and visible-row selection. Tools retains a separate
combination-filter panel action without a duplicate download entry.

- Data Import
  - Import source files: Speed Lark, Payment Lark and Ramp.
  - Ramp requires selection of `other_ramp` or `construction_ramp`; both accept
    complete-form uploads only.
  - Import budget.
  - Import contract ledger.
  - Import Explanation of Scope.
  - Import Master Data.
- Data Export
  - Export current view.
  - Export filtered rows.
  - Export report.
  - Export audit log.
- Cloud Session
  - Login/logout.
  - Connection/revision status.
  - Reconnect and revalidate the current snapshot.
  - Cloud Jobs.
  - Diagnostics.
- System Management
  - Users.
  - Permissions.
  - Report schedules.
  - Field dictionary.
  - Custom column definitions.

### View Toolbars

View toolbars contain actions that only affect the active view.

- Filter current view.
- Sort current view.
- Select grouping dimension.
- Show/hide columns.
- Freeze columns.
- Save personal view.
- Clear current filters.
- Export current view shortcut.

### Right-Click Menus

Right-click menus only contain actions directly related to selected rows or
cells:

- Modify details / formula lineage.
- Download attachments for selected rows.
- AI analyze selected rows.
- Edit mapping where the selected cell supports mapping edits.

## Shared Screen Shell

Every main screen uses the same shell:

1. Global menu/ribbon.
2. Source/version status bar.
3. View switcher.
4. Current view toolbar.
5. Project/source filter chips.
6. Grid.
7. Footer totals and status.

The grid component must receive:

- `view_key`
- field definitions from the shared field dictionary
- rows from the presenter
- permissions for current user and scope
- current filter/sort/group state

It also receives the verified `revision` and snapshot/manifest hash. Within the
same verified revision, view switching, filtering, sorting and presentation
formatting reuse that snapshot without a network manifest request for every
click. At session-ready, reconnect, SSE gap or revision change it must
revalidate online. During a transient read failure, a complete last-known cloud
snapshot for the same authenticated and authorized scope remains visible with a
read-only warning; business edits/import confirmations are disabled. Missing or
invalid cache, identity/integrity failure and explicit session revocation do not
grant fallback authority. Closing during refresh must retain verified cache
bytes so a later authenticated launch can show them while checking freshness.
An edit that cannot enter the typed cloud mutation path ends with a visible
rejection. It must not continue through local undo, `analysis_overrides`,
CostCodeOverrideService, a SQLite business DAO or a sync queue. Legacy
analysis-override helpers remain only as non-shipping migration/development
seams and fail before their first local business access whenever cloud
authority is active.

The login screen displays the installed version and checks updates before
authentication. Unsupported versions show an update path independent of login;
unknown update metadata shows Retry rather than a guessed installer. A detached
view closes independently, preserving the main session and subscriptions. Its
last-known/cache status must not become editable merely by opening a new window.

## Cost Summary View

### Row Groups

The cost summary grid has two sections:

1. Confirmed project rows: all projects from Master Data `Project`.
2. Unconfirmed source rows: source project tokens that are blank, unmatched, or
   recognized but not found in Project master data.

Unconfirmed rows are always shown at the bottom unless explicitly hidden by a
saved personal view.

### Fixed Columns

- Project ID
- Project Name
- Project Type
- Cost Owner
- Latest Progress
- Area Type
- Area
- Budget Amount
- Budget Unit Metric
- Dynamic Cost
- Dynamic Unit Metric
- Incurred Cost
- Pending Cost
- Pending Cost Note
- Budget Overrun
- Paid Amount
- Paid / Dynamic Ratio
- Remaining Payment
- Weekly Report
- Source Project Tokens

Fixed columns cannot be deleted. They can be hidden per user.

### Custom Columns

Custom columns are view-specific.

- Cost summary custom columns do not affect project info, flow, cost-code or
  supplier views.
- Deleting a custom column is a soft delete.
- Values are stored by `view_key`, `row_key` and `column_key`.

### Toolbar

- Sort:
  - Cost owner.
  - Project type.
  - Project ID.
  - Default: cost owner.
- Source filter:
  - `source_key`.
  - `flow_type`.
  - `status`.
- Filter displayed projects:
  - Filter by one or more cost owners.
  - Filter by one or more project types.
  - Pick multiple projects manually.
  - Save as a personal view.
  - Clear and show all projects plus unconfirmed rows.
- Insert custom column.
- Column visibility.
- Open by cost owner.
- Open by project type.

### Double-Click Actions

- Double-click Project Name: open an independent scoped window for that single
  project.
- Double-click Weekly Report: open that project's weekly report browser.
- Double-click Source Project Tokens: open the project mapping editor.

## Project Mapping Editor

This dialog edits the `summary_source_project_tokens` cell.
The cell's token list comes from the persisted project rollup's authoritative
flow/source projection, and opening the dialog requires a current online
permission snapshot plus one verified mapping snapshot.

### Top Panel: Current Mapped Tokens

Shows tokens currently mapped to the project:

- Source token.
- Recognition state.
- Recognition method.
- Confidence.
- Source flow count.
- Source split amount total.
- Checkbox to keep/remove.
- Button to view affected flows.

The user can uncheck a token to remove it from this project.

### Bottom Panel: Candidate Tokens

Shows all source project tokens split from source data:

- Search box.
- Scrollable multi-select list.
- Filter: unmatched only.
- Filter: low confidence only.
- Filter: already mapped to another project.
- Token row status: unmapped, mapped here, mapped elsewhere, ignored.

The user can select multiple tokens and add them to the current project.

### Save Behavior

On save:

1. Submit an OCC/idempotency-protected API mutation.
2. Write authoritative PostgreSQL `project_mapping` and audit/change event.
3. Queue the server recognition/projection job.
4. Receive the new revision/hash.
5. Atomically refresh all dependent views.

### Dialog Actions

- Save.
- Cancel.
- Restore system automatic recognition.
- View affected flow detail.

## Project Info View

Rows mirror cost summary project rows. The first five fields are shared with the
cost summary:

- Project ID display number (`project_number`; hidden `project_id` is the
  technical row key).
- Project Name.
- Project Type.
- Cost Owner.
- Latest Progress.

Editable fields:

- House type.
- Floor count.
- Main house areas.
- ADU areas.

Formula fields:

- Main building area.
- ADU building area.
- Building area.
- Living area.
- Garage area.
- Porch/balcony/deck area.
- Exterior wall area.
- Roof area.

Area formulas update cost summary metrics.

Editing Project ID display number updates only `project_number`. Recognition,
rollups, filters and budget/payment ownership use Project Name plus the hidden
technical key; changing Project Name is the business-identity edit.

## Ramp Complete-Form Import

The user path is:

```text
Data Import → Ramp → choose form
→ choose complete CSV/XLSX/ZIP
→ server preview
→ review existing/new/changed/retired/ambiguous/manual impacts
→ resolve every ambiguity
→ confirm
→ PostgreSQL revision/job
→ atomic view refresh
```

The form selector chooses only the header adapter, provenance and retirement
scope. Both forms contribute to one Ramp business collection. Preview displays
file hash, input count, duplicate multiset, exact/new/amount-only/retire/
reactivate counts and manual-overlay impacts. `Receipts Link` is required;
optional `Transaction Link` must match it. The same Link may contain multiple
fees. Confirm is disabled on missing/mismatched Link, stale preview or
unresolved one-to-many/many-to-one/duplicate identity.

Identical full-form retransmission may show an audit receipt but must not create
source rows, revision, projection or compute job. Imports never overwrite
manual content. Until the explicit retire-resolution UI is approved, an absent
legacy row with active manual overlay blocks confirmation instead of being
silently retired.

## Reports View

The report view contains:

- Global monthly reports.
- Global weekly reports.
- Project monthly reports.
- Project weekly reports.
- Cost-owner scoped reports.
- Project-type scoped reports.

Clicking a time version reveals revision versions under that period.

## Cost Data and Analysis

Default filter: projects with a cost owner filled in.

Shared filter dimensions:

- Project.
- Project type.
- Cost owner.
- `source_key`.
- `flow_type`.
- `status`.
- Cost code.
- Vendor.
- Contract status.
- Amount range.
- Time range.

### Flow View

Sort/group modes:

- Cost owner -> flow cost code -> flow rows.
- Project type -> flow cost code -> flow rows.
- Project ID -> flow cost code -> flow rows.
- Flow cost code -> flow rows.
- Time -> flow rows.

### Cost Code View

Sort/group modes:

- Cost owner.
- Project type.
- Project ID.
- Scope cost code.

Main dimension is `scope_cost_code`. Flow details can also show
`flow_cost_code`.

The server supplies the complete 38-field Cost Code display row plus
`runtime_presentation.v1` identity, hierarchy, merge/span and `footer_own`
facts. Parents must precede children. Missing/duplicate/conflicting structure
clears the view; the client does not synthesize parents, fill missing amounts
with zero or infer footer ownership. A level-3 detail row alone adds the eight
source-owned display columns to its inherited financial merge group; group
headers do not absorb those source fields. The server also supplies the
canonical recognized code/description aliases and the `0 / —` empty-download
display, so the desktop does not derive either value.

### Contract Planning View

Columns:

- Contract plan no.
- Contract plan name.
- Contract planned amount.
- Contract name.
- Contract amount / uncontracted payment amount.
- Paid amount.
- Remaining unpaid amount.
- Flow detail columns.

Flow detail columns:

- Project ID.
- Project Name.
- Vendor.
- Scope cost code.
- Flow cost code.
- Request No.
- Flow type.
- Flow status.
- Flow amount.
- Split amount.
- Reason.
- Details.
- URL/attachments.

### Supplier View

Groups by Vendor master data after applying `vendor_mapping`. Vendor ID shown in
the grid is `vendor_number`; hidden `vendor_id` remains the technical row key.
Vendor recognition uses vendor/payee names, not Vendor ID display number.

Unmatched suppliers are displayed in an unconfirmed section.

### Fee Category View

Categories:

- Labor.
- Material.
- Contract.
- Other.

Classification uses scope cost code rules, contract links and confirmed labor
entries. Fee Category uses the same strict server-owned hierarchy/identity
contract as Cost Code and fails closed instead of repairing omitted structure.

### Cost Metrics View

Shows budget and dynamic cost metrics by project, area and cost code. Every
metric cell must expose formula lineage. Payment and Metrics bind their own
native runtime rows at the exact manifest revision; Project Budget and Cost
Report instead bind their view-specific widget payloads. None may substitute a
shared Cost Summary record merely because aggregate totals agree.

### Labor Analysis View

Columns:

- Trade.
- Worker name.
- Total hours.
- Total labor cost.
- Project name.
- Date range.
- Days.
- Hours.
- Day rate.
- Hour rate.
- Scope cost code.
- Flow cost code.
- Source request no.
- Recognition state.
- Confidence.
- Remark.

### Contract Ledger View

Columns:

- Contract no.
- Contract name.
- Vendor.
- Contract amount.
- Contract split cost code.
- Contract split amount.
- Payment terms.
- Signed date.
- Remark.
- Extended planning/project/status fields.

### Worker Maintenance View

Maintains worker name, trade, day rate, hour rate and mapped scope cost code.
The same worker name can have different cost code rows. Its server-derived
Applied Amount appears only on the first persistent trade row for that
normalized worker name; hidden `_wk_match_key` lets the footer count it once.
The displayed amount is read-only, and distinct worker/supplier groups are not
merged.

### Supplier Maintenance View

Maintains Vendor master display numbers/names and maps raw Lark/Ramp payee names
to Vendor master records. Editing Vendor ID display number updates only
`vendor_number`.

## Independent Scoped Windows

Independent windows are non-modal and can be used while the main window remains
open.

### Scope Types

- `cost_owner`: all projects for one cost owner.
- `project_type`: all projects of one project type.
- `project_id`: one project.

### Capabilities

The window has the same navigation and features as the main window, but all
data is filtered by scope:

- Cost summary.
- Reports.
- Combined filters.
- Flow view.
- Cost code view.
- Contract planning view.
- Supplier view.
- Cost metrics.
- Labor analysis.
- Contract ledger.

Edits use the same API mutation/OCC path and become visible to the main window
only through the next verified atomic revision.

## Permission-Aware UI

Every action must be filtered by the permission service before display:

- Every active user sees all non-hidden business data; project scope never hides
  ordinary business rows.
- Edit actions follow the frozen PRODUCT manifest and edit scope, with a
  visible denial reason rather than a silent no-op.
- Guests are read-only by default; an explicit per-user rule may grant a normal
  business operation.
- Editors receive ordinary business operations only; super admins also receive
  user, permission and protected system-management actions.
- Legacy `admin` and `special_editor` values canonicalize to `super_admin` and
  `editor`; they never appear as assignable UI roles.

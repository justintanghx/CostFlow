# UI Architecture for the CostFlow Redesign

This document defines screens, buttons, menus, view-specific toolbars, right-click
actions and independent scoped windows.

## Placement Standards

CostFlow must avoid duplicated buttons with different logic.

### Global Menus

Global menus contain actions that affect the whole application or shared data.

- Data Import
  - Import source files: Speed Lark, Payment Lark, Ramp.
  - Import budget.
  - Import contract ledger.
  - Import Explanation of Scope.
  - Import Master Data.
- Data Export
  - Export current view.
  - Export filtered rows.
  - Export report.
  - Export audit log.
- Cloud Sync
  - Login/logout.
  - Sync now.
  - Resolve conflicts.
  - View source versions.
  - Check source version updates.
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
- Translate selected cells.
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

1. Write `project_mapping`.
2. Recompute affected local `flow_transactions.recognized_project_*` cache
   columns.
3. Write `audit_log`.
4. Queue sync.
5. Refresh all dependent views.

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
entries.

### Cost Metrics View

Shows budget and dynamic cost metrics by project, area and cost code. Every
metric cell must expose formula lineage.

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
The same worker name can have different cost code rows.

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

Edits write through the same services and are visible to the main window after
refresh.

## Permission-Aware UI

Every action must be filtered by the permission service before display:

- Users without edit permission do not see edit actions.
- Guests are read-only unless explicitly granted more access later.
- Special editors can edit all business data but do not see user/permission
  management actions.
- Admins see management actions.
- Super admins see system configuration actions.

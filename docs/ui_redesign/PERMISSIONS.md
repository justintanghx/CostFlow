# Permissions, Audit and Conflict Policy

This document defines roles, approval, permissions, audit details and conflict
behavior for the CostFlow redesign.

## Roles

### Super Admin

Full access:

- Configure Supabase.
- Manage admins.
- Manage users and guests.
- Manage permissions.
- Manage system settings.
- Manage templates.
- Edit all business data.
- Repair data.
- View all audit and conflict logs.

### Admin

Operational administrator:

- Approve account requests.
- Manage user project permissions.
- Manage templates.
- Manage custom columns.
- Manage master data imports.
- Manage report schedules.
- Edit business data.

Admins cannot remove super admins or change protected system configuration.

### Special Editor

Business power user:

- Edit all business data.
- Import budgets.
- Import contract ledgers.
- Confirm project and vendor mappings.
- Edit labor recognition results.
- Generate reports.

Special editors cannot manage users, permissions or system settings.

### Editor

Project/scope user:

- View authorized projects.
- Edit authorized project business data.
- Generate reports for authorized scopes if granted.
- Use right-click translate/download/AI if granted.

### Guest

Approved scoped read-only user by default:

- Must be approved before access.
- Can view only approved scopes.
- Cannot edit unless future explicit permission is granted.

## Permission Matrix

| Action | Super Admin | Admin | Special Editor | Editor | Guest |
| --- | --- | --- | --- | --- | --- |
| View all projects | Yes | Yes | Yes | No | No |
| View authorized projects | Yes | Yes | Yes | Yes | Yes |
| Edit all business data | Yes | Yes | Yes | No | No |
| Edit authorized business data | Yes | Yes | Yes | Yes | No |
| Manage users | Yes | Yes | No | No | No |
| Manage permissions | Yes | Yes | No | No | No |
| Manage system config | Yes | No | No | No | No |
| Import budget | Yes | Yes | Yes | Optional | No |
| Import contract ledger | Yes | Yes | Yes | Optional | No |
| Edit project mapping | Yes | Yes | Yes | Optional | No |
| Edit vendor mapping | Yes | Yes | Yes | Optional | No |
| Insert custom columns | Yes | Yes | Yes | Optional | No |
| Delete custom columns | Yes | Yes | Optional | No | No |
| Generate reports | Yes | Yes | Yes | Optional | No |
| View reports | Yes | Yes | Yes | Yes | Optional |
| Use AI analysis | Yes | Yes | Yes | Optional | No |
| Download attachments | Yes | Yes | Yes | Optional | Optional |
| View audit logs | Yes | Yes | Optional | Own scope | No |

Optional permissions are granted through `user_project_permissions` or future
scope-level permissions.

## Account Approval

1. User submits account request.
2. Request is stored in `account_requests`.
3. Admin or super admin approves.
4. Profile status changes to `active`.
5. Role and project permissions are assigned.

Guest access must also be approved. Unapproved guests cannot enter the system.

## UI Permission Rules

- Hidden actions are better than disabled actions for users without permission,
  except when an explanation is useful.
- Guests and users without edit permission do not see edit actions.
- Special editors see business edit actions but not user/permission management.
- Admins see user and template management.
- Super admins see protected system settings.
- Existing source fields from imported flows are admin-only in grid editing:
  flow project, flow Cost Code, flow amount, payer and payee stay read-only for
  non-admin users. Recognized/split fields keep their normal business edit rules.

## Audit Log Requirements

Audit every change to:

- Project profile fields.
- Project mapping.
- Vendor mapping.
- Budget import and budget rows.
- Contract ledger.
- Labor entries.
- Worker master.
- Custom columns.
- Custom cell values.
- Report generation/revisions.
- Permissions.
- Account approval.
- Source version import.

Audit payload:

- Entity type.
- Entity key.
- Field key.
- Old value.
- New value.
- User.
- Timestamp.
- Source window/scope.
- Client id.
- Sync state.

## Cell Modify Details

Right-click Modify Details shows different content based on field type.

### Manual Fields

Show:

- Current value.
- Original value.
- Full edit history.
- User.
- Timestamp.
- Source window.
- Conflict history.

### Formula Fields

Show:

- Formula.
- Current value.
- Input values.
- Included records.
- Included split rows.
- Included budget rows.
- Included contracts.
- Included source filters.
- Warnings.

### Override Fields

Show:

- Default formula value.
- Override value.
- Override user.
- Override time.
- Reason.
- Full audit history.

## Conflict Policy

Default sync policy is non-realtime, cloud-authoritative display with retained
local drafts.

When remote data differs from a local pending edit:

1. Do not silently discard local data.
2. Record `conflict_log`.
3. Present conflict if it affects visible business cells.
4. Display the current cloud value after sync.
5. Allow accepting cloud, copying the local draft, or creating a new overwrite
   only through an explicit user action.

The conflict inbox action **Use mine to overwrite cloud** requires normal
business edit permission (`edit_business_data`). Guests/read-only users may
review conflicts, accept the cloud value, and copy the local draft, but cannot
queue a new cloud overwrite.

Source refresh conflicts:

- If source changes a field that the user never manually edited, auto-apply.
- If source changes a user-edited cell, prompt before overwrite.
- Always retain rollback data in source import version history.

## RLS Requirements

Every Supabase table includes `org_id`.

Project-scoped data must check:

- User role.
- `user_project_permissions`.
- Deleted state.

System tables require admin or super admin permissions.

Audit rows are append-only. Users cannot edit audit records.

# Permissions, Audit and Conflict Policy

This document defines CostFlow 2.2.2 roles, approval, permissions, audit
details and optimistic-concurrency behavior. PostgreSQL policies and server API
authorization are authoritative. Desktop visibility is defense in depth, never
the permission boundary.

## Roles

The only roles assignable in the 2.2.2 UI are:

- `super_admin`
- `editor`
- `guest`

Stored legacy values remain accepted only as compatibility aliases:

- `admin` canonicalizes to `super_admin`;
- `special_editor` canonicalizes to `editor`.

They are not separate choices in role assignment, filtering, documentation or
evidence.

### Super Admin

Full administrative and business access, including user approval, permissions,
system configuration, templates, master data, reports, repairs and audit.

### Editor

Can perform the ordinary business operations granted by the frozen PRODUCT
manifest. Project and operation scope limits editing only; it never limits
reading non-hidden business data.

### Guest

Read-only by default. An explicit per-user rule may grant a normal business
operation listed by the frozen PRODUCT manifest. It cannot grant protected
system administration.

### Reading and Editing Baseline

- Every active user reads all non-hidden business data.
- Edit scope and per-user rules restrict writes and ordinary business
  operations only.
- Hidden/system data remains protected by the server contract.
- UI hiding/disablement and server rejection are determined by the frozen
  PRODUCT operation manifest.
- A rejected action always returns a visible reason; denial is never a silent
  no-op.

## Permission Matrix

| Action | Super Admin | Editor | Guest |
| --- | --- | --- | --- |
| View all non-hidden business data | Yes | Yes | Yes |
| Edit ordinary business data | Yes | PRODUCT operation + edit scope | Explicit per-user rule only |
| Import / mapping / report / AI operations | Yes | Frozen PRODUCT manifest + edit scope | Explicit per-user rule only |
| Manage users and permissions | Yes | No | No |
| Manage protected system configuration | Yes | No | No |

The concrete operation list is frozen by the PRODUCT manifest. Per-user and
project rules may narrow or grant ordinary business operations, but they do not
remove the baseline read access to non-hidden business data.

## Account Approval

1. User submits account request.
2. Request is stored in `account_requests`.
3. A super admin approves; a legacy `admin` account is canonicalized first.
4. Profile status changes to `active`.
5. Role and project permissions are assigned.

Guest access must also be approved. Unapproved guests cannot enter the system.

## UI Permission Rules

- Action hiding or disablement follows the frozen PRODUCT manifest; a disabled
  action exposes the denial reason.
- Guests are read-only unless an explicit per-user rule grants the exact
  ordinary business operation.
- Editors see only the edit actions allowed by their operation and edit scope.
- Super admins see user, permission and protected system settings.
- Existing source fields from imported flows are super-admin-only in grid
  editing:
  flow project, flow Cost Code, flow amount, payer and payee stay read-only for
  other users. A legacy `admin` value canonicalizes to `super_admin`.
  Recognized/split fields keep their normal business edit rules.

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
- Base and accepted PostgreSQL revision.
- Idempotency key and authoritative readback hash where applicable.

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

There is no shipping local conflict inbox, local pending-business draft,
write-behind overwrite or `sync_queue`. Every mutation carries base revision
and idempotency evidence. The server rejects stale or unauthorized writes
before any business change; the client then fetches the authoritative revision
and asks the user to reapply an intended edit explicitly.

Source import uses server preview/confirm:

- preview identifies exact existing, new, changed, retired, ambiguous and
  manual-overlay impacts;
- confirmation revalidates the file hash, preview token, base/collection
  revision and locked overlay state;
- unresolved ambiguity makes `confirm_allowed=false`;
- imports never overwrite user-authored overlays;
- source retirement tombstones facts and makes overlays inactive historical
  state rather than deleting them; and
- every accepted action is append-only audited in PostgreSQL.

For Ramp, explicit ambiguity resolution may pair an incoming/old row, treat the
incoming row as new, or cancel. Amount-only overlay rebasing requires the
strict identity/conservation conditions and explicit preview confirmation in
`SOURCE_VERSIONING.md`. There is no generic “use local to overwrite cloud”
action.

## RLS Requirements

Every Supabase table includes `org_id`.

Project-scoped mutations must check:

- User role.
- `user_project_permissions`.
- Deleted state.

Read policies allow every active user to read all non-hidden business rows;
project permission rows do not narrow that baseline read contract.

System tables require `super_admin`; a legacy `admin` value is canonicalized
before authorization.

Audit rows are append-only. Users cannot edit audit records.

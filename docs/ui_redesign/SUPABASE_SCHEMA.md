# Supabase and Local SQLite Data Foundation

This document defines the target cloud schema, local mirror strategy, sync keys,
audit keys and migration rules for the CostFlow redesign.

## Architecture Position

Supabase stores shared business state. SQLite remains the desktop cache and
source import store.

```mermaid
flowchart LR
  sourceSites["Speed Lark / Payment Lark / Ramp"] --> localDownload["Client Download"]
  localDownload --> sqliteFlow["SQLite flow_transactions"]
  sqliteFlow --> localServices["Local Formula / Recognition Services"]
  localServices --> sqliteMirror["SQLite Cloud Mirror Tables"]
  sqliteMirror --> syncQueue["SQLite sync_queue"]
  syncQueue --> supabase["Supabase Postgres"]
  supabase --> otherClients["Other Client Mirrors"]
```

The default design does not upload full source tables to Supabase. It syncs
version metadata, fingerprints, user edits, mappings, budgets, contracts,
reports, permissions and audit history. Each client downloads source data from
the original websites when a newer source version is detected.

## Global Columns

Every cloud business table must include:

- `id uuid primary key default gen_random_uuid()` unless a natural composite key
  is more appropriate.
- `org_id uuid not null`.
- `created_at timestamptz not null default now()`.
- `created_by uuid`.
- `updated_at timestamptz not null default now()`.
- `updated_by uuid`.
- `revision bigint not null default 1`.
- `is_deleted boolean not null default false`.
- `deleted_at timestamptz`.

SQLite mirror tables should include the same logical columns. `uuid` can be
stored as `TEXT`.

## Identity and Permission Tables

### `profiles`

Stores user profile and approval state.

| Column | Type | Notes |
| --- | --- | --- |
| `user_id` | uuid primary key | Supabase Auth user id |
| `org_id` | uuid | Organization/workspace |
| `display_name` | text | Shown in audit logs |
| `email` | text | Login email |
| `status` | text | `pending`, `active`, `disabled` |
| `created_at` | timestamptz |  |
| `approved_by` | uuid | Admin approver |
| `approved_at` | timestamptz |  |

### `user_roles`

| Column | Type | Notes |
| --- | --- | --- |
| `user_id` | uuid |  |
| `org_id` | uuid |  |
| `role` | text | `super_admin`, `admin`, `special_editor`, `editor`, `guest` |

Role order:

- `super_admin`: all permissions, including system configuration and admin
  management.
- `admin`: user approval, permissions, templates, custom columns, master data,
  reports. Cannot remove super admins or change system-level configuration.
- `special_editor`: can edit all business data, cannot manage users,
  permissions or system settings.
- `editor`: can edit business data within assigned project/scope.
- `guest`: approved scoped read-only access by default.

### `user_project_permissions`

Project-scoped permissions.

| Column | Type | Notes |
| --- | --- | --- |
| `user_id` | uuid |  |
| `project_id` | text | Project master id |
| `can_view` | boolean |  |
| `can_edit_profile` | boolean | Project type, owner, progress, area |
| `can_edit_mapping` | boolean | Project/source token mapping |
| `can_import_budget` | boolean | Budget import |
| `can_edit_contracts` | boolean | Contract ledger |
| `can_generate_reports` | boolean | Reports |

### `account_requests`

Tracks signup requests requiring approval.

## Master Data Tables

### `project_master`

Mirrors `Master Data in Speed Sage.xlsx` sheet `Project`.

| Column | Type | Notes |
| --- | --- | --- |
| `project_id` | text | Hidden technical key / immutable row identity |
| `project_number` | text | Display-only Project ID / source number |
| `project_name` | text | Source `Name`; business identity for recognition |
| `raw_json` | jsonb | Full source row |
| `source_file_hash` | text | Import trace |
| `import_batch_id` | uuid | Master data import batch |

Unique key: `(org_id, project_id)`. `project_number` is not a sync or
recognition key; changing it is a display-field update.

### `vendor_master`

Mirrors `Vendor` sheet.

| Column | Type | Notes |
| --- | --- | --- |
| `vendor_id` | text | Hidden technical key / immutable row identity |
| `vendor_number` | text | Display-only Vendor ID / source number |
| `vendor_name` | text | Business identity for vendor recognition |
| `raw_json` | jsonb | Full source row |
| `source_file_hash` | text | Import trace |

Unique key: `(org_id, vendor_id)`. Vendor recognition uses `vendor_name` /
payee-name mapping; `vendor_number` is not a recognition key.

## Project Profile and Mapping

### `project_profile`

One row per project.

| Column | Type |
| --- | --- |
| `project_id` | text |
| `project_type` | text |
| `cost_owner` | text |
| `latest_progress` | text |
| `area_type` | text |
| `house_type` | text |
| `floor_count` | numeric |
| `main_living_area` | numeric |
| `main_floor_1_area` | numeric |
| `main_floor_2_area` | numeric |
| `main_garage_area` | numeric |
| `main_porch_area` | numeric |
| `main_balcony_deck_area` | numeric |
| `main_exterior_wall_area` | numeric |
| `main_roof_area` | numeric |
| `adu_living_area` | numeric |
| `adu_garage_area` | numeric |
| `adu_porch_area` | numeric |
| `adu_balcony_deck_area` | numeric |

Computed area fields are not stored unless a future performance profile requires
materialized cache.

### `project_mapping`

Maps source project tokens to Project master rows.

| Column | Type | Notes |
| --- | --- | --- |
| `source_project_token` | text | Token split from source project text |
| `project_id` | text | Confirmed target, nullable for ignored token |
| `mapping_state` | text | `confirmed`, `suggested`, `ambiguous`, `unmatched`, `ignored`, `manual_override` |
| `mapping_method` | text | `exact_name`, `norm_core`, `door`, `fuzzy`, `manual`; legacy rows may contain `exact_id` |
| `confidence` | numeric | 0-1 |
| `flow_count` | integer | Cached for editor display |
| `split_amount_total` | numeric | Cached for editor display |

Unique key: `(org_id, source_project_token)`.

### `vendor_mapping`

Maps raw payee names to Vendor master rows.

Unique key: `(org_id, raw_vendor_name)`.

## Source Version Tables

### `source_version_records`

Cloud table used to notify clients of newer source exports.

| Column | Type | Notes |
| --- | --- | --- |
| `source_key` | text | `speed_lark`, `payment_lark`, `ramp` |
| `version_id` | text | Unique version identifier |
| `source_updated_at` | timestamptz | Source/export timestamp |
| `artifact_name` | text | Downloaded file name |
| `artifact_hash` | text | Full file hash |
| `row_count` | integer |  |
| `insert_count` | integer | Difference summary |
| `update_count` | integer | Difference summary |
| `delete_or_missing_count` | integer | Review only, no hard delete |
| `row_fingerprint_hash` | text | Hash of row fingerprint collection |
| `created_by` | uuid | User that refreshed |

Unique key: `(org_id, source_key, version_id)`.

### `source_row_fingerprints`

Stores row-level fingerprints, not full source rows.

| Column | Type |
| --- | --- |
| `source_key` | text |
| `version_id` | text |
| `record_key` | text |
| `row_hash` | text |

### `source_import_versions`

Client import batch metadata and rollback anchor.

| Column | Type |
| --- | --- |
| `source_key` | text |
| `version_id` | text |
| `client_id` | text |
| `imported_at` | timestamptz |
| `affected_record_keys` | jsonb |
| `rollback_payload_ref` | text |

## Budget Tables

### `budget_import_batches`

| Column | Type |
| --- | --- |
| `file_name` | text |
| `file_hash` | text |
| `imported_by` | uuid |
| `imported_at` | timestamptz |
| `project_match_json` | jsonb |
| `column_match_json` | jsonb |
| `header_row_number` | integer |

### `budget_rows`

| Column | Type |
| --- | --- |
| `project_id` | text |
| `scope_cost_code` | text |
| `item` | text |
| `description` | text |
| `quantity` | numeric |
| `unit` | text |
| `unit_price` | numeric |
| `budget_amount` | numeric |
| `remark` | text |
| `import_batch_id` | uuid |

Unique key: `(org_id, project_id, scope_cost_code, import_batch_id)` for
history. The active budget can be selected by latest non-deleted batch or by a
separate active flag if needed.

## Cost Overrides and Custom Columns

### `project_cost_overrides`

Stores manual overrides for formula defaults.

| Column | Type |
| --- | --- |
| `project_id` | text |
| `field_key` | text |
| `override_value` | text |
| `default_value_at_edit` | text |
| `reason` | text |

Unique key: `(org_id, project_id, field_key)`.

### `custom_columns`

| Column | Type |
| --- | --- |
| `view_key` | text |
| `column_key` | text |
| `label` | text |
| `value_type` | text |
| `order_index` | integer |
| `created_by` | uuid |
| `is_fixed` | boolean default false |

### `custom_cell_values`

| Column | Type |
| --- | --- |
| `view_key` | text |
| `row_key` | text |
| `column_key` | text |
| `value` | text |

### `user_column_preferences`

Per-user column hiding, width, order, frozen columns and saved views.

## Reports

### `report_definitions`

Template and schedule definitions.

### `report_versions`

One row per generated weekly/monthly time version.

| Column | Type |
| --- | --- |
| `report_type` | text |
| `scope_type` | text |
| `scope_key` | text |
| `period_key` | text |
| `generated_by` | uuid |
| `generated_at` | timestamptz |

### `report_revision_versions`

Revision versions under one time version.

### `report_snapshots`

Stores JSON snapshot payloads for reproducible reports.

## Contract and Labor Tables

### `contract_ledger`

| Column | Type |
| --- | --- |
| `contract_no` | text |
| `contract_name` | text |
| `vendor_id` | text |
| `vendor_name` | text |
| `contract_amount` | numeric |
| `payment_terms` | text |
| `signed_date` | date |
| `remark` | text |
| `contract_plan_no` | text |
| `contract_plan_name` | text |
| `project_id` | text |
| `contract_type` | text |
| `contract_status` | text |
| `contract_kind` | text |
| `attachment_url` | text |

Contract status values:

- `planned`
- `draft`
- `signed`
- `closed`
- `cancelled`

Only `signed` and `closed` count as signed contract amount by default.

### `contract_ledger_lines`

| Column | Type |
| --- | --- |
| `contract_id` | uuid |
| `scope_cost_code` | text |
| `split_amount` | numeric |

### `labor_recognition_rules`

Recognition keywords, worker mappings and cost-code defaults.

### `labor_entries`

Stores recognized and user-confirmed labor rows.

### `worker_master`

Stores worker name, trade, rate and mapped scope cost code.

## Audit and Conflict Tables

### `audit_log`

| Column | Type |
| --- | --- |
| `entity_type` | text |
| `entity_key` | text |
| `field_key` | text |
| `old_value` | text |
| `new_value` | text |
| `action` | text |
| `source_window` | text |
| `created_by` | uuid |
| `created_at` | timestamptz |

### `conflict_log`

| Column | Type |
| --- | --- |
| `entity_type` | text |
| `entity_key` | text |
| `field_key` | text |
| `local_value` | text |
| `remote_value` | text |
| `resolution` | text |
| `resolved_by` | uuid |
| `resolved_at` | timestamptz |

## Local SQLite Mirror Strategy

SQLite keeps:

- `flow_transactions` as the local source fact table.
- Physical `recognized_project_*` and `recognized_vendor_*` columns.
- `cloud_*` mirror tables for Supabase business tables.
- `sync_queue` for local-first reliable writes.
- `audit_log` and `conflict_log` local copies.

Local writes follow this order:

1. Write local business table.
2. Write `audit_log`.
3. Write `sync_queue`.
4. Push to Supabase when online or when the user syncs.

Remote pulls follow this order:

1. Pull changed rows by `updated_at` and `revision`.
2. Detect conflicts against local pending changes.
3. Apply non-conflicting changes.
4. Record conflicts and present them to the user if needed.

## RLS Principles

- Super admins can access all rows in their `org_id`.
- Admins can manage users, templates, custom columns and business data, but not
  super admin membership or system configuration.
- Special editors can edit all business data but not users, permissions or
  system configuration.
- Editors can read/edit only assigned project scopes.
- Guests can read only approved scopes.

Every business table must include `org_id`, and project-scoped tables must be
checked against `user_project_permissions`.

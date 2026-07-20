# PostgreSQL Shared-Business Authority and Local Private State

This document defines the CostFlow 2.2.2 PostgreSQL schema authority, revision
and audit keys, Ramp identity v2, and the narrow local-private allowlist.

## Architecture Position

PostgreSQL is the sole shared-business authority. Shipping clients access it
through Business/Admin API read models, mutations and jobs. SQLite is not a
shared-business cache, import store, write-behind queue or fallback.

```mermaid
flowchart LR
  userFile["User-selected source artifact"] --> qt["Qt import entry"]
  qt --> api["Business API preview / confirm"]
  api --> postgres["Authoritative PostgreSQL"]
  postgres --> jobs["Server recognition / split / projection jobs"]
  jobs --> snapshots["Atomic revision-bound snapshots"]
  snapshots --> clients["Verified client snapshots"]
```

Full authoritative source rows, mappings, overlays, budgets, contracts,
projections, reports, permissions, revisions and audit history live in
PostgreSQL. A client may locally retain only allowlisted device/private state
and explicit user exports. No shared-business `SyncEngine`, `sync_queue`,
conflict inbox or local fallback is part of the shipping architecture.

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

UUIDs are the stable internal ownership keys. Project/vendor display numbers
are not recognition or ownership keys.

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
| `approved_by` | uuid | Super-admin approver; legacy `admin` is canonicalized |
| `approved_at` | timestamptz |  |

### `user_roles`

| Column | Type | Notes |
| --- | --- | --- |
| `user_id` | uuid |  |
| `org_id` | uuid |  |
| `role` | text | Assignable: `super_admin`, `editor`, `guest`; legacy aliases canonicalize on read/write |

Role contract:

- `super_admin`: all permissions, including system configuration and user
  management.
- `editor`: ordinary business operations allowed by the frozen PRODUCT
  manifest and edit scope.
- `guest`: read-only by default; an explicit per-user rule may grant a normal
  business operation.
- legacy `admin` → `super_admin`; legacy `special_editor` → `editor`.

Every active role reads all non-hidden business data. Project and operation
scope restrict edits only.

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

## Authoritative Source Tables

### `source_transactions`

Stores complete authoritative normalized source facts. All source kinds retain
their existing approved identity contract; Ramp additionally uses identity v2.

| Column | Type | Notes |
| --- | --- | --- |
| `source_key` | text |
| `record_key` | text |
| `source_form_key` | text | Ramp only: `other_ramp` or `construction_ramp`; adapter/provenance/retirement scope |
| `identity_version` | text | Ramp: `ramp.identity.v2` |
| `transaction_parent_hash` | text | SHA-256 of trimmed required Ramp `Receipts Link` |
| `canonical_fingerprint` | text | Stable Ramp line match group; excludes amount and Link |
| `occurrence_ordinal` | bigint | Persisted global Ramp ordinal; never renumbered/reused |
| `raw_row_hash` | text | Full original header/value audit hash |
| `canonical_content_hash` | text | Versioned canonical business content hash |
| `raw_json` | jsonb | Complete source row |
| `retirement_reason` | text | Tombstone reason; history is retained |
| `revision` | bigint | Authoritative OCC/revision binding |

Ramp unique identity:

```text
(org_id, source_key, transaction_parent_hash,
 canonical_fingerprint, occurrence_ordinal)
```

### `source_import_batches`

Stores preview/confirm, idempotency and audit receipts:

| Column | Type | Notes |
| --- | --- | --- |
| `source_key` | text | Source family |
| `source_form_key` | text | Ramp form provenance |
| `file_sha256` | text | Exact uploaded artifact |
| `raw_multiset_hash` | text | Raw audit multiset |
| `canonical_multiset_hash` | text | Canonical business multiset |
| `base_revision` | bigint | Preview/confirm OCC base |
| `idempotency_key` | text | Request idempotency |
| `business_changed` | boolean | False for exact/no-business-change retransmission |
| `receipt_status` | text | Preview/confirmed/rejected/audit-only |

### Migration 042

Migration 042 is additive and idempotent after migration 041. It adds the Ramp
identity columns above to `source_transactions`, the receipt fields above to
`source_import_batches`, and indexes for Ramp identity plus form-scoped
retirement. It never physically deletes source rows, manual overlays, splits,
revisions, audit or restoration history.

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
history. The authoritative version contract permits at most one current workbook
budget per project/scope. Multiple current versions fail closed; no current
workbook version falls back to active legacy rows, then zero. Code must not
silently select the latest row.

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

## Local Persistence Allowlist

Shipping local persistence is an explicit field/table allowlist, not a mirror
strategy:

- device settings, language and window layout;
- credential references (never plaintext credentials);
- encrypted validation metadata for a server-verified revision;
- redacted diagnostics and updater metadata; and
- user-requested downloads/exports.

`translation_cache` and `downloads_index` are permitted only after field-level
evidence proves they contain no shared-business content. A verified snapshot
may remain in process for UI filtering/sorting/formatting within its verified
revision; it is not durable offline authority.

Shipping reachability and runtime counters must prove:

```text
shared-business SQLite reads   = 0
shared-business SQLite writes  = 0
shared-business fallback       = 0
SyncEngine / sync_queue        = 0
local recognition/split/finance compute = 0
```

When session-ready, reconnecting, recovering an SSE gap or observing a revision
change, the client verifies the online manifest/hash. If verification fails or
the client is offline, stale shared-business data is not displayed and business
editing/import confirmation is disabled.

## RLS Principles

- Every active user can read all non-hidden business rows in the organization.
- Super admins can manage users, permissions, templates, custom columns,
  business data and protected system configuration.
- Editors may mutate only operations and project scopes granted by the frozen
  PRODUCT manifest and edit rules.
- Guests are read-only by default; explicit per-user rules may grant ordinary
  business operations, never protected administration.
- Legacy `admin` and `special_editor` values are canonicalized before policy
  evaluation.

Every business table must include `org_id`, and project-scoped tables must be
checked against `user_project_permissions` for mutations. Those rows do not
narrow the active-user read policy for non-hidden business data.

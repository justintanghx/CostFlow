# CostFlow UI Redesign Data Dictionary

This document freezes the shared field language for the CostFlow UI and data
redesign. Every presenter, grid column, import/export routine, formula service,
filter, sort, audit view and report must reference this dictionary instead of
inventing local field names.

## Non-Negotiable Rules

- PostgreSQL `source_transactions` and its authoritative projections are the
  sole shared-business facts for Speed Lark, Payment Lark and Ramp rows.
- Shipping desktop code has zero shared-business SQLite read/write/fallback,
  `SyncEngine` and `sync_queue` reachability. A verified API snapshot may be
  filtered, sorted and formatted locally, but not used as offline authority.
- `legacy_lark_ramp_transformer.py` remains frozen.
- Project master data comes from `inputs/Master Data in Speed Sage.xlsx`,
  sheet `Project`.
- Vendor master data comes from `inputs/Master Data in Speed Sage.xlsx`,
  sheet `Vendor`.
- Budget data is project-level. A global budget must not be mixed into a project
  cost summary row unless the user explicitly imports or confirms it for that
  project.
- Amount rollups must use leaf `SplitRow.split_amount` whenever the amount has
  been split by project or cost code.
- The same field key must mean the same thing in every view.
- Project/address, vendor-name and cost-code recognition follow the 2.1.27
  recognition profile. Other calculation and feature semantics default to the
  mature 2.2.0 P1 profile, followed by approved 2.2.2 overrides.

## Field Key Prefixes

| Prefix | Meaning | Examples |
| --- | --- | --- |
| `flow_*` | Source transaction or flow-level value | `flow_amount`, `flow_cost_code` |
| `source_*` | Raw source artifact or token metadata | `source_key`, `source_project_token` |
| `recognized_*` | Server-recognized authoritative values | `recognized_project_id` |
| `project_*` | Master or profile project fields | `project_id`, `project_type` |
| `vendor_*` | Master or profile vendor fields | `vendor_id`, `vendor_number`, `vendor_name` |
| `scope_*` | Explanation-of-Scope cost-code fields | `scope_cost_code` |
| `budget_*` | Imported project-level budget values | `budget_amount` |
| `contract_*` | Contract planning and ledger fields | `contract_amount` |
| `labor_*` | Labor recognition and worker fields | `labor_hours` |
| `report_*` | Report version and snapshot fields | `report_period_key` |
| `override_*` | User override of a formula/default | `override_pending_cost` |
| `audit_*` | Audit and conflict metadata | `audit_action` |

## Cost Code Terms

CostFlow must distinguish two different cost-code concepts:

- `scope_cost_code`: cost code from the Explanation of Scope file. This is the
  canonical budget/category/metric cost code.
- `flow_cost_code`: cost code found or analyzed from a source flow. This comes
  from `flow_transactions.desc_cost_code`, `flow_transactions.sw_cost_code`, or
  `SplitRow.cost_code`.

Views can display both. Formula grouping by cost category should use
`scope_cost_code`; source traceability should preserve `flow_cost_code`.

## Runtime Presentation Structure

Every authoritative grid row uses `runtime_presentation.v1` from the PostgreSQL
provider through page merge, desktop validation, grid/export and BUSINESS
evidence. Structural fields appear both at row top level and inside `values`;
the two copies must be exactly equivalent.

| Field | Meaning |
| --- | --- |
| `presentation_schema_version` | Exact supported presentation contract |
| `row_key` / `row_id` | Stable runtime row identity / source presentation identity |
| `source_key` / `record_key` | Complete source-record identity, or both blank for non-source entities |
| `entity_type` / `entity_id` | Stable PostgreSQL mutation/readback identity |
| `row_kind` / `level` / `parent_row_key` | Ordered hierarchy; every parent must precede its child |
| `record_id` / `cost_code_level` / `is_group` | Source linkage and structural level/group facts |
| `merge_group` / `shared_columns` / `span_overrides` | Server-owned merge/span presentation |
| `default_collapsed` | Server-owned initial hierarchy state |
| `footer_own` | Amounts owned by this exact row for footer aggregation |

Missing/duplicate/conflicting identities, invalid levels, child-before-parent
ordering, orphaned hierarchy or invalid merge/footer ownership fail closed.
Cost Code rows additionally carry the complete 38-field display contract; the
desktop must not infer omitted structure or fill missing business amounts.
Level-3 detail rows extend their parent's financial merge group with the
source-owned `attachment`, `download_info`, `flow_detail`, `flow_status`,
`flow_type`, `payee`, `payer` and `request_no` columns; headers remain
financial-only. `recognized_cost_code` uses the canonical code and English
description. `sw_cost_code` retains the source flow cost code verbatim, including
empty values and whitespace, with no recognition color or warning; group labels
belong in the recognized column. Missing download state displays as `0 / —`.
Contract attribution stores split-row contract IDs separately from readable
labels. Its candidate list uses the current project and the contract line's
applicable child-code scope; a contract header assigned elsewhere does not
exclude a line explicitly assigned to this project.

## Source Transaction Fields

These logical fields come from PostgreSQL `source_transactions` and the
revision-bound source read model. Legacy `flow_transactions` names below are
compatibility field aliases, not a local authority contract.
The visible Flow-grid key `flow_detail` bridges first to stable `flow_details`,
then to the `desc_details` source alias. This display-only fallback never
removes source keys, overwrites an explicit `flow_detail`, or adds a synthetic
key to the raw mutation payload.

| Field Key | Label | Source Column | Editable | Audit |
| --- | --- | --- | --- | --- |
| `record_key` | Source Record Key | `record_key` | No | Trace only |
| `source_key` | Data Source | `source_key` | No | Trace only |
| `flow_type` | Flow Type | `flow_type` | No | Trace only |
| `request_no` | Request No. / Time | `request_no` | No | Trace only |
| `flow_status` | Status | `status` | No | Trace only |
| `flow_project_desc` | Flow PROJECT Description | `desc_project` | No | Trace only |
| `flow_has_attachment` | Has Attachment | `has_attachment` | No | Trace only |
| `flow_url` | URL | `url` | No | Trace only |
| `flow_attachment_count` | Attachment Count | `attachment_count` | No | Trace only |
| `flow_reason` | Reason for Payment | `desc_reason` | No | Trace only |
| `flow_details` | Details | `desc_details` | No | Trace only |
| `flow_cost_code` | Flow Cost Code | `sw_cost_code` or `desc_cost_code` | Yes, mapped override | Audit |
| `flow_payer` | Payer | `payer` | No | Trace only |
| `flow_payee` | Payee | `payee` | Yes, if blank or mapped | Audit |
| `flow_amount` | Flow Amount | `amount` | No | Trace only |
| `flow_split_amount_raw` | Raw Flow Split Amount | `flow_split_amount` | No | Trace only |
| `flow_sw_split_amount` | Software Split Amount | `sw_split_amount` | Yes | Audit |
| `flow_d_door_numbers` | D Door Numbers | `d_door_numbers` | No | Trace only |
| `flow_fg_door_numbers` | FG Door Numbers | `fg_door_numbers` | No | Trace only |
| `source_project_text` | Source Project Text | `sw_project_addr` or `desc_project_addr` | No | Trace only |
| `flow_split_row_type` | Split Row Type | `split_row_type` | No | Trace only |
| `flow_split_basis` | Split Basis | `split_basis` | No | Trace only |
| `flow_remark` | Remark | `remark` | Yes | Audit |

## Authoritative Recognition Fields

These values are written by server-side recognition/mapping jobs. User
overrides remain authoritative PostgreSQL overlay/mapping rows; clients never
write a second local copy as business authority.

| Field Key | Column | Meaning |
| --- | --- | --- |
| `recognized_project_id` | `recognized_project_id` | Hidden Project UID recognized from Project master name/mapping |
| `recognized_project_name` | `recognized_project_name` | Project name recognized from Project master data |
| `recognized_project_state` | `recognized_project_state` | `confirmed`, `suggested`, `ambiguous`, `unmatched`, `manual_override` |
| `recognized_project_method` | `recognized_project_method` | `exact_name`, `norm_core`, `door`, `fuzzy`, `manual`; legacy caches may contain `exact_id` |
| `recognized_project_score` | `recognized_project_score` | Numeric confidence |
| `recognized_vendor_id` | `recognized_vendor_id` | Hidden Vendor UID recognized from Vendor/payee name mapping |
| `recognized_vendor_name` | `recognized_vendor_name` | Vendor name recognized from Vendor master data |
| `recognized_vendor_state` | `recognized_vendor_state` | `confirmed`, `suggested`, `ambiguous`, `unmatched`, `manual_override` |
| `recognized_vendor_method` | `recognized_vendor_method` | Recognition method |
| `recognized_vendor_score` | `recognized_vendor_score` | Numeric confidence |

## Project Master and Profile Fields

| Field Key | Label | Source | Editable | Audit |
| --- | --- | --- | --- | --- |
| `project_id` | Project UID | Hidden technical key | No | Master import audit |
| `project_number` | Project ID | Master Data `Project ID` | Yes, display only | Master import audit |
| `project_name` | Project Name | Master Data `Name` | Yes, business identity | Master import audit |
| `project_type` | Project Type | `project_profile` | Yes | Audit |
| `cost_owner` | Cost Owner | `project_profile` | Yes | Audit |
| `project_latest_progress` | Latest Progress | `project_profile` | Yes | Audit |
| `project_area_type` | Area Type | `project_profile` | Yes, dropdown | Audit |
| `show_in_cost_summary` | 是否展示 | `project_profile` | Yes, dropdown | Audit |
| `project_area` | Area | Formula | No | Lineage |

Allowed `project_area_type` values:

- `building_area`
- `living_area`

## Project Info Fields

| Field Key | Label | Source | Editable |
| --- | --- | --- | --- |
| `house_type` | 户型 | `project_profile` | Yes |
| `floor_count` | 层数 | `project_profile` | Yes |
| `plot_area` | 地块面积 | `project_profile` | Yes |
| `main_living_area` | 主屋生活面积 | `project_profile` | Yes |
| `main_floor_1_area` | 主屋一层面积 | `project_profile` | Yes |
| `main_floor_2_area` | 主屋二层面积 | `project_profile` | Yes |
| `main_floor_3_area` | 主屋三层面积 | `project_profile` | Yes |
| `main_garage_area` | 主屋车库面积 | `project_profile` | Yes |
| `main_porch_area` | 主屋门廊面积 | `project_profile` | Yes |
| `main_balcony_deck_area` | 主屋阳台露台面积 | `project_profile` | Yes |
| `main_exterior_wall_area` | 主屋外墙面积 | `project_profile` | Yes |
| `main_roof_area` | 主屋屋面面积 | `project_profile` | Yes |
| `adu_living_area` | ADU生活面积 | `project_profile` | Yes |
| `adu_garage_area` | ADU车库面积 | `project_profile` | Yes |
| `adu_porch_area` | ADU门廊面积 | `project_profile` | Yes |
| `adu_balcony_deck_area` | ADU阳台露天面积 | `project_profile` | Yes |
| `adu_exterior_wall_area` | ADU外墙面积 | `project_profile` | Yes |
| `adu_roof_area` | ADU屋面面积 | `project_profile` | Yes |
| `main_building_area` | 主屋建筑面积 | Formula | No |
| `adu_building_area` | ADU建筑面积 | Formula | No |
| `building_area` | 建筑面积 | Formula | No |
| `living_area` | 生活面积 | Formula | No |
| `garage_area` | 车库面积 | Formula | No |
| `porch_balcony_deck_area` | 门廊阳台露台面积 | Formula | No |
| `exterior_wall_area` | 外墙面积 | Formula | No |
| `roof_area` | 屋面面积 | Formula | No |

## Project Cost Summary Fields

| Field Key | Label | Source / Formula | Editable |
| --- | --- | --- | --- |
| `summary_project_id` | 项目ID | `project_id` | No |
| `summary_project_name` | 项目名称 | `project_name` | No |
| `summary_project_type` | 项目类型 | `project_type` | Yes |
| `summary_cost_owner` | 成本经办人 | `cost_owner` | Yes |
| `summary_latest_progress` | 项目最新进度 | `project_latest_progress` | Yes |
| `summary_area_type` | 面积类型 | `project_area_type` | Yes |
| `summary_area` | 面积 | `building_area` or `living_area` | No |
| `summary_budget_amount` | 预算金额 | Current workbook budget by project/cost code; if absent, active legacy budget rows; if neither exists, zero | No |
| `summary_budget_unit_metric` | 预算单方指标 | `summary_budget_amount / summary_area` | No |
| `summary_incurred_cost` | 已发生成本 | Per cost code: `max(contract commitment, attributed paid)` when contracted; otherwise attributed paid | No |
| `summary_pending_cost` | 待发生成本 | Sum authoritative L1 pending facts once; only L1/L2 pending edits are active; L3 history is retained but inactive | No direct project override |
| `summary_pending_cost_note` | 待发生成本说明 | Auto detail + user note | Yes |
| `summary_dynamic_cost` | 动态成本 | `summary_incurred_cost + summary_pending_cost` | No |
| `summary_dynamic_unit_metric` | 动态成本单方指标 | `summary_dynamic_cost / summary_area` | No |
| `summary_budget_overrun` | 预算超支金额 | `max(summary_dynamic_cost - summary_budget_amount, 0)` | No |
| `summary_budget_surplus` | 预算结余金额 | Authoritative L1 surplus total; blank when zero | No |
| `summary_paid_amount` | 已支付金额 | Sum eligible attributed leaf payment net amount, including refunds | No |
| `summary_paid_dynamic_ratio` | 已支付金额占动态成本比例 | `summary_paid_amount / summary_dynamic_cost` | No |
| `summary_remaining_payment` | 剩余待支付金额 | `max(summary_dynamic_cost - summary_paid_amount, 0)` | No |
| `summary_weekly_report` | 成本周报 | Report link/action | No |
| `summary_source_project_tokens` | 本行所包含的 lark ramp 识别项目 | Authoritative flow recognition + source transaction tokens; mapping metadata is loaded separately | Yes mapping editor |

## Formula Defaults

- For a contracted cost code, incurred is the greater of eligible commitment
  and eligible attributed payment; it is not their sum.
- For an uncontracted cost code, incurred is its eligible attributed payment
  net amount.
- Default pending is clamped per active L1/L2 Cost Code scope before aggregation. L1/L2 may
  each have an independent Cost Code-scoped manual lock; descendant deltas
  propagate only through unlocked ancestors, parent edits never allocate
  downward, and clearing persists a zero lock that is rendered blank. A locked
  L1/L2 that differs from its remaining non-zero active direct-child pending total is
  visibly warned without blocking the write; all-zero children suppress the
  warning. Project totals count authoritative L1 facts once. The retired
  project-level pending override is audit history only. L3 pending/overrun/surplus
  are blank; its historical pending locks remain stored but do not affect current
  financial values. Entered source parent/child budgets and explicit zero remain
  unchanged; additive own contributions are separate from scope display amounts.
- Rejected/recalled and `Payment - Project Expense (Soft Cost)` facts default
  to “include in dynamic cost = no”. An explicit user yes/no choice overrides
  that default. Effective “no” parents and their payment children remain
  queryable but are excluded from every financial and report total.
- At most one current budget version is allowed. Multiple current versions fail
  closed; no current version falls back to active legacy budget rows, then zero.
  A lone current version with only a project total remains authoritative at the
  project boundary; it does not create a synthetic cost-code budget.

## Mapping Editor Fields

The `summary_source_project_tokens` cell opens a mapping editor with:

- mapped token list for the current project
- source token
- recognition state
- recognition method
- confidence score
- source flow count
- source split amount total
- already mapped target project, if any
- add/remove checkbox
- affected flow detail preview

The project rollup persists these tokens per authoritative project ID. The
desktop consumes that field directly; `filter_names` and `raw_tokens` remain
legacy presentation fallbacks, not cloud authority.

Saving submits a revision/OCC-protected API mutation, writes the PostgreSQL
`project_mapping` and audit/change event, queues the authoritative compute job,
then refreshes all dependent views from one verified revision.

## Ramp Complete-Form Identity v2 Fields

Ramp users upload a complete selected form, not an increment. Both form
adapters normalize into one Ramp collection:

| Field Key | Meaning |
| --- | --- |
| `source_form_key` | `other_ramp` or `construction_ramp`; adapter, provenance and retirement scope only |
| `identity_version` | `ramp.identity.v2` |
| `transaction_parent_hash` | SHA-256 of trimmed required `Receipts Link`; URL is not exposed in the key |
| `canonical_fingerprint` | SHA-256 of the approved nine stable canonical fields; excludes amount, Link, External ID and file position |
| `occurrence_ordinal` | Persisted ordinal within the unified Ramp scope; never renumbered or reused |
| `raw_row_hash` | Complete original header/value row, including unknown columns, for audit |
| `canonical_content_hash` | Versioned canonical business content for revision/idempotency/parity |
| `retirement_reason` | Tombstone reason; source and overlay history are not physically deleted |

The row key is:

```text
ramp:txn:<transaction_parent_hash>:line:<canonical_fingerprint>:occ:<persistent_ordinal>
```

`Receipts Link` is required. `Transaction Link` is optional, but when present
must equal `Receipts Link`. Equal Link values may still contain multiple fee
lines. Exact retransmission is a business no-op (an audit receipt is allowed);
unknown-column-only changes alter `raw_row_hash` but not business revision.
Migration 042 adds these fields, Ramp uniqueness/retirement indexes and matching
receipt fields on `source_import_batches`.

## Budget Fields

| Field Key | Label | Source |
| --- | --- | --- |
| `budget_project_id` | Project ID | User-confirmed project match |
| `scope_cost_code` | Cost Code | Budget file, matched to scope code |
| `budget_item` | Item | Budget file |
| `budget_description` | Description | Budget file |
| `budget_quantity` | Quantity | Budget file |
| `budget_unit` | Unit | Budget file |
| `budget_unit_price` | Unit Price | Budget file |
| `budget_amount` | Budget | Budget file or quantity * unit price |
| `budget_remark` | Remark | Budget file |
| `budget_import_batch_id` | Import Batch | System |

Budget header detection must scan candidate header rows instead of assuming row
1. The import dialog must show the detected header row and allow manual override.

## Contract Ledger Fields

| Field Key | Label | Source |
| --- | --- | --- |
| `contract_no` | 合同编号 | Manual/import |
| `contract_name` | 合同名称 | Manual/import |
| `vendor_name` | 供应商 | Vendor mapping |
| `contract_amount` | 合同金额 | Manual/import |
| `contract_split_scope_cost_code` | 合同拆分 Cost Code | Scope cost code |
| `contract_split_amount` | 合同拆分金额 | Manual/import |
| `payment_terms` | 付款条件 | Manual/import |
| `signed_date` | 签约日期 | Manual/import |
| `contract_remark` | 备注 | Manual/import |
| `contract_plan_no` | 合约规划编号 | Manual/import |
| `contract_plan_name` | 合约规划名称 | Manual/import |
| `contract_project_id` | Project ID | Project mapping |
| `contract_status` | 合同状态 | Manual/import |
| `contract_kind` | 主合同/变更合同 | Manual/import |

## Labor Fields

| Field Key | Label | Source |
| --- | --- | --- |
| `labor_trade` | 工种 | Text recognition / worker master |
| `worker_name` | 工人姓名 | `payee` first, then text recognition |
| `labor_total_hours` | 累计工时 | Parsed rollup |
| `labor_total_cost` | 累计人工费 | Parsed rollup |
| `labor_project_name` | 项目名称 | Project mapping |
| `labor_date_range` | 日期范围 | Text recognition |
| `labor_days` | 天数 | Text recognition |
| `labor_hours` | 小时数 | Text recognition |
| `labor_day_rate` | 日薪 | Text recognition / worker master |
| `labor_hour_rate` | 时薪 | Text recognition / worker master |
| `labor_scope_cost_code` | Scope Cost Code | Worker/rule mapping |
| `labor_flow_cost_code` | Flow Cost Code | Source flow |
| `labor_source_request_no` | 来源流程编号 | Source flow |
| `labor_state` | 识别状态 | System/user |
| `labor_confidence` | 识别置信度 | System |
| `labor_remark` | 备注 | User |
| `wk_applied_amount` | Applied Amount | Server-derived worker/source match; first stable trade row only |
| `_wk_match_key` | Footer Match Key | Hidden server identity for exact worker amount de-duplication |

`wk_applied_amount` is read-only. The same normalized worker name may have
multiple trade rows, but only its first persistent row displays the applied
amount; `_wk_match_key` prevents footer duplication. Distinct worker names and
suppliers remain independent. The off-process `op_paid_amount` field is likewise
read-only and is derived only from active authoritative payment children.

## Audit Strategy

- Manual field edits write old value, new value, user, timestamp, source window
  and row key to `audit_log`.
- Formula fields expose lineage instead of manual edit history.
- Override fields show both default formula value and user override value.
- Source data refresh conflicts write `conflict_log` and can be traced from the
  affected cell detail dialog.
- Ramp complete-form reconciliation protects manual overlays with a
  revision-bound preview/confirm contract. Retired overlays become
  `inactive_due_to_source_retirement`; they are not overwritten or deleted.

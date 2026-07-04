# CostFlow UI Redesign Data Dictionary

This document freezes the shared field language for the CostFlow UI and data
redesign. Every presenter, grid column, import/export routine, formula service,
filter, sort, audit view and report must reference this dictionary instead of
inventing local field names.

## Non-Negotiable Rules

- `flow_transactions` remains the local source fact table for Speed Lark,
  Payment Lark and Ramp rows.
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

## Field Key Prefixes

| Prefix | Meaning | Examples |
| --- | --- | --- |
| `flow_*` | Source transaction or flow-level value | `flow_amount`, `flow_cost_code` |
| `source_*` | Raw source artifact or token metadata | `source_key`, `source_project_token` |
| `recognized_*` | System-recognized local SQL cache values | `recognized_project_id` |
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

## Source Transaction Fields

These fields come from `flow_transactions`.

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

## Planned Physical Columns on `flow_transactions`

These columns are local SQL cache fields written by recognition services. User
overrides still live in cloud mapping tables and are written back to these cache
columns after sync.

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
| `summary_budget_amount` | 预算金额 | Sum `budget_rows.budget_amount` by project | No |
| `summary_budget_unit_metric` | 预算单方指标 | `summary_budget_amount / summary_area` | No |
| `summary_incurred_cost` | 已发生成本 | `signed_contract_amount + uncontracted_direct_payment_amount` | No |
| `summary_pending_cost` | 待发生成本 | `override_pending_cost` else default formula | Yes override |
| `summary_pending_cost_note` | 待发生成本说明 | Auto detail + user note | Yes |
| `summary_dynamic_cost` | 动态成本 | `summary_incurred_cost + summary_pending_cost` | No |
| `summary_dynamic_unit_metric` | 动态成本单方指标 | `summary_dynamic_cost / summary_area` | No |
| `summary_budget_overrun` | 预算超支金额 | `max(summary_dynamic_cost - summary_budget_amount, 0)` | No |
| `summary_paid_amount` | 已支付金额 | Sum leaf `split_amount` by project | No |
| `summary_paid_dynamic_ratio` | 已支付金额占动态成本比例 | `summary_paid_amount / summary_dynamic_cost` | No |
| `summary_remaining_payment` | 剩余待支付金额 | `summary_dynamic_cost - summary_paid_amount` | No |
| `summary_weekly_report` | 成本周报 | Report link/action | No |
| `summary_source_project_tokens` | 本行所包含的 lark ramp 识别项目 | `project_mapping` + source tokens | Yes mapping editor |

## Formula Defaults

- `uncontracted_direct_payment_amount`: sum of leaf `SplitRow.split_amount`
  where the split row is not linked to a signed contract or contract ledger row.
- `signed_contract_amount`: sum of signed/confirmed contract ledger amounts for
  the project. Contract state values are defined in `SUPABASE_SCHEMA.md`.
- `summary_pending_cost`: default `max(summary_budget_amount -
  summary_incurred_cost, 0)` unless a user override exists.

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

Saving writes `project_mapping`, updates local `flow_transactions.recognized_*`
cache columns and writes `audit_log`.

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

## Audit Strategy

- Manual field edits write old value, new value, user, timestamp, source window
  and row key to `audit_log`.
- Formula fields expose lineage instead of manual edit history.
- Override fields show both default formula value and user override value.
- Source data refresh conflicts write `conflict_log` and can be traced from the
  affected cell detail dialog.

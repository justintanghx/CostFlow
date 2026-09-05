"""Shared field catalog for the CostFlow UI/data redesign.

This module is the code-level counterpart of
``docs/ui_redesign/DATA_DICTIONARY.md``. Presenters, grid columns, import/export
code, filtering/sorting, formula services and reports should reference these
field keys instead of inventing local names.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple


@dataclass(frozen=True)
class FieldPrefix:
    prefix: str
    meaning: str


@dataclass(frozen=True)
class FieldDefinition:
    key: str
    label: str
    prefix: str
    source: str = ""
    source_columns: Tuple[str, ...] = ()
    editable: bool = False
    audit: str = ""
    description: str = ""


FLOW_COST_CODE = "flow_cost_code"
SCOPE_COST_CODE = "scope_cost_code"

FIELD_PREFIXES: Tuple[FieldPrefix, ...] = (
    FieldPrefix("flow", "Source transaction or flow-level value"),
    FieldPrefix("source", "Raw source artifact or token metadata"),
    FieldPrefix("recognized", "System-recognized local SQL cache values"),
    FieldPrefix("project", "Master or profile project fields"),
    FieldPrefix("vendor", "Master or profile vendor fields"),
    FieldPrefix("scope", "Explanation-of-Scope cost-code fields"),
    FieldPrefix("budget", "Imported project-level budget values"),
    FieldPrefix("contract", "Contract planning and ledger fields"),
    FieldPrefix("labor", "Labor recognition and worker fields"),
    FieldPrefix("report", "Report version and snapshot fields"),
    FieldPrefix("override", "User override of a formula/default"),
    FieldPrefix("audit", "Audit and conflict metadata"),
)
FIELD_PREFIX_BY_KEY: Dict[str, FieldPrefix] = {item.prefix: item for item in FIELD_PREFIXES}


FIELD_DEFINITIONS: Tuple[FieldDefinition, ...] = (
    FieldDefinition(
        "record_key", "Source Record Key", "source", "flow_transactions", ("record_key",)
    ),
    FieldDefinition("source_key", "Data Source", "source", "flow_transactions", ("source_key",)),
    FieldDefinition(
        "source_project_text",
        "Source Project Text",
        "source",
        "flow_transactions",
        ("sw_project_addr", "desc_project_addr"),
    ),
    FieldDefinition(
        "source_project_token",
        "Source Project Token",
        "source",
        "project_mapping",
        ("source_project_token",),
    ),
    FieldDefinition("flow_type", "Flow Type", "flow", "flow_transactions", ("flow_type",)),
    FieldDefinition(
        "request_no", "Request No. / Time", "flow", "flow_transactions", ("request_no",)
    ),
    FieldDefinition("flow_status", "Status", "flow", "flow_transactions", ("status",)),
    FieldDefinition(
        "flow_project_desc",
        "Flow PROJECT Description",
        "flow",
        "flow_transactions",
        ("desc_project",),
    ),
    FieldDefinition(
        "flow_has_attachment", "Has Attachment", "flow", "flow_transactions", ("has_attachment",)
    ),
    FieldDefinition("flow_url", "URL", "flow", "flow_transactions", ("url",)),
    FieldDefinition("flow_ledger_comparison", "Flow / Ledger Comparison", "flow", "financial_ledger"),
    FieldDefinition(
        "flow_attachment_count",
        "Attachment Count",
        "flow",
        "flow_transactions",
        ("attachment_count",),
    ),
    FieldDefinition(
        "flow_reason", "Reason for Payment", "flow", "flow_transactions", ("desc_reason",)
    ),
    FieldDefinition("flow_details", "Details", "flow", "flow_transactions", ("desc_details",)),
    FieldDefinition(
        FLOW_COST_CODE,
        "Flow Cost Code",
        "flow",
        "flow_transactions",
        ("sw_cost_code", "desc_cost_code"),
        True,
        "Audit",
    ),
    FieldDefinition("flow_payer", "Payer", "flow", "flow_transactions", ("payer",)),
    FieldDefinition("flow_payee", "Payee", "flow", "flow_transactions", ("payee",), True, "Audit"),
    FieldDefinition("flow_amount", "Flow Amount", "flow", "flow_transactions", ("amount",)),
    FieldDefinition(
        "flow_split_amount_raw",
        "Raw Flow Split Amount",
        "flow",
        "flow_transactions",
        ("flow_split_amount",),
    ),
    FieldDefinition(
        "flow_sw_split_amount",
        "Software Split Amount",
        "flow",
        "flow_transactions",
        ("sw_split_amount",),
        True,
        "Audit",
    ),
    FieldDefinition(
        "flow_d_door_numbers", "D Door Numbers", "flow", "flow_transactions", ("d_door_numbers",)
    ),
    FieldDefinition(
        "flow_fg_door_numbers", "FG Door Numbers", "flow", "flow_transactions", ("fg_door_numbers",)
    ),
    FieldDefinition(
        "flow_split_row_type", "Split Row Type", "flow", "flow_transactions", ("split_row_type",)
    ),
    FieldDefinition(
        "flow_split_basis", "Split Basis", "flow", "flow_transactions", ("split_basis",)
    ),
    FieldDefinition(
        "flow_remark", "Remark", "flow", "flow_transactions", ("remark",), True, "Audit"
    ),
    FieldDefinition(
        "recognized_project_id",
        "Recognized Project ID",
        "recognized",
        "flow_transactions",
        ("recognized_project_id",),
    ),
    FieldDefinition(
        "recognized_project_name",
        "Recognized Project Name",
        "recognized",
        "flow_transactions",
        ("recognized_project_name",),
    ),
    FieldDefinition(
        "recognized_project_state",
        "Recognized Project State",
        "recognized",
        "flow_transactions",
        ("recognized_project_state",),
    ),
    FieldDefinition(
        "recognized_project_method",
        "Recognized Project Method",
        "recognized",
        "flow_transactions",
        ("recognized_project_method",),
    ),
    FieldDefinition(
        "recognized_project_score",
        "Recognized Project Score",
        "recognized",
        "flow_transactions",
        ("recognized_project_score",),
    ),
    FieldDefinition(
        "recognized_vendor_id",
        "Recognized Vendor ID",
        "recognized",
        "flow_transactions",
        ("recognized_vendor_id",),
    ),
    FieldDefinition(
        "recognized_vendor_name",
        "Recognized Vendor Name",
        "recognized",
        "flow_transactions",
        ("recognized_vendor_name",),
    ),
    FieldDefinition(
        "recognized_vendor_state",
        "Recognized Vendor State",
        "recognized",
        "flow_transactions",
        ("recognized_vendor_state",),
    ),
    FieldDefinition(
        "recognized_vendor_method",
        "Recognized Vendor Method",
        "recognized",
        "flow_transactions",
        ("recognized_vendor_method",),
    ),
    FieldDefinition(
        "recognized_vendor_score",
        "Recognized Vendor Score",
        "recognized",
        "flow_transactions",
        ("recognized_vendor_score",),
    ),
    FieldDefinition("project_id", "Project UID", "project", "project_master", ("project_id",)),
    FieldDefinition(
        "project_number", "Project ID", "project", "project_master", ("project_number",)
    ),
    FieldDefinition("project_name", "Project Name", "project", "project_master", ("project_name",)),
    FieldDefinition(
        "project_type",
        "Project Type",
        "project",
        "project_profile",
        ("project_type",),
        True,
        "Audit",
    ),
    FieldDefinition(
        "project_cost_owner",
        "Cost Owner",
        "project",
        "project_profile",
        ("cost_owner",),
        True,
        "Audit",
    ),
    FieldDefinition(
        "project_latest_progress",
        "Latest Progress",
        "project",
        "project_profile",
        ("latest_progress",),
        True,
        "Audit",
    ),
    FieldDefinition(
        "project_area_type",
        "Area Type",
        "project",
        "project_profile",
        ("area_type",),
        True,
        "Audit",
    ),
    FieldDefinition("project_area", "Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("house_type", "House Type", "project", "project_profile", ("house_type",), True, "Audit"),
    FieldDefinition("floor_count", "Floor Count", "project", "project_profile", ("floor_count",), True, "Audit"),
    FieldDefinition("main_living_area", "Main Living Area", "project", "project_profile", ("main_living_area",), True, "Audit"),
    FieldDefinition("main_floor_1_area", "Main Floor 1 Area", "project", "project_profile", ("main_floor_1_area",), True, "Audit"),
    FieldDefinition("main_floor_2_area", "Main Floor 2 Area", "project", "project_profile", ("main_floor_2_area",), True, "Audit"),
    FieldDefinition("main_garage_area", "Main Garage Area", "project", "project_profile", ("main_garage_area",), True, "Audit"),
    FieldDefinition("main_porch_area", "Main Porch Area", "project", "project_profile", ("main_porch_area",), True, "Audit"),
    FieldDefinition("main_balcony_deck_area", "Main Balcony/Deck Area", "project", "project_profile", ("main_balcony_deck_area",), True, "Audit"),
    FieldDefinition("main_exterior_wall_area", "Main Exterior Wall Area", "project", "project_profile", ("main_exterior_wall_area",), True, "Audit"),
    FieldDefinition("main_roof_area", "Main Roof Area", "project", "project_profile", ("main_roof_area",), True, "Audit"),
    FieldDefinition("adu_living_area", "ADU Living Area", "project", "project_profile", ("adu_living_area",), True, "Audit"),
    FieldDefinition("adu_garage_area", "ADU Garage Area", "project", "project_profile", ("adu_garage_area",), True, "Audit"),
    FieldDefinition("adu_porch_area", "ADU Porch Area", "project", "project_profile", ("adu_porch_area",), True, "Audit"),
    FieldDefinition("adu_balcony_deck_area", "ADU Balcony/Deck Area", "project", "project_profile", ("adu_balcony_deck_area",), True, "Audit"),
    FieldDefinition("main_building_area", "Main Building Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("adu_building_area", "ADU Building Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("building_area", "Building Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("living_area", "Living Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("garage_area", "Garage Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("porch_balcony_deck_area", "Porch/Balcony/Deck Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("exterior_wall_area", "Exterior Wall Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("roof_area", "Roof Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("summary_project_id", "Project ID", "project", "project_master", ("project_id",)),
    FieldDefinition("summary_project_name", "Project Name", "project", "project_master", ("project_name",)),
    FieldDefinition("summary_project_type", "Project Type", "project", "project_profile", ("project_type",), True, "Audit"),
    FieldDefinition("summary_cost_owner", "Cost Owner", "project", "project_profile", ("cost_owner",), True, "Audit"),
    FieldDefinition("summary_latest_progress", "Latest Progress", "project", "project_profile", ("latest_progress",), True, "Audit"),
    FieldDefinition("summary_area_type", "Area Type", "project", "project_profile", ("area_type",), True, "Audit"),
    FieldDefinition("summary_area", "Area", "project", "formula", (), False, "Lineage"),
    FieldDefinition("summary_budget_amount", "Budget Amount", "budget", "budget_rows", ("budget_amount",)),
    FieldDefinition("summary_budget_unit_metric", "Budget Unit Metric", "budget", "formula", (), False, "Lineage"),
    FieldDefinition("summary_incurred_cost", "Incurred Cost", "contract", "formula", (), False, "Lineage"),
    FieldDefinition("summary_pending_cost", "Pending Cost", "override", "project_cost_overrides", ("override_value",), True, "Audit"),
    FieldDefinition("summary_pending_cost_note", "Pending Cost Note", "override", "project_cost_overrides", ("reason",), True, "Audit"),
    FieldDefinition("summary_dynamic_cost", "Dynamic Cost", "budget", "formula", (), False, "Lineage"),
    FieldDefinition("summary_dynamic_unit_metric", "Dynamic Unit Metric", "budget", "formula", (), False, "Lineage"),
    FieldDefinition("summary_budget_overrun", "Budget Overrun", "budget", "formula", (), False, "Lineage"),
    FieldDefinition("summary_paid_amount", "Paid Amount", "flow", "split_rows", ("split_amount",)),
    FieldDefinition("summary_paid_dynamic_ratio", "Paid / Dynamic Ratio", "flow", "formula", (), False, "Lineage"),
    FieldDefinition("summary_remaining_payment", "Remaining Payment", "flow", "formula", (), False, "Lineage"),
    FieldDefinition("vendor_id", "Vendor UID", "vendor", "vendor_master", ("vendor_id",)),
    FieldDefinition(
        "vendor_number", "Vendor ID", "vendor", "vendor_master", ("vendor_number",)
    ),
    FieldDefinition("vendor_name", "Vendor Name", "vendor", "vendor_master", ("vendor_name",)),
    FieldDefinition(
        SCOPE_COST_CODE, "Scope Cost Code", "scope", "scope_master", ("scope_cost_code",)
    ),
    FieldDefinition(
        "scope_description", "Scope Description", "scope", "scope_master", ("description",)
    ),
    FieldDefinition("budget_project_id", "Project ID", "budget", "budget_rows", ("project_id",)),
    FieldDefinition("budget_item", "Item", "budget", "budget_rows", ("item",)),
    FieldDefinition("budget_description", "Description", "budget", "budget_rows", ("description",)),
    FieldDefinition("budget_quantity", "Quantity", "budget", "budget_rows", ("quantity",)),
    FieldDefinition("budget_unit", "Unit", "budget", "budget_rows", ("unit",)),
    FieldDefinition("budget_unit_price", "Unit Price", "budget", "budget_rows", ("unit_price",)),
    FieldDefinition("budget_amount", "Budget", "budget", "budget_rows", ("budget_amount",)),
    FieldDefinition("budget_remark", "Remark", "budget", "budget_rows", ("remark",)),
    FieldDefinition(
        "budget_import_batch_id", "Import Batch", "budget", "budget_rows", ("import_batch_id",)
    ),
    FieldDefinition("contract_no", "Contract No.", "contract", "contract_ledger", ("contract_no",)),
    FieldDefinition(
        "contract_name", "Contract Name", "contract", "contract_ledger", ("contract_name",)
    ),
    FieldDefinition(
        "contract_amount", "Contract Amount", "contract", "contract_ledger", ("contract_amount",)
    ),
    FieldDefinition(
        "contract_split_scope_cost_code",
        "Contract Split Scope Cost Code",
        "contract",
        "contract_ledger_lines",
        ("scope_cost_code",),
    ),
    FieldDefinition(
        "contract_split_amount",
        "Contract Split Amount",
        "contract",
        "contract_ledger_lines",
        ("split_amount",),
    ),
    FieldDefinition(
        "contract_project_id", "Project ID", "contract", "contract_ledger", ("project_id",)
    ),
    FieldDefinition(
        "contract_status", "Contract Status", "contract", "contract_ledger", ("contract_status",)
    ),
    FieldDefinition(
        "contract_kind", "Contract Kind", "contract", "contract_ledger", ("contract_kind",)
    ),
    FieldDefinition("labor_trade", "Labor Trade", "labor", "labor_entries", ("labor_trade",)),
    FieldDefinition("labor_worker_name", "Worker Name", "labor", "labor_entries", ("worker_name",)),
    FieldDefinition(
        "labor_total_hours", "Total Hours", "labor", "labor_entries", ("labor_total_hours",)
    ),
    FieldDefinition(
        "labor_total_cost", "Total Labor Cost", "labor", "labor_entries", ("labor_total_cost",)
    ),
    FieldDefinition(
        "labor_project_name", "Project Name", "labor", "labor_entries", ("project_id",)
    ),
    FieldDefinition("labor_hours", "Hours", "labor", "labor_entries", ("labor_hours",)),
    FieldDefinition(
        "labor_scope_cost_code",
        "Labor Scope Cost Code",
        "labor",
        "labor_entries",
        ("scope_cost_code",),
    ),
    FieldDefinition(
        "labor_flow_cost_code",
        "Labor Flow Cost Code",
        "labor",
        "flow_transactions",
        ("sw_cost_code", "desc_cost_code"),
    ),
    FieldDefinition("labor_state", "Labor State", "labor", "labor_entries", ("labor_state",)),
    FieldDefinition(
        "labor_confidence", "Labor Confidence", "labor", "labor_entries", ("labor_confidence",)
    ),
    FieldDefinition("report_type", "Report Type", "report", "report_versions", ("report_type",)),
    FieldDefinition(
        "report_period_key", "Report Period", "report", "report_versions", ("period_key",)
    ),
    FieldDefinition(
        "report_snapshot", "Report Snapshot", "report", "report_snapshots", ("snapshot_json",)
    ),
    FieldDefinition(
        "override_pending_cost",
        "Pending Cost Override",
        "override",
        "project_cost_overrides",
        ("override_value",),
        True,
        "Audit",
    ),
    FieldDefinition(
        "override_pending_cost_note",
        "Pending Cost Note",
        "override",
        "project_cost_overrides",
        ("reason",),
        True,
        "Audit",
    ),
    FieldDefinition("audit_action", "Audit Action", "audit", "audit_log", ("action",)),
    FieldDefinition("audit_entity_key", "Audit Entity Key", "audit", "audit_log", ("entity_key",)),
    FieldDefinition("audit_field_key", "Audit Field Key", "audit", "audit_log", ("field_key",)),
    FieldDefinition("audit_old_value", "Audit Old Value", "audit", "audit_log", ("old_value",)),
    FieldDefinition("audit_new_value", "Audit New Value", "audit", "audit_log", ("new_value",)),
    FieldDefinition("audit_created_by", "Audit Created By", "audit", "audit_log", ("created_by",)),
    FieldDefinition("audit_created_at", "Audit Created At", "audit", "audit_log", ("created_at",)),
)

FIELD_CATALOG: Dict[str, FieldDefinition] = {field.key: field for field in FIELD_DEFINITIONS}

LEGACY_GRID_FIELD_MAP: Dict[str, str] = {
    "cc_code": SCOPE_COST_CODE,
    "metric_cc_code": SCOPE_COST_CODE,
    "fee_cc_code": SCOPE_COST_CODE,
    "contract_split_subject": "contract_split_scope_cost_code",
    "sw_cost_code": FLOW_COST_CODE,
    "flow_type": "flow_type",
    "request_no": "request_no",
    "flow_url": "flow_url",
    "flow_status": "flow_status",
    "flow_detail": "flow_details",
    "flow_amount": "flow_amount",
    "split_amount": "flow_sw_split_amount",
    "payer": "flow_payer",
    "payee": "flow_payee",
    "project_name": "recognized_project_name",
    "vendor_id": "recognized_vendor_id",
    "supplier_name": "recognized_vendor_name",
    "remark": "flow_remark",
    "bg_item": "budget_item",
    "bg_desc": "budget_description",
    "bg_qty": "budget_quantity",
    "bg_unit": "budget_unit",
    "bg_price": "budget_unit_price",
    "bg_amount": "budget_amount",
    "bg_remark": "budget_remark",
    "contract_name": "contract_name",
    "contract_amount": "contract_amount",
    "contract_split_amount": "contract_split_amount",
    "contract_kind": "contract_kind",
}


def get_field(key: str) -> FieldDefinition:
    return FIELD_CATALOG[key]


def maybe_field(key: str) -> Optional[FieldDefinition]:
    return FIELD_CATALOG.get(key)


def fields_by_prefix(prefix: str) -> List[FieldDefinition]:
    return [field for field in FIELD_DEFINITIONS if field.prefix == prefix]


def physical_columns_for(field_key: str) -> Tuple[str, ...]:
    return get_field(field_key).source_columns


def standard_field_key_for_grid_key(grid_key: str) -> Optional[str]:
    return LEGACY_GRID_FIELD_MAP.get(grid_key)


def validate_field_catalog(fields: Iterable[FieldDefinition] = FIELD_DEFINITIONS) -> List[str]:
    errors: List[str] = []
    seen: set[str] = set()
    for field in fields:
        if field.key in seen:
            errors.append(f"Duplicate field key: {field.key}")
        seen.add(field.key)
        if field.prefix not in FIELD_PREFIX_BY_KEY:
            errors.append(f"Unknown prefix for {field.key}: {field.prefix}")
    return errors

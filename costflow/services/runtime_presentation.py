"""Strict, transport-neutral presentation rows for cloud business snapshots.

The provider, runtime validator, desktop grid, exports, and parity tooling must
all consume this one schema.  The helpers in this module deliberately avoid Qt,
HTTP, database, and ``business_api`` imports so every boundary can reuse the
same normalization and fail-closed validation.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any

from costflow import ui_colors
from costflow.constants import (
    EMPTY_VENDOR_BUCKET_ID,
    LEGACY_EMPTY_VENDOR_LABEL,
    SPLIT_ROW_LEVEL_LABELS,
    UNCATEGORIZED_COST_CODE_BUCKET_ID,
    split_row_type_key,
)
from costflow.cost_code_display import format_cost_code_display
from costflow.cost_logic import area_type_legacy_label
from costflow.dynamic_cost import effective_in_dynamic
from costflow.services.link_opening import normalize_authoritative_url
from costflow.services.off_process_cost import normalised_in_dynamic
from costflow.text_utils import attachment_present, parse_int

RUNTIME_PRESENTATION_SCHEMA = "runtime_presentation.v1"
LEGACY_PRESENTATION_CONTRACT_VERSION = "costflow.view_presentation.v1"
PREVIOUS_PRESENTATION_CONTRACT_VERSION = "costflow.view_presentation.v2"
PRESENTATION_CONTRACT_VERSION = "costflow.view_presentation.v4"
# Display-only algorithm identity; published facts and negotiated wire fields stay unchanged.
DISPLAY_DERIVATION_VERSION = "costflow.display_derivation.v2"
# These authority values, not their visible fallback aliases, bind the existing
# canonical FLOW protocol. Preserve already-present private values, even clears.
FLOW_CANONICAL_SOURCE_FIELDS = (
    "sw_cost_code", "attributed_contract", "recognized_cost_code", "payee",
    "recognized_vendor_name", "project_name", "recognized_project_name",
)
SUPPORTED_PRESENTATION_CONTRACT_VERSIONS = frozenset(
    {LEGACY_PRESENTATION_CONTRACT_VERSION, PREVIOUS_PRESENTATION_CONTRACT_VERSION,
     "costflow.view_presentation.v3", PRESENTATION_CONTRACT_VERSION}
)
RUNTIME_PRESENTATION_STATES = frozenset(
    {"ready", "verified_empty", "building", "incomplete", "failed"}
)

_CONTRACT_AWARD_STATUS_TRANSLATION_KEYS = {
    key: f"domain.contract.award_status.{key}"
    for key in ("won", "reviewing", "lost", "unknown")
}


def contract_award_status_translation_key(value: Any) -> str:
    """Return the translation key for a structured contract status enum.

    Arbitrary contract text is deliberately not translated.  Returning an
    empty key lets callers preserve any business value that is not one of the
    product-owned status tokens.
    """

    from .contract_award_status import award_category

    return _CONTRACT_AWARD_STATUS_TRANSLATION_KEYS.get(award_category(value, unknown=""), "")

COST_CODE_DISPLAY_FIELDS = (
    "cc_code",
    "cc_desc_zh",
    "bg_item",
    "bg_desc",
    "bg_qty",
    "bg_unit",
    "bg_price",
    "bg_amount",
    "bg_remark",
    "subject_dynamic_cost",
    "subject_incurred_dynamic_cost",
    "subject_unincurred_dynamic_cost",
    "subject_unincurred_remark",
    "subject_budget_overrun",
    "subject_budget_surplus",
    "subject_contract_names",
    "subject_contract_amount",
    "attributed_contract",
    "sw_cost_code",
    "recognized_cost_code",
    "flow_detail",
    "flow_amount",
    "split_amount",
    "include_in_dynamic",
    "payer",
    "payee",
    "recognized_vendor_name",
    "project_name",
    "recognized_project_name",
    "flow_type",
    "request_no",
    "flow_ledger_comparison",
    "flow_url",
    "flow_status",
    "attachment",
    "split_row_type",
    "split_basis",
    "remark",
    "adjustment_log",
    "download_info",
)

FEE_CATEGORY_DISPLAY_FIELDS = (
    "fee_category",
    "fee_cc_code",
    "fee_cc_desc_zh",
    "fee_budget_amount",
    "fee_incurred_dynamic_cost",
    "fee_unincurred_dynamic_cost",
    "fee_dynamic_cost",
    "fee_budget_overrun",
    "fee_budget_surplus",
    "fee_notes",
)

FEE_CATEGORY_UNALLOCATED_FIELDS = (
    "fee_unincurred_dynamic_cost",
    "fee_dynamic_cost",
    "fee_budget_overrun",
    "fee_budget_surplus",
)


@dataclass(frozen=True)
class ViewPresentationContract:
    """One transport-neutral contract shared by API, grid, footer, and export."""

    view_key: str
    scope_kind: str
    display_fields: tuple[str, ...] = ()
    widget_fields: tuple[str, ...] = ()
    row_kind_fields: tuple[tuple[str, tuple[str, ...]], ...] = ()
    field_aliases: tuple[tuple[str, tuple[str, ...]], ...] = ()
    empty_policy: str = "verified_query"
    nonempty_fields: tuple[str, ...] = ()
    computed_fields: tuple[str, ...] = ()
    link_fields: tuple[str, ...] = ()
    # Device-local filtering roles.  These are deliberately not serialized in
    # ``presentation_contract_payload``: they describe how the current client
    # may filter already-verified rows without changing the released wire
    # contract or asking the server to re-project data.
    project_name_fields: tuple[str, ...] = ()
    flow_source_field: str = ""
    flow_status_field: str = ""


_COST_SUMMARY_FIELDS = (
    "summary_project_id",
    "summary_project_name",
    "summary_project_type",
    "summary_cost_owner",
    "summary_latest_progress",
    "summary_area_type",
    "summary_area",
    "summary_budget_amount",
    "summary_budget_unit_metric",
    "summary_dynamic_cost",
    "summary_dynamic_unit_metric",
    "summary_incurred_cost",
    "summary_pending_cost",
    "summary_pending_cost_note",
    "summary_budget_overrun",
    "summary_budget_surplus",
    "summary_paid_amount",
    "summary_paid_dynamic_ratio",
    "summary_remaining_payment",
)
_PROJECT_INFO_FIELDS = (
    "project_info_project_id",
    "project_info_project_name",
    "project_info_project_type",
    "project_info_cost_owner",
    "project_info_latest_progress",
    "project_info_area_type",
    "project_info_house_type",
    "project_info_floor_count",
    "project_info_plot_area",
    "project_info_building_area",
    "project_info_main_building_area",
    "project_info_adu_building_area",
    "project_info_living_area",
    "project_info_main_living_area",
    "project_info_main_floor_1_area",
    "project_info_main_floor_2_area",
    "project_info_main_floor_3_area",
    "project_info_main_garage_area",
    "project_info_main_porch_area",
    "project_info_main_balcony_deck_area",
    "project_info_main_exterior_wall_area",
    "project_info_main_roof_area",
    "project_info_adu_living_area",
    "project_info_adu_garage_area",
    "project_info_adu_porch_area",
    "project_info_adu_balcony_deck_area",
    "project_info_adu_exterior_wall_area",
    "project_info_adu_roof_area",
    "project_info_garage_area",
    "project_info_porch_balcony_deck_area",
    "project_info_exterior_wall_area",
    "project_info_roof_area",
    "project_info_show_in_cost_summary",
    "project_info_is_sub_row",
)
_SUPPLIER_FIELDS = ("vendor_id", "supplier_name", "vendor_scope_of_work", "vendor_scope_cost_codes", "split_amount")
_METRICS_FIELDS = (
    "metric_cc_code",
    "metric_cc_desc",
    "metric_cc_desc_zh",
    "metric_qty",
    "metric_unit",
    "metric_area_type",
    "metric_area",
    "metric_budget_amount",
    "budget_unit_metric",
    "metric_dynamic_cost",
    "dynamic_unit_metric",
    "budget_area_metric",
    "dynamic_area_metric",
)
_COST_CODE_DICT_FIELDS = (
    "ccd_code",
    "ccd_desc",
    "ccd_desc_zh",
    "ccd_scope_en",
    "ccd_scope_zh",
)
_CONTRACT_HEADER_FIELDS = (
    "led_seq",
    "led_projects",
    "led_scope",
    "led_vendor_name",
    "led_recognized_vendor",
    "led_contracting_method",
    "led_contract_amount",
    "led_award_status",
    "led_signed_date",
    "led_remark",
    "led_preview_link",
    "led_download_link",
)
_CONTRACT_LINE_FIELDS = (
    "led_split_project",
    "led_scope_code",
    "led_scope_split_amount",
)
_CONTRACT_LEDGER_FIELDS = (
    *_CONTRACT_HEADER_FIELDS[:9],
    *_CONTRACT_LINE_FIELDS,
    *_CONTRACT_HEADER_FIELDS[9:],
)
_OFF_PROCESS_FIELDS = (
    "op_project",
    "op_attributed_contract",
    "op_cost_code",
    "op_amount",
    "op_paid_amount",
    "op_cost_item",
    "op_cost_desc",
    "op_payee",
    "op_pay_date",
    "op_include_dynamic",
)
_PROJECT_BUDGET_WIDGET_FIELDS = (
    "schema_version",
    "project_id",
    "project_ids",
    "versions",
    "tabs",
    "current_version_id",
    "current_version",
    "current_versions",
    "summary",
)
_PAYMENT_WIDGET_FIELDS = (
    "schema_version",
    "granularity",
    "timelines",
    "timelines_by_granularity",
    "desc_by_code",
    "project_names",
    "amounts_by_project",
    "combined_by_code",
    "all_codes",
    "budget_total_by_project",
    "incurred_total_by_project",
    "semantic_contract_version",
    "amount_cost_code_keys_by_project",
)
_METRICS_WIDGET_FIELDS = (
    "schema_version",
    "building",
    "benchmark",
    "contract",
    "available_benchmarks",
    "semantic_contract_version",
    "available_benchmark_keys",
)
_COST_REPORT_WIDGET_FIELDS = (
    "schema_version",
    "snapshots",
    "capture_action",
    "history_action",
    "export_authority",
)

_FIELD_ALIASES = {
    "project_info": (
        ("project_info_project_id", ("project_number",)),
        ("project_info_project_name", ("project_name",)),
        ("project_info_cost_owner", ("project_cost_owner", "cost_owner")),
        ("project_info_latest_progress", ("project_latest_progress", "latest_progress")),
        ("project_info_is_sub_row", ("is_sub_row",)),
    ),
    "cost_code": (
        ("cc_code", ("scope_cost_code",)),
        ("cc_desc_zh", ("cost_code_description_zh",)),
        ("flow_detail", ("flow_details", "desc_details")),
        ("recognized_cost_code", ("flow_cost_code",)),
    ),
    "flow": (
        ("recognized_cost_code", ("flow_cost_code", "scope_cost_code")),
        ("flow_detail", ("flow_details", "desc_details")),
        ("attachment", ("url",)),
    ),
    "supplier": (
        ("supplier_name", ("vendor_name",)),
        ("vendor_scope_of_work", ("scope_of_work",)),
        ("vendor_scope_cost_codes", ("scope_cost_codes",)),
    ),
    "fee_category": (
        ("fee_cc_code", ("scope_cost_code",)),
        ("fee_cc_desc_zh", ("cost_code_description_zh",)),
    ),
    "cost_code_dict": (
        ("ccd_code", ("code",)),
        ("ccd_desc", ("description",)),
        ("ccd_desc_zh", ("desc_zh",)),
        ("ccd_scope_en", ("scope_en",)),
        ("ccd_scope_zh", ("scope_zh",)),
    ),
    "contract_ledger": (
        ("led_seq", ("sequence",)),
        ("led_projects", ("project_name",)),
        ("led_scope", ("contract_name",)),
        ("led_vendor_name", ("vendor_name",)),
        ("led_recognized_vendor", ("recognized_vendor_name",)),
        ("led_split_project", ("project_name",)),
        ("led_scope_code", ("scope_cost_code",)),
        ("led_scope_split_amount", ("split_amount",)),
    ),

    "off_process_cost": (
        ("op_project", ("project_name",)),
        ("op_cost_code", ("cost_code",)),
        ("op_paid_amount", ("paid_amount",)),
        ("op_include_dynamic", ("include_in_dynamic",)),
    ),
}

VIEW_PRESENTATION_CONTRACTS = MappingProxyType(
    {
        contract.view_key: contract
        for contract in (
            ViewPresentationContract(
                "cost_summary_detail", "project_only",
                ("csd_sequence", "csd_code", "csd_budget", "csd_cost", "csd_difference", "csd_rate",
                 "csd_building_budget", "csd_building_cost", "csd_building_difference",
                 "csd_living_budget", "csd_living_cost", "csd_living_difference"),
            ),
            ViewPresentationContract(
                "cost_summary",
                "project_or_org",
                _COST_SUMMARY_FIELDS,
                empty_policy="verified_query",
                nonempty_fields=("summary_project_id", "summary_project_name"),
                computed_fields=tuple(
                    field for field in _COST_SUMMARY_FIELDS if "amount" in field or "cost" in field
                ),
                project_name_fields=("summary_project_name",),
            ),
            ViewPresentationContract(
                "project_info",
                "project_or_org",
                _PROJECT_INFO_FIELDS,
                field_aliases=_FIELD_ALIASES["project_info"],
                empty_policy="catalog_empty_only",
                nonempty_fields=("project_info_project_name",),
                project_name_fields=("project_info_project_name",),
            ),
            ViewPresentationContract(
                "cost_code",
                "project_or_org",
                COST_CODE_DISPLAY_FIELDS,
                field_aliases=_FIELD_ALIASES["cost_code"],
                empty_policy="catalog_empty_only",
                nonempty_fields=("cc_code",),
                project_name_fields=("project_name", "recognized_project_name"),
            ),
            ViewPresentationContract(
                "flow",
                "project_or_org",
                tuple(field for field in COST_CODE_DISPLAY_FIELDS[17:] if field != "flow_ledger_comparison"),
                field_aliases=_FIELD_ALIASES["flow"],
                project_name_fields=("project_name", "recognized_project_name"),
                flow_source_field="flow_type",
                flow_status_field="flow_status",
            ),
            ViewPresentationContract(
                "supplier",
                "project_or_org",
                _SUPPLIER_FIELDS,
                field_aliases=_FIELD_ALIASES["supplier"],
                # Confirmed rows have a vendor_id; legitimate unmatched rows
                # intentionally do not.  Both identities must retain the
                # authoritative supplier/payee name.
                nonempty_fields=("supplier_name",),
            ),
            ViewPresentationContract(
                "metrics",
                "global",
                widget_fields=_METRICS_WIDGET_FIELDS,
                empty_policy="catalog_empty_only",
            ),
            ViewPresentationContract(
                "fee_category",
                "project_or_org",
                FEE_CATEGORY_DISPLAY_FIELDS,
                field_aliases=_FIELD_ALIASES["fee_category"],
                # The shipping presenter intentionally hides categories whose
                # complete dynamic-cost scope is zero.  A source-complete,
                # revision-bound query can therefore be authoritatively empty
                # even while the company cost-code catalog is populated.
                empty_policy="verified_query",
                nonempty_fields=("fee_category",),
            ),
            ViewPresentationContract(
                "cost_code_dict",
                "global",
                _COST_CODE_DICT_FIELDS,
                field_aliases=_FIELD_ALIASES["cost_code_dict"],
                empty_policy="never",
                nonempty_fields=("ccd_code",),
            ),
            ViewPresentationContract(
                "project_budget", "project_or_org", widget_fields=_PROJECT_BUDGET_WIDGET_FIELDS
            ),
            ViewPresentationContract(
                "contract_ledger",
                "project_or_org",
                _CONTRACT_LEDGER_FIELDS,
                row_kind_fields=(
                    ("contract", _CONTRACT_HEADER_FIELDS),
                    ("line", _CONTRACT_LINE_FIELDS),
                ),
                field_aliases=_FIELD_ALIASES["contract_ledger"],
                link_fields=("led_preview_link", "led_download_link"),
                project_name_fields=("led_projects", "led_split_project"),
            ),
            ViewPresentationContract(
                "payment", "project_or_org", widget_fields=_PAYMENT_WIDGET_FIELDS
            ),
            ViewPresentationContract(
                "cost_report", "project_or_org", widget_fields=_COST_REPORT_WIDGET_FIELDS
            ),
            ViewPresentationContract(
                "off_process_cost",
                "project_or_org",
                _OFF_PROCESS_FIELDS,
                field_aliases=_FIELD_ALIASES["off_process_cost"],
                nonempty_fields=("op_project",),
                project_name_fields=("op_project",),
            ),
        )
    }
)


def view_presentation_contract(view_key: str) -> ViewPresentationContract | None:
    return VIEW_PRESENTATION_CONTRACTS.get(str(view_key or "").strip())


def presentation_filter_values(
    view_key: str,
    values: Mapping[str, Any],
) -> dict[str, Any]:
    """Return only contract-declared values safe for local row filtering."""

    contract = view_presentation_contract(view_key)
    if contract is None:
        return {"project_names": (), "flow_source": "", "flow_status": ""}
    project_names = tuple(
        dict.fromkeys(
            value
            for field in contract.project_name_fields
            if (value := _text(values.get(field)))
        )
    )
    return {
        "project_names": project_names,
        "flow_source": (
            _text(values.get(contract.flow_source_field))
            if contract.flow_source_field
            else ""
        ),
        "flow_status": (
            _text(values.get(contract.flow_status_field))
            if contract.flow_status_field
            else ""
        ),
    }


def presentation_widget_fields(
    view_key: str,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
) -> tuple[str, ...]:
    """Return the exact widget field set for one negotiated wire contract."""

    version = _presentation_contract_version(presentation_contract_version)
    contract = view_presentation_contract(view_key)
    fields = tuple(contract.widget_fields) if contract is not None else ()
    if version == LEGACY_PRESENTATION_CONTRACT_VERSION:
        legacy_only = {
            "payment": frozenset(
                {"semantic_contract_version", "amount_cost_code_keys_by_project"}
            ),
            "metrics": frozenset(
                {"semantic_contract_version", "available_benchmark_keys"}
            ),
        }.get(str(view_key or "").strip(), frozenset())
        fields = tuple(field for field in fields if field not in legacy_only)
    return fields


def _wire_nonempty_fields(
    view_key: str,
    contract: ViewPresentationContract | None,
    presentation_contract_version: str,
) -> tuple[str, ...]:
    """Keep the released v1 contract shape without weakening canonical validation."""
    if contract is None:
        return ()
    if (
        _presentation_contract_version(presentation_contract_version)
        == LEGACY_PRESENTATION_CONTRACT_VERSION
        and str(view_key or "").strip() == "supplier"
    ):
        return ("vendor_id",)
    return tuple(contract.nonempty_fields)


def presentation_contract_payload(
    view_key: str,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
) -> dict[str, Any]:
    version = _presentation_contract_version(presentation_contract_version)
    contract = view_presentation_contract(view_key)
    widget_fields = presentation_widget_fields(view_key, version)
    wire_nonempty_fields = _wire_nonempty_fields(view_key, contract, version)
    display_fields = tuple(contract.display_fields) if contract is not None else ()
    aliases = dict(contract.field_aliases) if contract is not None else {}
    if contract is not None and contract.view_key == "off_process_cost":
        # Existing desktops compare the complete wire contract for equality.
        # This column already has a grid, value formatter and mutation route,
        # but shipped contract versions omitted it. Keep their wire identity
        # while the local registry accurately describes the visible columns.
        display_fields = tuple(field for field in display_fields if field != "op_attributed_contract")
    if version in {LEGACY_PRESENTATION_CONTRACT_VERSION, PREVIOUS_PRESENTATION_CONTRACT_VERSION}:
        display_fields = tuple(field for field in display_fields if field not in {"flow_url", "flow_ledger_comparison"})
        if view_key == "cost_code":
            aliases["recognized_cost_code"] = ("flow_cost_code", "scope_cost_code")
    if version != PRESENTATION_CONTRACT_VERSION:
        display_fields = tuple(field for field in display_fields if field != "vendor_scope_cost_codes")
        aliases.pop("vendor_scope_cost_codes", None)
    return {
        "version": version,
        "view_key": str(view_key or "").strip(),
        "scope_kind": contract.scope_kind if contract is not None else "internal",
        "display_fields": list(display_fields),
        "widget_fields": list(widget_fields),
        "row_kind_fields": (
            {row_kind: list(fields) for row_kind, fields in contract.row_kind_fields}
            if contract is not None
            else {}
        ),
        "field_aliases": (
            {canonical: list(fields) for canonical, fields in aliases.items()}
            if contract is not None
            else {}
        ),
        "required_fields": list(display_fields),
        "optional_value_fields": (
            [
                field
                for field in display_fields
                if field not in wire_nonempty_fields
            ]
            if contract is not None
            else []
        ),
        "nonempty_fields": list(wire_nonempty_fields),
        "computed_fields": list(contract.computed_fields) if contract is not None else [],
        "link_fields": list(contract.link_fields) if contract is not None else [],
        "title_key": f"view.{str(view_key or '').strip()}.title",
        "column_title_keys": (
            {field: f"column.{field}" for field in display_fields}
            if contract is not None
            else {}
        ),
        "empty_policy": (
            "catalog_empty_only"
            if version == LEGACY_PRESENTATION_CONTRACT_VERSION
            and str(view_key or "").strip() == "fee_category"
            else contract.empty_policy
            if contract is not None
            else "internal"
        ),
    }


def missing_presentation_requirements(
    view_key: str,
    rows: Sequence[Mapping[str, Any]],
    presentation: Mapping[str, Any],
    native: Mapping[str, Any] | None = None,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
) -> tuple[str, ...]:
    """Return stable missing-field identifiers without interpreting business values."""

    contract = view_presentation_contract(view_key)
    if contract is None:
        return ()
    missing: set[str] = set()
    by_kind = dict(contract.row_kind_fields)
    for row in rows:
        values = row.get("values")
        if not isinstance(values, Mapping):
            missing.add("rows.values")
            continue
        row_kind = str(row.get("row_kind") or values.get("row_kind") or "").strip()
        required = by_kind.get(row_kind, contract.display_fields)
        missing.update(f"rows.{field}" for field in required if field not in values)
        missing.update(
            f"rows.{field}.empty"
            for field in contract.nonempty_fields
            if field in required and _presentation_value_is_empty(values.get(field))
        )
    widget_fields = presentation_widget_fields(
        view_key, presentation_contract_version
    )
    if widget_fields:
        widget = presentation.get("widget_payload")
        if not isinstance(widget, Mapping):
            missing.add("presentation.widget_payload")
        else:
            missing.update(
                f"widget.{field}" for field in widget_fields if field not in widget
            )
    native = native or {}
    if native.get("source_complete") is not True:
        missing.add("source.incomplete")
    expected_projects = _expected_project_ids(native)
    actual_projects = _row_project_ids(view_key, rows)
    if contract.scope_kind == "project_only" and len(expected_projects) != 1:
        missing.add("scope.single_project_required")
    if contract.scope_kind == "project_or_org" and not (
        "project_ids" in native or str(native.get("project_id") or "").strip()
    ):
        missing.add("scope.projects")
    if expected_projects:
        evidence = presentation.get("authority_evidence")
        project_counts = (
            evidence.get("project_row_counts") if isinstance(evidence, Mapping) else None
        )
        if not isinstance(project_counts, Mapping) or set(project_counts) != set(
            expected_projects
        ):
            missing.add("scope.project_completion_evidence")
    if int(native.get("scope_unidentified_row_count") or 0) > 0:
        missing.add("scope.unidentified_rows")
    if int(native.get("scope_excluded_row_count") or 0) > 0:
        missing.add("scope.rows_outside_active_catalog")
    coverage_projects = expected_projects
    if view_key == "cost_summary" and "eligible_project_ids" in native:
        coverage_projects = tuple(
            sorted(
                {
                    str(value or "").strip()
                    for value in native.get("eligible_project_ids") or ()
                    if str(value or "").strip()
                }
            )
        )
        if not set(coverage_projects).issubset(set(expected_projects)):
            missing.add("scope.eligible_projects_outside_requested_scope")
    if view_key in {"cost_summary", "project_info"} and actual_projects != set(
        coverage_projects
    ):
        missing.add("scope.project_coverage")
    if view_key in {"flow", "off_process_cost", "project_budget", "cost_report"} and not (
        actual_projects <= set(expected_projects)
    ):
        missing.add("scope.row_outside_requested_projects")
    if view_key in {"cost_code", "fee_category"}:
        revisions = native.get("component_revisions")
        if not isinstance(revisions, Mapping):
            missing.add("source.component_revisions")
        else:
            if int(revisions.get("project_count") or 0) != len(expected_projects):
                missing.add("source.project_coverage")
            if int(revisions.get("cost_code_count") or 0) <= 0:
                missing.add("source.cost_code_dict.empty")
    if view_key in {"supplier", "metrics"}:
        revisions = native.get("component_revisions")
        if not isinstance(revisions, Mapping):
            missing.add("source.component_revisions")
        elif int(revisions.get("project_count") or 0) != len(expected_projects):
            missing.add("source.project_coverage")
    if view_key == "contract_ledger":
        header_ids = {
            str(row.get("entity_id") or row.get("row_key") or "").strip()
            for row in rows
            if str((row.get("values") or {}).get("row_kind") or row.get("row_kind") or "")
            == "contract"
        }
        for row in rows:
            values = row.get("values") or {}
            if str(values.get("row_kind") or row.get("row_kind") or "") != "line":
                continue
            if str(values.get("contract_id") or "").strip() not in header_ids:
                missing.add("rows.contract_block_orphan")
                break
    missing.update(
        _widget_consistency_requirements(view_key, rows=rows, presentation=presentation)
    )
    return tuple(sorted(missing))


def _presentation_value_is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return not value
    return False


def presentation_state(
    native: Mapping[str, Any],
    *,
    total_count: int,
    missing_requirements: Sequence[str],
) -> tuple[str, tuple[str, ...]]:
    """Resolve an explicit or derived state while keeping missing evidence observable."""

    missing = {
        str(value or "").strip()
        for value in (*missing_requirements, *(native.get("missing_requirements") or ()))
        if str(value or "").strip()
    }
    requested = str(native.get("state") or native.get("presentation_state") or "").strip()
    if requested and requested not in RUNTIME_PRESENTATION_STATES:
        missing.add("state.invalid")
        return "incomplete", tuple(sorted(missing))
    if requested in {"building", "failed"}:
        missing.add("projection.pending" if requested == "building" else "projection.failed")
        return requested, tuple(sorted(missing))
    if missing or requested == "incomplete":
        if requested == "incomplete" and not missing:
            missing.add("presentation.incomplete")
        return "incomplete", tuple(sorted(missing))
    if requested == "verified_empty" and total_count != 0:
        return "incomplete", ("state.count_mismatch",)
    if requested == "ready":
        if total_count == 0:
            return "incomplete", ("state.count_mismatch",)
        return "ready", ()
    if total_count:
        return "ready", ()
    if native.get("empty_authority_verified") is not True:
        return "incomplete", ("empty.authority_unverified",)
    view = str(native.get("view_key") or "")
    contract = view_presentation_contract(view)
    if (contract is None and view in {"source_metadata", "ai_cost_analysis"}
            and native.get("source_complete") is True):
        return "verified_empty", ()
    empty_policy = contract.empty_policy if contract is not None else "never"
    if empty_policy == "never":
        return "incomplete", ("empty.not_allowed",)
    if empty_policy == "catalog_empty_only" and _expected_project_ids(native):
        # Metrics are published for the financial catalog. A disabled project
        # still belongs to the source directory and can have many FLOW rows.
        if view == "metrics" and native.get("source_complete") is True:
            from .scope_status_summary import (
                ScopeStatusSummaryError,
                validate_flow_only_status_summary,
            )

            summary = native.get("scope_status_summary")
            if isinstance(summary, Mapping) and summary.get("view_key") == view:
                try:
                    status = validate_flow_only_status_summary(
                        summary, scope_key=native.get("project_id") or "__org__",
                        flow_revision=summary.get("flow_projection_revision"), view_key=view,
                    )
                except ScopeStatusSummaryError:
                    pass
                else:
                    if tuple(status["scope"]["authorized_project_ids"]) == _expected_project_ids(native):
                        return "verified_empty", ()
        return "incomplete", ("empty.active_scope_missing_rows",)
    return "verified_empty", ()


def semantic_presentation_total_count(
    view_key: str,
    rows: Sequence[Mapping[str, Any]],
    presentation: Mapping[str, Any],
) -> int:
    """Return the user-visible authority count for one normalized snapshot.

    Composite widgets normally count their normalized transport rows.  Payment
    is the deliberate exception: it presents one column per authoritative
    project while carrying no grid rows, so its count is the project-name map.
    Keeping this rule here lets the provider and both desktop validators reject
    the same malformed count instead of broadly exempting every widget view.
    """

    if str(view_key or "").strip() == "payment":
        widget = presentation.get("widget_payload")
        project_names = widget.get("project_names") if isinstance(widget, Mapping) else None
        if isinstance(project_names, Mapping):
            return len(project_names)
    return len(rows)


def _expected_project_ids(native: Mapping[str, Any]) -> tuple[str, ...]:
    projects = tuple(
        sorted(
            {
                str(value or "").strip()
                for value in native.get("project_ids") or ()
                if str(value or "").strip()
            }
        )
    )
    project_id = str(native.get("project_id") or "").strip()
    if not projects and project_id and project_id != "__org__":
        return (project_id,)
    return projects


def _row_project_ids(
    view_key: str, rows: Sequence[Mapping[str, Any]]
) -> set[str]:
    field_by_view = {
        "cost_summary": "summary_project_id",
        "project_info": "project_id",
        "flow": "recognized_project_id",
        "off_process_cost": "project_id",
        "project_budget": "project_id",
        "cost_report": "project_id",
    }
    field = field_by_view.get(view_key)
    if field is None:
        return set()
    project_ids: set[str] = set()
    for row in rows:
        if view_key in {"cost_summary", "project_info"}:
            row_key = str(row.get("row_key") or "").strip()
            if row_key:
                project_ids.add(row_key)
                continue
        values = row.get("values")
        if not isinstance(values, Mapping):
            continue
        value = str(values.get(field) or "").strip()
        if value:
            project_ids.add(value)
    return project_ids


def _widget_consistency_requirements(
    view_key: str,
    *,
    rows: Sequence[Mapping[str, Any]],
    presentation: Mapping[str, Any],
) -> set[str]:
    widget = presentation.get("widget_payload")
    if not isinstance(widget, Mapping):
        return set()
    missing: set[str] = set()
    if view_key == "project_budget":
        versions = widget.get("versions")
        tabs = widget.get("tabs")
        if not isinstance(versions, list) or len(versions) != len(rows):
            missing.add("widget.versions.row_count")
        if not isinstance(tabs, list):
            missing.add("widget.tabs")
        if not rows and (
            widget.get("current_version") is not None
            or str(widget.get("current_version_id") or "").strip()
        ):
            missing.add("widget.current_version.without_versions")
    elif view_key == "cost_report":
        snapshots = widget.get("snapshots")
        if not isinstance(snapshots, list) or len(snapshots) != len(rows):
            missing.add("widget.snapshots.row_count")
    elif view_key == "metrics":
        for table_name in ("building", "benchmark", "contract"):
            table = widget.get(table_name)
            if not isinstance(table, Mapping):
                missing.add(f"widget.{table_name}.table")
                continue
            for field in ("columns", "rows", "group_labels", "mid_labels", "project_meta"):
                if field not in table:
                    missing.add(f"widget.{table_name}.{field}")
    elif view_key == "payment":
        for field in (
            "timelines",
            "timelines_by_granularity",
            "desc_by_code",
            "project_names",
            "amounts_by_project",
            "combined_by_code",
            "budget_total_by_project",
            "incurred_total_by_project",
        ):
            if not isinstance(widget.get(field), Mapping):
                missing.add(f"widget.{field}.type")
        if not isinstance(widget.get("all_codes"), list):
            missing.add("widget.all_codes.type")
        expected_projects = set(_expected_project_ids(presentation.get("metadata") or {}))
        project_names = widget.get("project_names")
        if isinstance(project_names, Mapping) and set(project_names) != expected_projects:
            missing.add("widget.project_coverage")
    return missing


COST_CODE_SHARED_COLUMNS = frozenset(
    {
        "cc_code",
        "cc_desc_zh",
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_unincurred_remark",
        "subject_budget_overrun",
        "subject_budget_surplus",
        "subject_contract_names",
        "subject_contract_amount",
    }
)
COST_CODE_SOURCE_SHARED_COLUMNS = frozenset(
    {
        "attachment",
        "download_info",
        "flow_detail",
        "flow_status",
        "flow_type",
        "flow_url",
        "payee",
        "payer",
        "request_no",
    }
)
COST_CODE_BUDGET_SPAN_FIELDS = frozenset(
    {"bg_item", "bg_desc", "bg_qty", "bg_unit", "bg_price", "bg_amount", "bg_remark"}
)
COST_CODE_FOOTER_FIELDS = frozenset(
    {
        "bg_amount",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
        "subject_contract_amount",
    }
)

PRESENTATION_STRUCTURE_FIELDS = (
    "row_kind",
    "source_key",
    "record_key",
    "row_id",
    "record_id",
    "level",
    "is_group",
    "cost_code_level",
    "parent_row_key",
    "merge_group",
    "shared_columns",
    "span_overrides",
    "default_collapsed",
    "footer_own",
)

_STRUCTURAL_VIEWS = frozenset({"cost_code", "fee_category"})


class RuntimePresentationError(ValueError):
    """A runtime row cannot be published without changing its meaning."""


def normalize_runtime_presentation_row(
    view_key: str,
    *,
    row_key: str,
    raw: Mapping[str, Any],
    values: Mapping[str, Any],
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return top-level presentation fields and complete display values."""

    clean_view = str(view_key or "").strip()
    normalized_values = dict(values)
    if (
        clean_view == "supplier"
        and str(raw.get("group_key") or "").strip() == "empty:"
        and _missing_alias_value(normalized_values.get("supplier_name"))
    ):
        normalized_values["supplier_name"] = (
            LEGACY_EMPTY_VENDOR_LABEL
            if _presentation_contract_version(presentation_contract_version)
            == LEGACY_PRESENTATION_CONTRACT_VERSION
            else EMPTY_VENDOR_BUCKET_ID
        )
    contract = view_presentation_contract(clean_view)
    if contract is not None:
        for canonical, aliases in contract.field_aliases:
            current = normalized_values.get(canonical)
            if not _missing_alias_value(current):
                continue
            for alias in aliases:
                candidate = normalized_values.get(alias)
                if _missing_alias_value(candidate):
                    continue
                normalized_values[canonical] = candidate
                break
    if clean_view == "project_info":
        if "project_number" in normalized_values:
            normalized_values["project_info_project_id"] = normalized_values["project_number"] or ""
        else:
            normalized_values.setdefault("project_info_project_id", "")
    if clean_view in {"cost_code", "flow"}:
        # ``attachment`` is the released wire name for the authoritative URL,
        # but the visible cell is deliberately rendered as a localized
        # yes/no/count value below.  Preserve the validated URL under an
        # dedicated link column before that presentation rewrite.
        # Existing 2.2.3 clients keep consuming ``attachment`` unchanged while
        # current clients can dispatch the exact persisted link without parsing
        # the display text or reopening an imported workbook.
        flow_url = normalize_authoritative_url(
            normalized_values.get("flow_url")
            or normalized_values.get("url")
            or normalized_values.get("attachment")
        )
        if flow_url:
            normalized_values["flow_url"] = flow_url
    if clean_view == "flow":
        # The visible FLOW aliases below intentionally combine or fall back
        # across several source fields.  Keep the unmodified authority beside
        # those display values so a paged desktop client can reconstruct the
        # server's canonical full-content hash without applying presentation
        # aliases a second time.  These additive private keys are not visible
        # columns and do not change the released display wire.
        for field in FLOW_CANONICAL_SOURCE_FIELDS:
            normalized_values.setdefault(
                f"_source_{field}",
                normalized_values.get(field, ""),
            )
    if clean_view == "cost_code":
        normalized_values.update(
            cost_code_display_aliases(
                normalized_values,
                presentation_contract_version=presentation_contract_version,
            )
        )
    elif clean_view == "flow":
        normalized_values.update(
            flow_display_aliases(
                normalized_values,
                presentation_contract_version=presentation_contract_version,
            )
        )
    elif clean_view == "fee_category":
        normalized_values.update(fee_category_display_aliases(normalized_values))
    elif clean_view == "cost_code_dict":
        code = _text(normalized_values.get("code") or normalized_values.get("ccd_code"))
        description = _text(
            normalized_values.get("description") or normalized_values.get("ccd_desc")
        )
        normalized_values["ccd_code"] = _cost_code_with_english(code, description)
    elif clean_view == "contract_ledger":
        if "effective_award_status" in normalized_values:
            normalized_values["led_award_status"] = normalized_values["effective_award_status"]
        scope_code = _text(normalized_values.get("scope_cost_code"))
        description = _text(normalized_values.get("scope_cost_code_description"))
        visible_field = "led_scope_code"
        if scope_code:
            normalized_values[visible_field] = _cost_code_with_english(
                scope_code,
                description,
            )
    elif clean_view == "off_process_cost":
        code = _text(normalized_values.get("cost_code"))
        description = _text(normalized_values.get("cost_code_description"))
        normalized_values["op_cost_code"] = _cost_code_with_english(code, description)
        normalized_values["op_attributed_contract"] = _contract_attribution_alias(normalized_values)
    if (
        _presentation_contract_version(presentation_contract_version)
        == LEGACY_PRESENTATION_CONTRACT_VERSION
    ):
        _apply_legacy_runtime_display_aliases(clean_view, normalized_values)

    structural = clean_view in _STRUCTURAL_VIEWS
    if structural:
        missing = [
            field
            for field in PRESENTATION_STRUCTURE_FIELDS
            if field not in raw and field not in normalized_values
        ]
        if missing:
            raise RuntimePresentationError(
                "runtime presentation structure is incomplete: " + ", ".join(sorted(missing))
            )

    source_key = _text(_lookup(raw, normalized_values, "source_key"))
    record_key = _text(_lookup(raw, normalized_values, "record_key"))
    source_row_id = _text(_lookup(raw, normalized_values, "row_id")) or str(row_key)
    record_id = _integer(
        _lookup(raw, normalized_values, "record_id"),
        default=-1,
        field="record_id",
    )
    level = _integer(
        _lookup(raw, normalized_values, "level"),
        default=0,
        field="level",
    )
    cost_code_level = _integer(
        _lookup(raw, normalized_values, "cost_code_level"),
        default=0,
        field="cost_code_level",
    )
    shared_columns = _string_list(
        _lookup(raw, normalized_values, "shared_columns", ()),
        field="shared_columns",
    )
    span_overrides = _string_mapping(
        _lookup(raw, normalized_values, "span_overrides", {}),
        field="span_overrides",
    )
    footer_own = _number_mapping(
        _lookup(raw, normalized_values, "footer_own", {}),
        field="footer_own",
    )
    cell_backgrounds = _string_mapping(
        _lookup(raw, normalized_values, "cell_backgrounds", {}),
        field="cell_backgrounds",
    )
    cell_fg = _string_mapping(
        _lookup(raw, normalized_values, "cell_fg", {}),
        field="cell_fg",
    )
    cell_bold = _string_list(
        _lookup(raw, normalized_values, "cell_bold", ()),
        field="cell_bold",
    )
    tooltips = _object_mapping(
        _lookup(raw, normalized_values, "tooltips", {}),
        field="tooltips",
    )
    background, cell_backgrounds, cell_fg, cell_bold, tooltips = (
        _runtime_style_defaults(
            clean_view,
            raw=raw,
            values=normalized_values,
            background=_text(_lookup(raw, normalized_values, "background")),
            cell_backgrounds=cell_backgrounds,
            cell_fg=cell_fg,
            cell_bold=cell_bold,
            tooltips=tooltips,
        )
    )
    structure = {
        "presentation_schema_version": RUNTIME_PRESENTATION_SCHEMA,
        "row_kind": _text(_lookup(raw, normalized_values, "row_kind")),
        "source_key": source_key,
        "record_key": record_key,
        "row_id": source_row_id,
        "record_id": record_id,
        "level": level,
        "is_group": bool(_lookup(raw, normalized_values, "is_group", False)),
        "cost_code_level": cost_code_level,
        "parent_row_key": _text(_lookup(raw, normalized_values, "parent_row_key")),
        "merge_group": _text(_lookup(raw, normalized_values, "merge_group")),
        "shared_columns": shared_columns,
        "span_overrides": span_overrides,
        "default_collapsed": bool(_lookup(raw, normalized_values, "default_collapsed", False)),
        "footer_own": footer_own,
        "background": background,
        "cell_backgrounds": cell_backgrounds,
        "cell_fg": cell_fg,
        "cell_bold": cell_bold,
        "tooltips": tooltips,
    }
    normalized_values.update({field: structure[field] for field in PRESENTATION_STRUCTURE_FIELDS})
    return structure, normalized_values


def _door_only_name(value: Any) -> bool:
    return re.fullmatch(r"\d+[a-z]?", unicodedata.normalize("NFKC", _text(value)).casefold()) is not None


def _runtime_style_defaults(
    view_key: str,
    *,
    raw: Mapping[str, Any],
    values: Mapping[str, Any],
    background: str,
    cell_backgrounds: dict[str, str],
    cell_fg: dict[str, str],
    cell_bold: list[str],
    tooltips: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, str], list[str], dict[str, Any]]:
    """Fill transport-neutral visual semantics without changing business values.

    The source/API contract owns hierarchy and recognition state.  The desktop
    merely renders these stable style values, so cloud and local presentations
    cannot silently diverge.  Explicit upstream styles always win.
    """

    clean_background = str(background or "").strip()
    backgrounds = dict(cell_backgrounds)
    foregrounds = dict(cell_fg)
    bold = list(cell_bold)
    tips = dict(tooltips)
    if view_key in {"flow", "cost_code"}:
        # Older published snapshots may carry recognition styles on the source
        # field. Source text has no matching state; review belongs to the leaf's
        # recognized code, even while showing a previously cached snapshot.
        backgrounds.pop("sw_cost_code", None)
        tips.pop("sw_cost_code", None)

    def value(*keys: str) -> Any:
        for key in keys:
            if key in values:
                return values.get(key)
            if key in raw:
                return raw.get(key)
        return None

    def tip(field: str, message_key: str) -> None:
        tips.setdefault(field, {"message_key": message_key, "params": {}})

    def cost_code_unmatched(code: Any, description: Any) -> bool:
        return format_cost_code_display(code, description).unmatched

    if view_key == "flow":
        level = _integer(value("level"), default=0, field="level")
        if not clean_background:
            clean_background = {
                0: ui_colors.LEVEL_L0,
                1: ui_colors.LEVEL_L1,
                2: ui_colors.LEVEL_L2,
                3: ui_colors.LEVEL_L3,
            }.get(level, ui_colors.LEVEL_L0)

        if level in (0, 2, 3):
            project_state = _text(value("recognized_project_state"))
            project_id = _text(value("recognized_project_id"))
            project_name = _text(value("recognized_project_name"))
            if project_state == "user":
                backgrounds.setdefault("recognized_project_name", ui_colors.USER_MODIFIED)
                tip("recognized_project_name", "grid.tooltip.project.user_confirmed")
            elif project_state == "suggested" and not _door_only_name(value("project_name")):
                backgrounds.setdefault("recognized_project_name", ui_colors.RECOGNITION_UNMATCHED)
                tip("recognized_project_name", "grid.tooltip.project.suggested")
            elif not project_id and not project_name and project_state != "ambiguous":
                backgrounds.setdefault("recognized_project_name", ui_colors.RECOGNITION_EMPTY)
                tip("recognized_project_name", "grid.tooltip.project.empty")
            elif project_state in {"ambiguous", "unmatched"} or not project_id:
                backgrounds.setdefault("recognized_project_name", ui_colors.RECOGNITION_UNMATCHED)
                tip("recognized_project_name", "grid.tooltip.project.unmatched")

            cost_state = _text(value("recognized_cost_code_state"))
            recognized_cost_code = _text(
                value("recognized_cost_code_key", "recognized_cost_code")
            )
            recognized_description = _text(value("recognized_cost_code_description"))
            source_cost_code = _text(value("flow_cost_code", "cost_code", "sw_cost_code"))
            if (
                cost_state in {"ambiguous", "unmatched"}
                or not recognized_cost_code
                or cost_code_unmatched(
                    recognized_cost_code,
                    recognized_description,
                )
            ) and (source_cost_code or recognized_cost_code):
                backgrounds.setdefault("recognized_cost_code", ui_colors.RECOGNITION_UNMATCHED)
                tip("recognized_cost_code", "grid.tooltip.cost_code.unmatched")
            elif cost_state == "user":
                backgrounds.setdefault("recognized_cost_code", ui_colors.USER_MODIFIED)
                tip("recognized_cost_code", "grid.tooltip.cost_code.user_confirmed")

            vendor_state = _text(value("recognized_vendor_state", "vendor_state"))
            vendor_id = _text(value("recognized_vendor_id", "vendor_id"))
            vendor_name = _text(value("recognized_vendor_name", "vendor_name"))
            payee = _text(value("payee", "raw_payee"))
            if vendor_state == "user":
                backgrounds.setdefault("recognized_vendor_name", ui_colors.USER_MODIFIED)
                tip("recognized_vendor_name", "grid.tooltip.vendor.user_confirmed")
            elif vendor_state == "suggested":
                backgrounds.setdefault("recognized_vendor_name", ui_colors.RECOGNITION_UNMATCHED)
                tip("recognized_vendor_name", "grid.tooltip.vendor.suggested")
            elif not vendor_name and not payee:
                backgrounds.setdefault("recognized_vendor_name", ui_colors.RECOGNITION_EMPTY)
                tip("recognized_vendor_name", "grid.tooltip.vendor.empty")
            elif not vendor_id:
                backgrounds.setdefault("recognized_vendor_name", ui_colors.RECOGNITION_UNMATCHED)
                tip("recognized_vendor_name", "grid.tooltip.vendor.unmatched")

        warning_flags = _text(value("warning_flags")).casefold()
        from costflow.services.contract_override_state import contract_restore_reason

        pending_reason = contract_restore_reason(value("warning_flags"))
        if pending_reason:
            backgrounds["attributed_contract"] = ui_colors.WARN
            tips["attributed_contract"] = {
                "message_key": "grid.tooltip.contract.pending_restore", "params": {}}
        from costflow.services.original_form_input_summary import source_total_changed
        if source_total_changed(value("warning_flags")):
            backgrounds["split_amount"] = ui_colors.WARN
            tips["split_amount"] = {"message_key": "grid.tooltip.original_form.source_total_changed", "params": {}}
        if "legacy_manual_amount_unknown" in warning_flags:
            backgrounds["split_amount"] = ui_colors.WARN
            tips.setdefault("split_amount", {"message_key": "grid.tooltip.cell.user_modified",
                                             "params": {"legacy_amount_origin": True}})
        if "manual_split_total_mismatch:" in warning_flags:
            import re

            difference = re.search(r"manual_split_total_mismatch:([-\d.]+):([-\d.]+):([-\d.]+)", warning_flags)
            if difference:
                tips["split_amount"] = {"message_key": "grid.tooltip.split.flow_total_mismatch", "params": {
                    "flow_amount": difference[1], "split_total": difference[2], "difference": difference[3]}}
        if any(
            flag in warning_flags
            for flag in ("cost_code_count_mismatch", "unknown_cost_code")
        ):
            backgrounds["recognized_cost_code"] = ui_colors.WARN
        if any(
            flag in warning_flags
            for flag in (
                "split_amount_total_mismatch",
                "amount_assumed_average",
                "amount_needs_user",
                "legacy_manual_amount_unknown",
            )
        ):
            backgrounds["split_amount"] = ui_colors.WARN

    elif view_key == "cost_code":
        row_kind = _text(value("row_kind"))
        scope_code = _text(value("scope_cost_code", "scope_cost_code_key"))
        scope_description = _text(value("cost_code_description"))
        if row_kind == "header":
            if bool(value("incurred_manual_active")):
                backgrounds["subject_incurred_dynamic_cost"] = ui_colors.WARN
                tips["subject_incurred_dynamic_cost"] = {
                    "message_key": "grid.tooltip.incurred_manual",
                    "params": {"automatic": value("automatic_incurred_amount")},
                }
            if scope_code != UNCATEGORIZED_COST_CODE_BUCKET_ID and cost_code_unmatched(
                scope_code,
                scope_description,
            ):
                backgrounds.setdefault("cc_code", ui_colors.RECOGNITION_UNMATCHED)
                tip("cc_code", "grid.tooltip.cost_code.unmatched")
            pending_level = _integer(
                value("cost_code_level"),
                default=0,
                field="cost_code_level",
            )
            if bool(value("pending_children_mismatch")) and pending_level in {1, 2}:
                pending_key = "subject_unincurred_dynamic_cost"
                backgrounds[pending_key] = ui_colors.WARN
                tips[pending_key] = {
                    "message_key": f"grid.tooltip.pending_children_mismatch.l{pending_level}",
                    "params": {},
                }
        elif row_kind == "detail":
            recognized_code = _text(
                value("recognized_cost_code_key", "recognized_cost_code")
            )
            recognized_description = _text(value("recognized_cost_code_description"))
            recognized_state = _text(value("recognized_cost_code_state"))
            if recognized_code and (
                recognized_state in {"ambiguous", "unmatched"}
                or cost_code_unmatched(recognized_code, recognized_description)
            ):
                backgrounds.setdefault(
                    "recognized_cost_code", ui_colors.RECOGNITION_UNMATCHED
                )
                tip("recognized_cost_code", "grid.tooltip.cost_code.unmatched")
            elif recognized_state == "user":
                backgrounds.setdefault("recognized_cost_code", ui_colors.USER_MODIFIED)
                tip("recognized_cost_code", "grid.tooltip.cost_code.user_confirmed")

    elif view_key == "fee_category":
        if _text(value("row_kind")) == "detail" and cost_code_unmatched(
            value("scope_cost_code", "scope_cost_code_key"),
            value("cost_code_description"),
        ):
            backgrounds.setdefault("fee_cc_code", ui_colors.RECOGNITION_UNMATCHED)
            tip("fee_cc_code", "grid.tooltip.cost_code.unmatched")
        for field in (
            "fee_unincurred_dynamic_cost",
            "fee_dynamic_cost",
            "fee_budget_overrun",
            "fee_budget_surplus",
        ):
            tip(field, "grid.tooltip.fee_category.unallocated_financial")

    elif view_key == "cost_code_dict":
        if cost_code_unmatched(
            value("code", "ccd_code"),
            value("description", "ccd_desc"),
        ):
            backgrounds.setdefault("ccd_code", ui_colors.RECOGNITION_UNMATCHED)
            tip("ccd_code", "grid.tooltip.cost_code.unmatched")

    elif view_key == "off_process_cost":
        if cost_code_unmatched(
            value("cost_code", "op_cost_code"),
            value("cost_code_description"),
        ):
            backgrounds.setdefault("op_cost_code", ui_colors.RECOGNITION_UNMATCHED)
            tip("op_cost_code", "grid.tooltip.cost_code.unmatched")

    elif view_key == "cost_summary_detail":
        for field in ("csd_rate", "csd_building_budget", "csd_building_cost", "csd_building_difference",
                      "csd_living_budget", "csd_living_cost", "csd_living_difference"):
            if value(field) is None:
                tip(field, "summary_detail.zero_budget" if field == "csd_rate" else "summary_detail.area_missing")
        if value("unclassified"):
            backgrounds.setdefault("csd_code", ui_colors.RECOGNITION_UNMATCHED)
            tip("csd_code", "summary_detail.unclassified_note")
    elif view_key == "cost_summary":
        if not clean_background:
            clean_background = (
                ui_colors.UNCONFIRMED_BG
                if _text(value("section")) == "unconfirmed"
                else ui_colors.LEVEL_L0
            )
        for field in ("summary_project_id", "summary_project_name"):
            if field not in bold:
                bold.append(field)
        if _text(value("section")) == "unconfirmed":
            foregrounds.setdefault("summary_project_name", ui_colors.UNCONFIRMED_FG)
            tip("summary_project_name", "grid.tooltip.project.unconfirmed")

    elif view_key == "supplier":
        notes = value("retirement_notes") or []
        if isinstance(notes, list):
            conflicts = [note for note in notes if isinstance(note, dict) and note.get("conflicts")]
            if conflicts:
                details = "\n".join(
                    f"{note.get('worker_name', '')} | {note.get('labor_trade', '')} | {note.get('cost_code', '')}"
                    for note in conflicts
                )
                for field in ("supplier_name", "vendor_scope_of_work", "vendor_scope_cost_codes"):
                    backgrounds.setdefault(field, ui_colors.RECOGNITION_UNMATCHED)
                    tips.setdefault(field, {"message_key": "grid.tooltip.supplier.retirement_conflict",
                                             "params": {"details": details}})

    elif view_key == "project_info":
        clean_background = clean_background or ui_colors.LEVEL_L0
        for field in ("project_info_project_id", "project_info_project_name"):
            if field not in bold:
                bold.append(field)

    elif view_key == "contract_ledger":
        row_kind = _text(value("row_kind"))
        clean_background = clean_background or (
            ui_colors.LEVEL_L1 if row_kind == "contract" else ui_colors.LEVEL_L0
        )
        if row_kind == "contract":
            if value("file_details_pending") in {"project", "existing_lines"}:
                tip("led_contract_amount", "grid.tooltip.contract.file_details_pending")
            for field in (
                "led_seq",
                "led_projects",
                "led_scope",
                "led_vendor_name",
                "led_contract_amount",
            ):
                if field not in bold:
                    bold.append(field)
            vendor_state = _text(value("recognized_vendor_state"))
            vendor_name = _text(value("recognized_vendor_name", "vendor_name"))
            if vendor_state == "user":
                backgrounds.setdefault("led_recognized_vendor", ui_colors.USER_MODIFIED)
                tip("led_recognized_vendor", "grid.tooltip.vendor.user_confirmed")
            elif vendor_state == "suggested":
                backgrounds.setdefault("led_recognized_vendor", ui_colors.RECOGNITION_UNMATCHED)
                tip("led_recognized_vendor", "grid.tooltip.vendor.suggested")
            elif not vendor_name:
                backgrounds.setdefault("led_recognized_vendor", ui_colors.RECOGNITION_EMPTY)
                tip("led_recognized_vendor", "grid.tooltip.vendor.empty")
            elif vendor_state in {"ambiguous", "unmatched"}:
                backgrounds.setdefault(
                    "led_recognized_vendor", ui_colors.RECOGNITION_UNMATCHED
                )
                tip("led_recognized_vendor", "grid.tooltip.vendor.unmatched")
        elif isinstance(value("file_cost_code_pending"), Mapping):
            backgrounds.setdefault("led_scope_code", ui_colors.RECOGNITION_UNMATCHED)
            tips["led_scope_code"] = {
                "message_key": "grid.tooltip.contract.file_code_pending",
                "params": value("file_cost_code_pending"),
            }
        elif cost_code_unmatched(
            value("scope_cost_code"),
            value("scope_cost_code_description"),
        ):
            backgrounds.setdefault("led_scope_code", ui_colors.RECOGNITION_UNMATCHED)
            tip("led_scope_code", "grid.tooltip.cost_code.unmatched")


    return clean_background, backgrounds, foregrounds, bold, tips


def flow_display_aliases(
    values: Mapping[str, Any],
    *,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
) -> dict[str, Any]:
    """Return the exact visible FLOW cells derived by the desktop presenter."""

    aliases = cost_code_display_aliases(
        values,
        presentation_contract_version=presentation_contract_version,
        _flow_only=True,
    )
    return {field: aliases[field] for field in COST_CODE_DISPLAY_FIELDS[17:] if field != "flow_ledger_comparison"}


def _recognized_project_display(values: Mapping[str, Any]) -> str:
    return _text(values.get("recognized_project_name"))


def _recognized_vendor_display(values: Mapping[str, Any]) -> str:
    name = _text(values.get("recognized_vendor_name", values.get("vendor_name")))
    state = _text(values.get("recognized_vendor_state") or values.get("vendor_state"))
    raw = _text(values.get("raw_payee") or values.get("payee"))
    if values.get("vendor_recognition_schema_version") in ("vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16") or values.get("recognized_vendor_method") == "invalid_payee":
        return name
    if state == "user":
        if values.get("vendor_recognition_schema_version") == "vendor_names.v7" or values.get("recognized_vendor_method"):
            return name
        return name or raw
    if (values.get("recognized_vendor_id") or values.get("vendor_id")
            or values.get("vendor_recognition_schema_version") == "vendor_names.v7"
            or values.get("recognized_vendor_method") == "original_name"):
        return name or raw
    if "raw_payee" in values or "payee" in values:
        return raw
    return name


def _effective_in_dynamic_token(values: Mapping[str, Any]) -> str:
    if values.get("_include_in_dynamic_resolved") is True:
        # Native FLOW already resolves the leaf override before the source
        # override/status rule. Keep the source field for provenance only.
        resolved = values.get("include_in_dynamic")
        if not isinstance(resolved, str) or resolved not in {"yes", "no"}:
            raise ValueError("resolved dynamic-cost flag is invalid")
        return resolved
    override = values.get(
        "_source_include_in_dynamic",
        values.get("include_in_dynamic"),
    )
    return (
        "yes"
        if effective_in_dynamic(
            values.get("flow_type"),
            values.get("flow_status") or values.get("status"),
            override,
        )
        else "no"
    )


def _legacy_yes_no(value: Any) -> str:
    if value is None or not str(value).strip():
        return ""
    return normalised_in_dynamic(value)


def _legacy_sub_row(value: Any) -> str:
    if isinstance(value, bool):
        return "子行" if value else ""
    normalized = str(value or "").strip().casefold()
    return "子行" if normalized in {"true", "yes", "1", "子行", "sub", "sub_row"} else ""


def _apply_legacy_runtime_display_aliases(
    view_key: str,
    values: dict[str, Any],
) -> None:
    """Restore the released 2.2.3 display literals at the v1 wire boundary."""

    if view_key == "project_info":
        values["project_info_is_sub_row"] = _legacy_sub_row(
            values.get("project_info_is_sub_row")
        )
        values["project_info_area_type"] = area_type_legacy_label(
            values.get("project_info_area_type")
        )
        values["project_info_show_in_cost_summary"] = _legacy_yes_no(
            values.get("project_info_show_in_cost_summary")
        )
    elif view_key == "cost_summary":
        values["summary_area_type"] = area_type_legacy_label(
            values.get("summary_area_type")
        )
    elif view_key == "off_process_cost":
        values["op_include_dynamic"] = _legacy_yes_no(
            values.get("op_include_dynamic")
        )


def validate_runtime_presentation_rows(
    view_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    allow_external_parents: bool = False,
    preserve_verified: bool = False,
    copy_rows: bool = True,
) -> Sequence[Mapping[str, Any]]:
    """Validate identities and hierarchy for one ordered snapshot page.

    A producer owning freshly normalized rows may disable copying. Every
    validation still runs; the input sequence is returned without mutation.
    This does not confer the immutable-store guarantee of preserve_verified.
    """

    from .flow_column_values import FlowColumnValues
    from .flow_row_store import FlowRowStore, FlowValueDict

    clean_view = str(view_key or "").strip()
    if preserve_verified and (clean_view != "flow" or not isinstance(rows, FlowRowStore)):
        raise RuntimePresentationError("retained validation requires a complete immutable FLOW store")
    normalized: list[dict[str, Any]] = []
    seen_row_keys: set[str] = set()
    seen_source_row_ids: set[tuple[str, str]] = set()
    seen_entities: set[tuple[str, str]] = set()
    source_by_record_id: dict[int, tuple[str, str]] = {}
    record_id_by_source: dict[tuple[str, str], int] = {}
    by_row_key: dict[str, dict[str, Any]] = {}

    for raw_row in rows:
        row = raw_row
        row_key = _text(row.get("row_key"))
        if not row_key or row_key in seen_row_keys:
            raise RuntimePresentationError("runtime presentation row_key is missing or duplicated")
        seen_row_keys.add(row_key)
        values = row.get("values")
        if not isinstance(values, Mapping):
            raise RuntimePresentationError("runtime presentation values are malformed")
        if row.get("presentation_schema_version") != RUNTIME_PRESENTATION_SCHEMA:
            raise RuntimePresentationError("runtime presentation schema is unsupported")

        for field in PRESENTATION_STRUCTURE_FIELDS:
            if field not in row or field not in values:
                raise RuntimePresentationError(f"runtime presentation field {field!r} is missing")
            actual, mirrored = row[field], values[field]
            canonical = _canonical_structure_value(field, actual)
            # Owned normalization and shared profiles alias these exact values.
            # Validate the object once; divergent mirrors still require comparison.
            if actual is not mirrored and canonical != _canonical_structure_value(field, mirrored):
                raise RuntimePresentationError(
                    f"runtime presentation field {field!r} conflicts with values"
                )

        source_key = _text(row["source_key"])
        record_key = _text(row["record_key"])
        if bool(source_key) != bool(record_key):
            raise RuntimePresentationError("runtime presentation source identity is incomplete")
        source_row_id = _text(row["row_id"])
        source_row_parent = _text(row["parent_row_key"]) if clean_view == "cost_code" else ""
        source_row_identity = (source_row_parent, source_row_id)
        if not source_row_id or source_row_identity in seen_source_row_ids:
            raise RuntimePresentationError(
                "runtime presentation source row identity is missing or duplicated"
            )
        seen_source_row_ids.add(source_row_identity)

        entity = (_text(row.get("entity_type")), _text(row.get("entity_id")))
        if not all(entity) or entity in seen_entities:
            raise RuntimePresentationError(
                "runtime presentation entity identity is missing or duplicated"
            )
        seen_entities.add(entity)

        record_id = _integer(row["record_id"], default=-1, field="record_id")
        level = _integer(row["level"], default=0, field="level")
        cost_code_level = _integer(
            row["cost_code_level"],
            default=0,
            field="cost_code_level",
        )
        if level < 0 or level > 3 or cost_code_level < 0 or cost_code_level > 4:
            raise RuntimePresentationError("runtime presentation level is invalid")
        if source_key:
            identity = (source_key, record_key)
            prior_record_id = record_id_by_source.setdefault(identity, record_id)
            if prior_record_id != record_id:
                raise RuntimePresentationError(
                    "runtime presentation source identity maps to multiple record_ids"
                )
            if record_id >= 0:
                prior_identity = source_by_record_id.setdefault(record_id, identity)
                if prior_identity != identity:
                    raise RuntimePresentationError(
                        "runtime presentation record_id maps to multiple source identities"
                    )

        parent_key = _text(row["parent_row_key"])
        if parent_key:
            if parent_key == row_key or (
                parent_key not in by_row_key and not allow_external_parents
            ):
                raise RuntimePresentationError("runtime presentation parent must precede its child")

        if preserve_verified or not copy_rows:
            normalized_row = row
        else:
            normalized_row = dict(row)
            normalized_row["values"] = values if isinstance(values, (FlowValueDict, FlowColumnValues)) else dict(values)
            normalized.append(normalized_row)
        by_row_key[row_key] = normalized_row

        if clean_view == "cost_code":
            _validate_cost_code_row(normalized_row, by_row_key)
        elif clean_view == "fee_category":
            _validate_fee_category_row(normalized_row, by_row_key)

    return rows if preserve_verified or not copy_rows else tuple(normalized)


def _contract_attribution_alias(values: Mapping[str, Any]) -> str:
    if "contract_ids" in values:
        from costflow.services.contract_display import attributed_contract_text

        return attributed_contract_text(values)
    return _text(values.get("attributed_contract"))


def cost_code_display_aliases(
    values: Mapping[str, Any],
    *,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
    _flow_only: bool = False,
) -> dict[str, Any]:
    """Return the complete Cost Code desktop display contract."""

    from costflow.services.contract_display import published_allocation_basis

    displayed_basis = published_allocation_basis(values)
    if (
        _presentation_contract_version(presentation_contract_version)
        == LEGACY_PRESENTATION_CONTRACT_VERSION
    ):
        return _legacy_cost_code_display_aliases({**values, "split_basis": displayed_basis})

    recognized_authority = values.get(
        "recognized_cost_code_key",
        values.get("_source_recognized_cost_code", values.get("recognized_cost_code")),
    )
    explicitly_cleared = (
        values.get("recognized_cost_code_state") in {"user", "manual_override"}
        and not _text(recognized_authority)
    )
    if values.get("_exact_p1_display") is True:
        aliases = {field: values.get(field, "") for field in (COST_CODE_DISPLAY_FIELDS[17:] if _flow_only else COST_CODE_DISPLAY_FIELDS)}
        aliases["split_basis"] = displayed_basis
        if "contract_ids" in values:
            from costflow.services.contract_display import attributed_contract_text

            aliases["attributed_contract"] = attributed_contract_text(values)
        scope_code = _text(values.get("scope_cost_code") or values.get("scope_cost_code_key"))
        scope_description = _text(values.get("cost_code_description"))
        if not _flow_only and scope_code and scope_code != UNCATEGORIZED_COST_CODE_BUCKET_ID:
            aliases["cc_code"] = _cost_code_with_english(
                scope_code,
                scope_description,
            )
        if _text(values.get("row_kind")) == "detail":
            flow_code = raw_flow_cost_code(values)
            recognized_code = _text(
                values.get("recognized_cost_code_key")
                or values.get("_source_recognized_cost_code")
                or values.get("recognized_cost_code")
                or flow_code
            )
            recognized_description = _text(
                values.get("recognized_cost_code_description")
            )
            aliases["sw_cost_code"] = flow_code
            if explicitly_cleared:
                aliases["recognized_cost_code"] = ""
            elif recognized_code:
                aliases["recognized_cost_code"] = _cost_code_with_english(
                    recognized_code,
                    recognized_description,
                )
            detail_parts = (
                _text(values.get("flow_reason") or values.get("desc_reason")),
                _text(values.get("flow_details") or values.get("desc_details")),
                _text(values.get("flow_project") or values.get("desc_project")),
            )
            aliases["flow_detail"] = "\n".join(item for item in detail_parts if item)
            aliases["include_in_dynamic"] = _effective_in_dynamic_token(values)
            attachment_hint = values.get("has_attachment")
            if not attachment_hint and _text(values.get("_source_attachment")):
                attachment_hint = True
            aliases["attachment"] = (
                "yes"
                if attachment_present(attachment_hint, values.get("attachment_count"))
                else "no"
            )
            aliases["split_row_type"] = split_row_type_key(
                _integer(values.get("level"), default=0, field="level")
            )
        else:
            aliases["recognized_cost_code"] = ""
            aliases["sw_cost_code"] = ""
        aliases["flow_url"] = normalize_authoritative_url(values.get("flow_url") or values.get("url") or values.get("attachment")) if _text(values.get("row_kind")) == "detail" else ""
        return aliases

    code = _text(values.get("scope_cost_code"))
    description = _text(values.get("cost_code_description"))
    flow_reason = _text(values.get("flow_reason") or values.get("desc_reason"))
    flow_details = _text(values.get("flow_details") or values.get("desc_details"))
    flow_project = _text(values.get("flow_project") or values.get("desc_project"))
    flow_code = raw_flow_cost_code(values)
    recognized_code = (
        _text(values.get("recognized_cost_code"))
        if "recognized_cost_code" in values
        else _text(values.get("flow_cost_code") or values.get("scope_cost_code"))
    )
    recognized_description = _text(
        values.get("recognized_cost_code_description")
        or description
    )
    flow_code_display = flow_code
    recognized_code_display = (
        "" if explicitly_cleared else (
            _cost_code_with_english(recognized_code, recognized_description)
            if recognized_code
            else flow_code_display
        )
    )
    detail_parts = [flow_reason, flow_details, flow_project]
    is_detail = _text(values.get("row_kind")) == "detail"
    level = _integer(values.get("level"), default=0, field="level")
    attachment_hint = values.get("has_attachment")
    if not attachment_hint and _text(values.get("attachment") or values.get("url")):
        attachment_hint = True
    subject_aliases = {} if _flow_only else {
        "cc_code": _text(values.get("cc_code"))
        or " ".join(item for item in (code, description) if item),
        "cc_desc_zh": _text(values.get("cc_desc_zh") or values.get("cost_code_description_zh")),
        "bg_item": values.get("bg_item", ""),
        "bg_desc": values.get("bg_desc", ""),
        "bg_qty": values.get("bg_qty", ""),
        "bg_unit": values.get("bg_unit", ""),
        "bg_price": values.get("bg_price", ""),
        "bg_amount": values.get("bg_amount", ""),
        "bg_remark": values.get("bg_remark", ""),
        "subject_dynamic_cost": values.get("subject_dynamic_cost", ""),
        "subject_incurred_dynamic_cost": values.get("subject_incurred_dynamic_cost", ""),
        "subject_unincurred_dynamic_cost": values.get("subject_unincurred_dynamic_cost", ""),
        "subject_unincurred_remark": values.get("subject_unincurred_remark", ""),
        "subject_budget_overrun": values.get("subject_budget_overrun", ""),
        "subject_budget_surplus": values.get("subject_budget_surplus", ""),
        "subject_contract_names": values.get("subject_contract_names", ""),
        "subject_contract_amount": values.get("subject_contract_amount", ""),
    }
    aliases = {
        **subject_aliases,
        "attributed_contract": _contract_attribution_alias(values),
        "sw_cost_code": flow_code_display,
        "recognized_cost_code": recognized_code_display if is_detail else "",
        "flow_detail": _text(values.get("flow_detail"))
        or "\n".join(item for item in detail_parts if item),
        "flow_amount": values.get("flow_amount", ""),
        "split_amount": values.get("split_amount", ""),
        "include_in_dynamic": (
            _effective_in_dynamic_token(values)
            if is_detail
            else values.get("include_in_dynamic", "")
        ),
        "payer": values.get("payer", ""),
        "payee": values.get("payee", "") if values.get("vendor_recognition_schema_version") in ("vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16") else values.get("payee") or values.get("vendor_name", ""),
        "recognized_vendor_name": _recognized_vendor_display(values),
        "project_name": values.get("project_name", ""),
        "recognized_project_name": _recognized_project_display(values),
        "flow_type": values.get("flow_type", ""),
        "request_no": values.get("request_no", ""),
        "flow_status": values.get("flow_status", ""),
        "attachment": (
            "yes"
            if is_detail
            and attachment_present(attachment_hint, values.get("attachment_count"))
            else "no"
            if is_detail
            else values.get("attachment") or values.get("url", "")
        ),
        "split_row_type": (
            split_row_type_key(level) if is_detail else values.get("split_row_type", "")
        ),
        "split_basis": displayed_basis,
        "remark": values.get("remark", ""),
        "adjustment_log": values.get("adjustment_log", ""),
        "download_info": (
            values.get("download_info") or "0 / —" if is_detail else values.get("download_info", "")
        ),
    }
    aliases["flow_url"] = normalize_authoritative_url(values.get("flow_url") or values.get("url") or values.get("attachment")) if is_detail else ""
    fields = COST_CODE_DISPLAY_FIELDS[17:] if _flow_only else COST_CODE_DISPLAY_FIELDS
    return {field: aliases.get(field, "") for field in fields}


def raw_flow_cost_code(values: Mapping[str, Any]) -> str:
    """Return the first supplied source field verbatim, including an empty value."""
    for field in ("flow_cost_code", "_source_sw_cost_code", "sw_cost_code"):
        if field in values:
            value = values[field]
            return "" if value is None else str(value)
    return ""


def _legacy_cost_code_display_aliases(values: Mapping[str, Any]) -> dict[str, Any]:
    """Reproduce the released 2.2.3 display wire for an unnegotiated client."""

    if values.get("_exact_p1_display") is True:
        aliases = {field: values.get(field, "") for field in COST_CODE_DISPLAY_FIELDS}
        if _text(values.get("row_kind")) == "detail":
            detail_parts = [
                f"【原因】{value}"
                for value in [_text(values.get("flow_reason") or values.get("desc_reason"))]
                if value
            ]
            flow_details = _text(values.get("flow_details") or values.get("desc_details"))
            flow_project = _text(values.get("flow_project") or values.get("desc_project"))
            if flow_details:
                detail_parts.append(f"【明细】{flow_details}")
            if flow_project:
                detail_parts.append(f"【归属】{flow_project}")
            if detail_parts:
                aliases["flow_detail"] = "\n".join(detail_parts)
            aliases["include_in_dynamic"] = normalised_in_dynamic(
                _effective_in_dynamic_token(values)
            )
            attachment_hint = values.get("has_attachment")
            if not attachment_hint and _text(values.get("_source_attachment")):
                attachment_hint = True
            attachment_count = parse_int(values.get("attachment_count"))
            aliases["attachment"] = (
                f"有/{attachment_count}"
                if attachment_count > 0
                else "有"
                if attachment_present(attachment_hint, attachment_count)
                else "无"
            )
            level = _integer(values.get("level"), default=0, field="level")
            aliases["split_row_type"] = (
                SPLIT_ROW_LEVEL_LABELS[level]
                if 0 <= level < len(SPLIT_ROW_LEVEL_LABELS)
                else aliases.get("split_row_type", "")
            )
        return aliases

    code = _text(values.get("scope_cost_code"))
    description = _text(values.get("cost_code_description"))
    flow_reason = _text(values.get("flow_reason") or values.get("desc_reason"))
    flow_details = _text(values.get("flow_details") or values.get("desc_details"))
    flow_project = _text(values.get("flow_project") or values.get("desc_project"))
    flow_code = _text(
        values.get("flow_cost_code")
        or values.get("sw_cost_code")
        or values.get("cost_code")
    )
    flow_description = _text(values.get("flow_cost_code_description"))
    recognized_code = (
        _text(values.get("recognized_cost_code"))
        if "recognized_cost_code" in values
        else _text(values.get("flow_cost_code") or values.get("scope_cost_code"))
    )
    recognized_description = _text(
        values.get("recognized_cost_code_description")
        or description
    )
    flow_code_display = (
        f"{flow_code} {flow_description}" if flow_code and flow_description else flow_code
    )
    recognized_code_display = (
        f"{recognized_code} {recognized_description}"
        if recognized_code and recognized_description
        else recognized_code or flow_code_display
    )
    detail_parts = [
        f"【原因】{flow_reason}" if flow_reason else "",
        f"【明细】{flow_details}" if flow_details else "",
        f"【归属】{flow_project}" if flow_project else "",
    ]
    is_detail = _text(values.get("row_kind")) == "detail"
    level = _integer(values.get("level"), default=0, field="level")
    attachment_hint = values.get("has_attachment")
    if not attachment_hint and _text(values.get("attachment") or values.get("url")):
        attachment_hint = True
    attachment_count = parse_int(values.get("attachment_count"))
    legacy_attachment = (
        f"有/{attachment_count}"
        if attachment_count > 0
        else "有"
        if attachment_present(attachment_hint, attachment_count)
        else "无"
    )
    aliases = {
        "cc_code": _text(values.get("cc_code"))
        or " ".join(item for item in (code, description) if item),
        "cc_desc_zh": _text(values.get("cc_desc_zh") or values.get("cost_code_description_zh")),
        "bg_item": values.get("bg_item", ""),
        "bg_desc": values.get("bg_desc", ""),
        "bg_qty": values.get("bg_qty", ""),
        "bg_unit": values.get("bg_unit", ""),
        "bg_price": values.get("bg_price", ""),
        "bg_amount": values.get("bg_amount", ""),
        "bg_remark": values.get("bg_remark", ""),
        "subject_dynamic_cost": values.get("subject_dynamic_cost", ""),
        "subject_incurred_dynamic_cost": values.get("subject_incurred_dynamic_cost", ""),
        "subject_unincurred_dynamic_cost": values.get("subject_unincurred_dynamic_cost", ""),
        "subject_unincurred_remark": values.get("subject_unincurred_remark", ""),
        "subject_budget_overrun": values.get("subject_budget_overrun", ""),
        "subject_budget_surplus": values.get("subject_budget_surplus", ""),
        "subject_contract_names": values.get("subject_contract_names", ""),
        "subject_contract_amount": values.get("subject_contract_amount", ""),
        "attributed_contract": _contract_attribution_alias(values),
        "sw_cost_code": flow_code_display,
        "recognized_cost_code": recognized_code_display if is_detail else "",
        "flow_detail": "\n".join(item for item in detail_parts if item)
        or _text(values.get("flow_detail")),
        "flow_amount": values.get("flow_amount", ""),
        "split_amount": values.get("split_amount", ""),
        "include_in_dynamic": (
            normalised_in_dynamic(_effective_in_dynamic_token(values))
            if is_detail
            else values.get("include_in_dynamic", "")
        ),
        "payer": values.get("payer", ""),
        "payee": values.get("payee", "") if values.get("vendor_recognition_schema_version") in ("vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16") else values.get("payee") or values.get("vendor_name", ""),
        "recognized_vendor_name": _recognized_vendor_display(values),
        "project_name": values.get("project_name", ""),
        "recognized_project_name": _recognized_project_display(values),
        "flow_type": values.get("flow_type", ""),
        "request_no": values.get("request_no", ""),
        "flow_status": values.get("flow_status", ""),
        "attachment": (
            legacy_attachment
            if is_detail
            else values.get("attachment") or values.get("url", "")
        ),
        "split_row_type": (
            SPLIT_ROW_LEVEL_LABELS[level]
            if is_detail and 0 <= level < len(SPLIT_ROW_LEVEL_LABELS)
            else values.get("split_row_type", "")
        ),
        "split_basis": values.get("split_basis", ""),
        "remark": values.get("remark", ""),
        "adjustment_log": values.get("adjustment_log", ""),
        "download_info": (
            values.get("download_info") or "0 / —"
            if is_detail
            else values.get("download_info", "")
        ),
    }
    aliases["flow_url"] = normalize_authoritative_url(values.get("flow_url") or values.get("url") or values.get("attachment")) if is_detail else ""
    return {field: aliases.get(field, "") for field in COST_CODE_DISPLAY_FIELDS}


def _presentation_contract_version(value: str) -> str:
    version = str(value or PRESENTATION_CONTRACT_VERSION).strip()
    if version not in SUPPORTED_PRESENTATION_CONTRACT_VERSIONS:
        raise RuntimePresentationError(f"unsupported presentation contract: {version}")
    return version


def fee_category_display_aliases(values: Mapping[str, Any]) -> dict[str, Any]:
    if values.get("_exact_p1_display") is True:
        aliases = {field: values.get(field, "") for field in FEE_CATEGORY_DISPLAY_FIELDS}
        code = _text(values.get("scope_cost_code") or values.get("scope_cost_code_key"))
        if code:
            aliases["fee_cc_code"] = _cost_code_with_english(
                code,
                _text(values.get("cost_code_description")),
            )
        for field in FEE_CATEGORY_UNALLOCATED_FIELDS:
            aliases[field] = ""
        return aliases

    code = _text(values.get("scope_cost_code"))
    description = _text(values.get("cost_code_description"))
    aliases = {
        "fee_category": values.get("fee_category", ""),
        "fee_cc_code": _cost_code_with_english(code, description)
        or _text(values.get("fee_cc_code")),
        "fee_cc_desc_zh": values.get("fee_cc_desc_zh")
        or values.get("cost_code_description_zh", ""),
        "fee_budget_amount": values.get("fee_budget_amount", ""),
        "fee_incurred_dynamic_cost": values.get("fee_incurred_dynamic_cost", ""),
        # Cached v0/v1 payloads may contain the former category forecast.
        # Never republish it: no authoritative pending allocation exists at the
        # fee-category level, so these values must be visibly unavailable.
        "fee_unincurred_dynamic_cost": "",
        "fee_dynamic_cost": "",
        "fee_budget_overrun": "",
        "fee_budget_surplus": "",
        "fee_notes": values.get("fee_notes", ""),
    }
    return {field: aliases.get(field, "") for field in FEE_CATEGORY_DISPLAY_FIELDS}


def _validate_cost_code_row(
    row: Mapping[str, Any],
    by_row_key: Mapping[str, Mapping[str, Any]],
) -> None:
    values = row["values"]
    if any(field not in values for field in COST_CODE_DISPLAY_FIELDS):
        raise RuntimePresentationError("cost-code display aliases are incomplete")
    row_kind = _text(values.get("row_kind"))
    parent_key = _text(row.get("parent_row_key"))
    level = int(row["level"])
    cost_code_level = int(row["cost_code_level"])
    is_group = bool(row["is_group"])
    shared = frozenset(_string_list(row["shared_columns"], field="shared_columns"))
    spans = _string_mapping(row["span_overrides"], field="span_overrides")
    footer = _number_mapping(row["footer_own"], field="footer_own")
    merge_group = _text(row["merge_group"])

    if row_kind == "header":
        if not is_group or level != 0 or cost_code_level not in {1, 2, 3}:
            raise RuntimePresentationError("cost-code header level contract is invalid")
        if not merge_group or shared != COST_CODE_SHARED_COLUMNS:
            raise RuntimePresentationError("cost-code header merge contract is invalid")
        if set(spans) != COST_CODE_BUDGET_SPAN_FIELDS:
            raise RuntimePresentationError("cost-code header span contract is invalid")
        if set(footer) != COST_CODE_FOOTER_FIELDS:
            raise RuntimePresentationError("cost-code footer_own contract is invalid")
        if parent_key:
            parent = by_row_key[parent_key]
            if (
                not bool(parent["is_group"])
                or int(parent["cost_code_level"]) != cost_code_level - 1
            ):
                raise RuntimePresentationError("cost-code header parent level is invalid")
        return

    if row_kind != "detail":
        raise RuntimePresentationError("cost-code row kind is invalid")
    if is_group or cost_code_level != 4 or not parent_key or footer:
        raise RuntimePresentationError("cost-code detail level contract is invalid")
    parent = by_row_key[parent_key]
    if _text(parent["values"].get("row_kind")) != "header":
        raise RuntimePresentationError("cost-code detail parent is not a header")
    if merge_group != _text(parent["merge_group"]):
        raise RuntimePresentationError("cost-code detail merge group mismatches its parent")
    expected_shared = frozenset(parent["shared_columns"]) | (
        COST_CODE_SOURCE_SHARED_COLUMNS if level == 3 else frozenset()
    )
    if shared != expected_shared or spans != parent["span_overrides"]:
        raise RuntimePresentationError("cost-code detail merge geometry mismatches its parent")
    if not _text(row["source_key"]) or not _text(row["record_key"]) or int(row["record_id"]) < 0:
        raise RuntimePresentationError("cost-code detail source identity is invalid")


def _validate_fee_category_row(
    row: Mapping[str, Any],
    by_row_key: Mapping[str, Mapping[str, Any]],
) -> None:
    values = row["values"]
    if any(field not in values for field in FEE_CATEGORY_DISPLAY_FIELDS):
        raise RuntimePresentationError("fee-category display aliases are incomplete")
    if any(_text(values.get(field)) for field in FEE_CATEGORY_UNALLOCATED_FIELDS):
        raise RuntimePresentationError(
            "fee-category unallocated financial fields must be blank"
        )
    row_kind = _text(values.get("row_kind"))
    parent_key = _text(row["parent_row_key"])
    if row_kind == "header":
        if (
            not bool(row["is_group"])
            or int(row["level"]) != 0
            or int(row["cost_code_level"]) != 1
            or parent_key
        ):
            raise RuntimePresentationError("fee-category header level contract is invalid")
        return
    if row_kind != "detail":
        raise RuntimePresentationError("fee-category row kind is invalid")
    if (
        bool(row["is_group"])
        or int(row["level"]) != 0
        or int(row["cost_code_level"]) != 2
        or not parent_key
    ):
        raise RuntimePresentationError("fee-category detail level contract is invalid")
    parent = by_row_key[parent_key]
    if _text(parent["values"].get("row_kind")) != "header":
        raise RuntimePresentationError("fee-category detail parent is not a header")
    if _text(row["merge_group"]) != _text(parent["merge_group"]):
        raise RuntimePresentationError("fee-category detail merge group mismatches its parent")


def _lookup(
    raw: Mapping[str, Any],
    values: Mapping[str, Any],
    field: str,
    default: Any = "",
) -> Any:
    if field in raw:
        return raw[field]
    return values.get(field, default)


def _canonical_structure_value(field: str, value: Any) -> Any:
    if field in {"record_id", "level", "cost_code_level"}:
        return _integer(value, default=0, field=field)
    if field in {"is_group", "default_collapsed"}:
        return bool(value)
    if field == "shared_columns":
        return _string_list(value, field=field)
    if field == "span_overrides":
        return _string_mapping(value, field=field)
    if field == "footer_own":
        return _number_mapping(value, field=field)
    return _text(value)


def _integer(value: Any, *, default: int, field: str) -> int:
    if value is None or value == "":
        return int(default)
    if isinstance(value, bool):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise RuntimePresentationError(f"runtime presentation {field} is malformed") from exc


def _string_list(value: Any, *, field: str) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    result = [str(item).strip() for item in value]
    if any(not item for item in result) or len(result) != len(set(result)):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    return sorted(result)


def _string_mapping(value: Any, *, field: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    result = {str(key).strip(): str(item).strip() for key, item in value.items()}
    if any(not key or not item for key, item in result.items()):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    return dict(sorted(result.items()))


def _object_mapping(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    result = {str(key).strip(): item for key, item in value.items()}
    if any(not key for key in result):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    return dict(sorted(result.items()))


def _number_mapping(value: Any, *, field: str) -> dict[str, float]:
    if not isinstance(value, Mapping):
        raise RuntimePresentationError(f"runtime presentation {field} is malformed")
    result: dict[str, float] = {}
    for key, item in value.items():
        clean_key = str(key).strip()
        if not clean_key:
            raise RuntimePresentationError(f"runtime presentation {field} is malformed")
        try:
            result[clean_key] = float(
                Decimal(str(item or "0").replace(",", "").replace("$", "").strip() or "0")
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise RuntimePresentationError(f"runtime presentation {field} is malformed") from exc
    return dict(sorted(result.items()))


def _joined(value: Any) -> str:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return " / ".join(_text(item) for item in value if _text(item))
    return _text(value)


def _missing_alias_value(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _cost_code_with_english(code_value: Any, description_value: Any) -> str:
    """Render the sole visible Cost Code identity without changing its raw key."""

    code = _text(code_value)
    if code == UNCATEGORIZED_COST_CODE_BUCKET_ID:
        return code
    return format_cost_code_display(code, description_value).text


def _text(value: Any) -> str:
    return str(value or "").strip()


__all__ = [
    "COST_CODE_BUDGET_SPAN_FIELDS",
    "COST_CODE_DISPLAY_FIELDS",
    "COST_CODE_FOOTER_FIELDS",
    "COST_CODE_SHARED_COLUMNS",
    "COST_CODE_SOURCE_SHARED_COLUMNS",
    "FEE_CATEGORY_DISPLAY_FIELDS",
    "LEGACY_PRESENTATION_CONTRACT_VERSION",
    "PRESENTATION_CONTRACT_VERSION",
    "PRESENTATION_STRUCTURE_FIELDS",
    "RUNTIME_PRESENTATION_SCHEMA",
    "RUNTIME_PRESENTATION_STATES",
    "SUPPORTED_PRESENTATION_CONTRACT_VERSIONS",
    "RuntimePresentationError",
    "VIEW_PRESENTATION_CONTRACTS",
    "cost_code_display_aliases",
    "contract_award_status_translation_key",
    "fee_category_display_aliases",
    "missing_presentation_requirements",
    "normalize_runtime_presentation_row",
    "presentation_contract_payload",
    "presentation_filter_values",
    "presentation_widget_fields",
    "presentation_state",
    "semantic_presentation_total_count",
    "validate_runtime_presentation_rows",
    "view_presentation_contract",
]

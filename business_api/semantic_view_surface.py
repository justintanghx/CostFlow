"""Fail-closed BUSINESS parity surfaces for the fourteen shipping views.

The cloud producer retains the complete business snapshot and manifest used by
the desktop.  This module rebuilds the comparable surface from those raw bytes;
callers must never trust a producer-declared surface or hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from typing import Any

from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.runtime_presentation import PRESENTATION_STRUCTURE_FIELDS

from .financial_consistency import METRIC_FIELDS, validate_financial_contract

SCHEMA_VERSION = "semantic_view_surface.v1"
_QT_DISPLAY_DECIMAL = re.compile(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?")
COMPOSITE_VIEW_KEYS = frozenset({"project_budget", "payment", "metrics", "cost_report"})
_REFERENCE_WIDGET_BINDING_FIELDS = frozenset(
    {
        "schema_version",
        "oracle_identity",
        "calculation_root",
        "input_hashes",
        "input_descriptors",
        "module_receipts",
        "payload_hash",
        "worker_receipt_hash",
        "section_bindings",
    }
)
_REFERENCE_WIDGET_IDENTITY_FIELDS = frozenset({"profile_id", "version", "commit", "tree", "tag"})
FINANCE_VIEW_KEYS = frozenset({"cost_summary", "payment", "metrics", "cost_report"})
CORRECTNESS_VALUE_FIELDS = {
    "flow": ("flow_amount", "split_amount"),
    "cost_code": (
        "bg_amount",
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
        "flow_amount",
        "split_amount",
    ),
    "supplier": ("split_amount",),
    "fee_category": (
        "fee_budget_amount",
        "fee_incurred_dynamic_cost",
        "fee_unincurred_dynamic_cost",
        "fee_dynamic_cost",
        "fee_budget_overrun",
        "fee_budget_surplus",
    ),
}
SEMANTIC_CORRECTNESS_FIELDS = {
    "flow": ("flow_amount", "split_amount"),
    "cost_code": (
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "flow_amount",
        "split_amount",
    ),
    "supplier": ("split_amount",),
    "fee_category": (
        "fee_budget_amount",
        "fee_incurred_dynamic_cost",
    ),
}
CORRECTNESS_FOOTER_FIELDS = {
    **SEMANTIC_CORRECTNESS_FIELDS,
    "cost_code": (
        *CORRECTNESS_VALUE_FIELDS["cost_code"],
        "subject_contract_amount",
    ),
}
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
    "flow_status",
    "attachment",
    "split_row_type",
    "split_basis",
    "remark",
    "adjustment_log",
    "download_info",
)
COST_CODE_DISPLAY_ROW_FIELDS = frozenset(
    {
        "display_ordinal",
        "identity",
        "parent_identity",
        "source_row_id",
        "record_id",
        "level",
        "is_group",
        "merge_identity",
        "cost_code_level",
        "default_collapsed",
        "shared_columns",
        "span_overrides",
        "cells",
        "contract_display",
    }
)
COST_CODE_ACTUAL_HIERARCHY_FIELDS = frozenset(
    {
        "row_kind",
        "parent_row_key",
        "row_id",
        "record_id",
        "level",
        "cost_code_level",
        "is_group",
        "merge_group",
        "default_collapsed",
        "shared_columns",
        "span_overrides",
    }
)
REQUIRED_VALUE_FIELDS = {
    "cost_summary": (
        "summary_project_id",
        *tuple(METRIC_FIELDS.values()),
    ),
    "project_info": (
        "project_id",
        "project_name",
        "is_sub_row",
    ),
    "cost_code_dict": (
        "code",
        "description",
        "desc_zh",
        "scope_en",
        "scope_zh",
        "level",
        "sort_index",
        "source",
    ),
    "worker_roster": (
        "id",
        "worker_name",
        "labor_trade",
        "day_rate",
        "hour_rate",
        "scope_cost_code",
        "recognized_name",
        "wk_applied_amount",
    ),
    "off_process_cost": (
        "off_process_cost_id",
        "project_name",
        "cost_code",
        "amount",
        "cost_item",
        "cost_desc",
        "vendor_id",
        "payee",
        "pay_date",
        "include_in_dynamic",
        "project_id",
        "op_paid_amount",
    ),
    "payment": (
        "project_id",
        "project_name",
        "cost_code",
        "cost_code_description",
        "cost_code_description_zh",
        "budget_amount",
        "dynamic_cost",
        "incurred_cost",
        "period_start",
        "period_label",
        "payment_amount",
    ),
    "metrics": (
        "project_id",
        "project_name",
        "area",
        "budget_amount",
        "dynamic_cost",
        "budget_unit_metric",
        "dynamic_unit_metric",
    ),
    "cost_report": (
        "id",
        "project_id",
        "label",
        "snapshot_json",
        "budget_version_id",
        "author",
        "total_budget",
        "total_dynamic",
        "created_at",
        "updated_at",
        "revision",
        "project_name",
    ),
}
CONTRACT_HEADER_FIELDS = (
    "id",
    "project_id",
    "contract_no",
    "contract_name",
    "vendor_id",
    "vendor_name",
    "contract_amount",
    "signed_date",
    "remark",
    "contract_kind",
    "contracting_method",
    "award_status",
    "attachment_url",
    "preview_url",
    "download_url",
)
CONTRACT_LINE_FIELDS = (
    "id",
    "contract_id",
    "project_id",
    "scope_cost_code",
    "split_amount",
    "revision",
)
COMPOSITE_WIDGET_FIELDS = {
    "project_budget": frozenset(
        {
            "schema_version",
            "project_id",
            "project_ids",
            "versions",
            "tabs",
            "current_version_id",
            "current_version",
            "current_versions",
            "summary",
        }
    ),
    "payment": frozenset(
        {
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
        }
    ),
    "metrics": frozenset(
        {
            "schema_version",
            "building",
            "benchmark",
            "contract",
            "available_benchmarks",
        }
    ),
    "cost_report": frozenset(
        {
            "schema_version",
            "snapshots",
            "capture_action",
            "history_action",
            "export_authority",
        }
    ),
}
SEMANTIC_FIELDS = (
    "record_identity",
    "project",
    "cost_code",
    "amount",
    "contract_attribution",
    "split_result",
    "incurred_cost",
    "paid_amount",
    "pending_cost",
    "dynamic_cost",
    "remaining_unpaid",
    "budget_overrun",
    "deleted",
)
FINANCE_SURFACE_FIELDS = (
    "budget_amount",
    "incurred_cost",
    "paid_amount",
    "pending_cost",
    "dynamic_cost",
    "remaining_unpaid",
    "budget_overrun",
    "budget_surplus",
)
_HEX64 = frozenset("0123456789abcdef")
_INPUT_DESCRIPTOR_SCHEMA_VERSION = "costflow.canonical_oracle_input.v1"
_ORACLE_SECTION_BINDING_FIELDS = frozenset(
    {
        "oracle_profile",
        "approval_reference",
        "binding_hash",
    }
)


class SemanticViewSurfaceError(ValueError):
    """One machine-readable actual-view coverage or binding failure."""

    def __init__(self, code: str, *, evidence: Mapping[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.evidence = dict(evidence or {})


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def expand_cost_code_sparse_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Restore the validated dense display meaning of sparse cost-code wire rows."""

    expanded: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        values = _mapping(row.get("values"), "actual_view_cost_code_sparse_values_invalid")
        for field in PRESENTATION_STRUCTURE_FIELDS:
            if field not in row:
                _fail(
                    "actual_view_cost_code_sparse_structure_missing",
                    evidence={"row_key": row.get("row_key"), "field": field},
                )
            if field in values and _canonical(values[field]) != _canonical(row[field]):
                _fail(
                    "actual_view_cost_code_sparse_structure_conflict",
                    evidence={"row_key": row.get("row_key"), "field": field},
                )
            values[field] = deepcopy(row[field])

        identity_key = row.get("row_key") if bool(row.get("is_group")) else row.get(
            "parent_row_key"
        )
        identity_text = str(identity_key or "").strip()
        if not identity_text.startswith("scope:") or not identity_text[6:]:
            _fail(
                "actual_view_cost_code_sparse_scope_identity_invalid",
                evidence={"row_key": row.get("row_key"), "scope_identity": identity_text},
            )
        scope_cost_code = identity_text[6:]
        declared_scope = str(values.get("scope_cost_code") or "").strip()
        if declared_scope and declared_scope != scope_cost_code:
            _fail(
                "actual_view_cost_code_sparse_scope_identity_conflict",
                evidence={"row_key": row.get("row_key")},
            )
        values["scope_cost_code"] = scope_cost_code
        for field in COST_CODE_DISPLAY_FIELDS:
            values.setdefault(field, "")
        row["values"] = values
        expanded.append(row)
    return expanded


def build_actual_view_evidence(
    *,
    view_key: str,
    scope_key: str,
    snapshot_response: Mapping[str, Any],
    manifest_response: Mapping[str, Any],
    footer: Mapping[str, Any] | list[Any],
    summary: Mapping[str, Any],
) -> dict[str, Any]:
    """Retain reconstructable runtime input and declare its derived surface."""

    payload = _mapping(snapshot_response.get("payload"), "snapshot_payload_missing")
    snapshot = deepcopy(dict(snapshot_response))
    source = {
        "snapshot": snapshot,
        "snapshot_hash": canonical_hash(snapshot),
        "manifest": deepcopy(dict(manifest_response)),
        "manifest_hash": canonical_hash(manifest_response),
    }
    details = deepcopy(list(payload.get("rows") or []))
    surface_input = {
        "details": details,
        "footer": deepcopy(footer),
        "summary": deepcopy(dict(summary)),
        "revision": str(snapshot_response.get("revision") or ""),
        "source": source,
    }
    surface_input["content_hash"] = canonical_hash(
        {
            "details": surface_input["details"],
            "footer": surface_input["footer"],
            "summary": surface_input["summary"],
        }
    )
    try:
        surface = rebuild_actual_view_surface(
            view_key,
            surface_input,
            scope_key=scope_key,
            verify_declared=False,
        )
    except SemanticViewSurfaceError as exc:
        return {
            **surface_input,
            "canonical_surface": None,
            "canonical_surface_hash": "",
            "surface_error": exc.code,
            "surface_error_evidence": deepcopy(exc.evidence),
        }
    return {
        **surface_input,
        "canonical_surface": surface,
        "canonical_surface_hash": canonical_hash(surface),
        "surface_error": "",
        "surface_error_evidence": {},
    }


def rebuild_actual_view_surface(
    view_key: str,
    actual_view: Mapping[str, Any],
    *,
    scope_key: str | None = None,
    verify_declared: bool = True,
) -> dict[str, Any]:
    """Rebuild a BUSINESS surface from retained actual snapshot bytes."""

    source = _mapping(actual_view.get("source"), "actual_view_source_missing")
    snapshot = _mapping(source.get("snapshot"), "actual_view_snapshot_missing")
    manifest = _mapping(source.get("manifest"), "actual_view_manifest_missing")
    if source.get("snapshot_hash") != canonical_hash(snapshot):
        _fail("actual_view_snapshot_hash_invalid")
    if source.get("manifest_hash") != canonical_hash(manifest):
        _fail("actual_view_manifest_hash_invalid")
    clean_scope = str(scope_key or snapshot.get("scope_key") or "").strip()
    _validate_snapshot_manifest(
        view_key=view_key,
        scope_key=clean_scope,
        snapshot=snapshot,
        manifest=manifest,
    )

    payload = _mapping(snapshot.get("payload"), "actual_view_snapshot_payload_missing")
    rows = _rows(payload.get("rows"), "actual_view_snapshot_rows_invalid")
    wire_shape = str(payload.get("wire_shape") or "").strip()
    presentation = _mapping(
        payload.get("presentation"), "actual_view_snapshot_presentation_missing"
    )
    if deepcopy(actual_view.get("details")) != rows:
        _fail("actual_view_details_source_mismatch")
    raw_surface = {
        "details": actual_view.get("details"),
        "footer": actual_view.get("footer"),
        "summary": actual_view.get("summary"),
    }
    if actual_view.get("content_hash") != canonical_hash(raw_surface):
        _fail("actual_view_content_hash_invalid")
    if str(actual_view.get("revision") or "") != str(snapshot.get("revision") or ""):
        _fail("actual_view_revision_source_mismatch")
    summary = _mapping(actual_view.get("summary"), "actual_view_summary_invalid")
    metadata = _mapping(presentation.get("metadata"), "actual_view_presentation_metadata_missing")
    widget = presentation.get("widget_payload")
    if view_key in COMPOSITE_VIEW_KEYS:
        widget = _mapping(widget, f"actual_view_widget_missing:{view_key}")
        if summary.get("widget_payload") != widget:
            _fail(f"actual_view_widget_summary_mismatch:{view_key}")
        _validate_composite_widget(view_key, widget, rows)
    elif widget is not None:
        _fail(f"actual_view_widget_unexpected:{view_key}")

    financial = _validated_financial_contract(metadata)
    _validate_summary_financial_binding(summary, financial)
    _validate_row_identities(rows)
    semantic_rows = rows
    if view_key == "cost_code" and wire_shape:
        if wire_shape != "cost_code_sparse_display.v1":
            _fail(f"actual_view_wire_shape_unsupported:cost_code:{wire_shape}")
        semantic_rows = expand_cost_code_sparse_rows(rows)
    if view_key == "payment" and wire_shape:
        if wire_shape != "payment_identity_widget.v1":
            _fail(f"actual_view_wire_shape_unsupported:payment:{wire_shape}")
        semantic_rows = _payment_compact_semantic_rows(widget, rows)
    _validate_required_values(view_key, semantic_rows)
    _validate_actual_footer_binding(
        view_key=view_key,
        footer=actual_view.get("footer"),
        rows=semantic_rows,
        financial=financial,
    )
    details = _semantic_details(
        view_key=view_key,
        rows=semantic_rows,
        financial=financial,
        widget=widget if isinstance(widget, Mapping) else {},
        scope_key=clean_scope,
    )
    footer, business_summary = _semantic_footer_summary(
        view_key=view_key,
        rows=rows,
        details=details,
        actual_footer=actual_view.get("footer"),
        actual_summary=summary,
        financial=financial,
        widget=widget if isinstance(widget, Mapping) else {},
    )
    surface = {
        "schema_version": SCHEMA_VERSION,
        "view_key": view_key,
        "details": details,
        "footer": footer,
        "summary": business_summary,
        "widget": (
            _canonical_composite_widget(view_key, widget)
            if view_key in COMPOSITE_VIEW_KEYS
            else None
        ),
    }
    if verify_declared:
        if actual_view.get("surface_error") not in (None, ""):
            _fail("actual_view_declared_surface_error_stale")
        if actual_view.get("surface_error_evidence") not in (None, {}):
            _fail("actual_view_declared_surface_error_evidence_stale")
        if actual_view.get("canonical_surface") != surface:
            _fail("actual_view_declared_surface_mismatch")
        if actual_view.get("canonical_surface_hash") != canonical_hash(surface):
            _fail("actual_view_declared_surface_hash_invalid")
    return surface


def reference_view_surface(
    view_key: str,
    reference_view: Mapping[str, Any],
) -> dict[str, Any]:
    """Normalize an independently produced Legacy/composite Oracle view."""

    details = _rows(reference_view.get("details"), "reference_view_details_invalid")
    normalized_details = sorted(
        (_reference_semantic_record(row) for row in details),
        key=lambda row: row["record_identity"],
    )
    footer_raw = reference_view.get("footer")
    if isinstance(footer_raw, list):
        footer: Any = sorted(
            (
                _reference_semantic_record(row)
                for row in _rows(footer_raw, "reference_footer_invalid")
            ),
            key=lambda row: row["record_identity"],
        )
    elif isinstance(footer_raw, Mapping):
        footer = _canonical_finance_mapping(footer_raw)
    else:
        _fail("reference_view_footer_invalid")
    summary = _canonical_finance_mapping(
        _mapping(reference_view.get("summary"), "reference_view_summary_invalid")
    )
    widget = None
    if view_key in COMPOSITE_VIEW_KEYS:
        if not isinstance(reference_view.get("widget_oracle"), Mapping):
            _fail(f"reference_view_widget_oracle_missing:{view_key}")
        raw_widget = _canonical(reference_view["widget_oracle"])
        _validate_reference_widget_binding(
            view_key,
            raw_widget,
            reference_view.get("widget_oracle_binding"),
        )
        widget = _canonical_composite_widget(view_key, raw_widget)
        if view_key == "cost_report":
            normalized_details = _cost_report_records(
                _rows(
                    raw_widget.get("snapshots"),
                    "cost_report_widget_snapshots_invalid",
                )
            )
    if view_key == "cost_code":
        normalized_details = [
            {
                **row,
                "record_identity": _reference_cost_code_identity(row["record_identity"]),
            }
            for row in normalized_details
        ]
        display = reference_view.get("display_oracle")
        if not isinstance(display, Mapping):
            _fail("reference_view_cost_code_display_oracle_missing")
        display = _canonical(display)
        _validate_reference_cost_code_display_binding(
            display,
            reference_view.get("display_oracle_binding"),
        )
        _validate_reference_cost_code_contract_footer(display, footer)
        normalized_details.extend(_reference_cost_code_display_records(display))
        normalized_details.sort(key=lambda row: row["record_identity"])
        summary["record_count"] = len(normalized_details)
    detail_identities = [str(row.get("record_identity") or "") for row in normalized_details]
    if any(not identity for identity in detail_identities) or len(detail_identities) != len(
        set(detail_identities)
    ):
        _fail(f"reference_view_record_identity_duplicate:{view_key}")
    return {
        "schema_version": SCHEMA_VERSION,
        "view_key": view_key,
        "details": normalized_details,
        "footer": footer,
        "summary": summary,
        "widget": widget,
    }


def _reference_cost_code_identity(value: Any) -> str:
    """Map the desktop row id onto the cloud cost-code scope identity."""

    identity = str(value or "")
    parent, separator, metric = identity.partition(":")
    if parent.startswith("cc-"):
        parent = f"scope:{parent[3:]}"
        return f"{parent}:{metric}" if separator else parent
    return identity


def _validate_reference_widget_binding(
    view_key: str,
    widget: Mapping[str, Any],
    raw_binding: Any,
) -> None:
    data_payload, action_payload = _reference_widget_sections(view_key, widget)
    _validate_reference_binding_common(
        raw_binding,
        schema_version="costflow.composite_widget_oracle_binding.v2",
        payload=widget,
        worker_payload=data_payload,
        section_payloads={
            "data": (
                data_payload,
                "calculation_2_2_0_p1",
            ),
            "actions": (
                action_payload,
                "current_cloud_architecture",
            ),
        },
        error_prefix=f"reference_view_widget_oracle:{view_key}",
    )


def _validate_reference_cost_code_display_binding(
    display: Mapping[str, Any],
    raw_binding: Any,
) -> None:
    _validate_reference_binding_common(
        raw_binding,
        schema_version="costflow.cost_code_display_oracle_binding.v2",
        payload=display,
        worker_payload=display,
        section_payloads={
            "data": (
                display,
                "calculation_2_2_0_p1",
            )
        },
        error_prefix="reference_view_cost_code_display",
    )
    _validate_reference_cost_code_display_payload(display)


def _is_lower_hex64(value: Any) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in _HEX64 for char in text)


def _reference_widget_sections(
    view_key: str,
    widget: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    payload = dict(widget)
    if view_key != "cost_report":
        return payload, {}
    action_fields = {
        "capture_action",
        "history_action",
        "export_authority",
    }
    if not action_fields.issubset(payload):
        _fail("reference_view_widget_oracle_actions_missing:cost_report")
    return (
        {key: value for key, value in payload.items() if key not in action_fields},
        {key: payload[key] for key in sorted(action_fields)},
    )


def _validate_reference_section_binding(
    raw_binding: Any,
    *,
    payload: Any,
    oracle_profile: str,
    error_prefix: str,
) -> None:
    if (
        not isinstance(raw_binding, Mapping)
        or set(raw_binding) != set(_ORACLE_SECTION_BINDING_FIELDS)
        or raw_binding.get("oracle_profile") != oracle_profile
        or not _is_lower_hex64(raw_binding.get("binding_hash"))
        or raw_binding.get("binding_hash") != canonical_hash(payload)
    ):
        _fail(f"{error_prefix}_section_binding_invalid")
    approval_reference = raw_binding.get("approval_reference")
    if oracle_profile == "calculation_2_2_0_p1":
        if approval_reference is not None:
            _fail(f"{error_prefix}_section_binding_invalid")
    elif not str(approval_reference or "").strip():
        _fail(f"{error_prefix}_section_binding_invalid")


def _validate_reference_binding_common(
    raw_binding: Any,
    *,
    schema_version: str,
    payload: Mapping[str, Any],
    worker_payload: Mapping[str, Any],
    section_payloads: Mapping[str, tuple[Mapping[str, Any], str]],
    error_prefix: str,
) -> None:
    if not isinstance(raw_binding, Mapping):
        _fail(f"{error_prefix}_binding_missing")
    binding = dict(raw_binding)
    if (
        set(binding) != set(_REFERENCE_WIDGET_BINDING_FIELDS)
        or binding.get("schema_version") != schema_version
    ):
        _fail(f"{error_prefix}_binding_invalid")
    identity = binding.get("oracle_identity")
    if (
        not isinstance(identity, Mapping)
        or set(identity) != set(_REFERENCE_WIDGET_IDENTITY_FIELDS)
        or identity.get("profile_id") != "calculation_2_2_0_p1"
        or not all(str(identity.get(field) or "").strip() for field in identity)
    ):
        _fail(f"{error_prefix}_identity_invalid")
    for field in ("commit", "tree"):
        value = str(identity[field])
        if value != value.lower() or len(value) != 40 or any(char not in _HEX64 for char in value):
            _fail(f"{error_prefix}_identity_invalid")
    calculation_root = binding.get("calculation_root")
    if (
        not isinstance(calculation_root, Mapping)
        or set(calculation_root) != {"path", *_REFERENCE_WIDGET_IDENTITY_FIELDS}
        or not str(calculation_root.get("path") or "").strip()
        or {field: calculation_root.get(field) for field in _REFERENCE_WIDGET_IDENTITY_FIELDS}
        != dict(identity)
    ):
        _fail(f"{error_prefix}_root_invalid")
    input_hashes = binding.get("input_hashes")
    input_descriptors = binding.get("input_descriptors")
    if (
        not isinstance(input_hashes, Mapping)
        or not input_hashes
        or not isinstance(input_descriptors, Mapping)
        or set(input_descriptors) != set(input_hashes)
    ):
        _fail(f"{error_prefix}_input_descriptors_missing")
    for key, value_hash in input_hashes.items():
        descriptor = input_descriptors.get(key)
        if (
            not isinstance(key, str)
            or not key.strip()
            or key != key.strip()
            or not _is_lower_hex64(value_hash)
            or not isinstance(descriptor, Mapping)
            or set(descriptor) != {"schema_version", "payload", "sha256"}
            or descriptor.get("schema_version") != _INPUT_DESCRIPTOR_SCHEMA_VERSION
            or descriptor.get("sha256") != value_hash
            or canonical_hash(descriptor.get("payload")) != value_hash
        ):
            _fail(f"{error_prefix}_input_descriptor_invalid")
    modules = binding.get("module_receipts")
    if not isinstance(modules, list) or not modules:
        _fail(f"{error_prefix}_module_receipts_missing")
    seen_modules: set[tuple[str, str]] = set()
    for module in modules:
        module_name = str(module.get("module") or "") if isinstance(module, Mapping) else ""
        relative_path = (
            str(module.get("relative_path") or "") if isinstance(module, Mapping) else ""
        )
        symbols = module.get("symbols") if isinstance(module, Mapping) else None
        module_identity = (module_name, relative_path)
        if (
            not isinstance(module, Mapping)
            or set(module) != {"module", "relative_path", "sha256", "symbols"}
            or not module_name.startswith("costflow.")
            or relative_path != f"{module_name.replace('.', '/')}.py"
            or not _is_lower_hex64(module.get("sha256"))
            or not isinstance(symbols, list)
            or not symbols
            or any(not isinstance(symbol, str) or not symbol.strip() for symbol in symbols)
            or len(set(symbols)) != len(symbols)
            or module_identity in seen_modules
        ):
            _fail(f"{error_prefix}_module_receipt_invalid")
        seen_modules.add(module_identity)
    section_bindings = binding.get("section_bindings")
    if not isinstance(section_bindings, Mapping) or set(section_bindings) != set(section_payloads):
        _fail(f"{error_prefix}_section_bindings_invalid")
    for section, (
        section_payload,
        oracle_profile,
    ) in section_payloads.items():
        _validate_reference_section_binding(
            section_bindings[section],
            payload=section_payload,
            oracle_profile=oracle_profile,
            error_prefix=f"{error_prefix}:{section}",
        )
    payload_hash = canonical_hash(payload)
    if binding.get("payload_hash") != payload_hash:
        _fail(f"{error_prefix}_payload_hash_invalid")
    worker_receipt_hash = canonical_hash(
        {
            "input_hashes": dict(input_hashes),
            "input_descriptors": dict(input_descriptors),
            "module_receipts": modules,
            "payload_hash": canonical_hash(worker_payload),
        }
    )
    if binding.get("worker_receipt_hash") != worker_receipt_hash:
        _fail(f"{error_prefix}_worker_hash_invalid")


def _validate_reference_cost_code_display_payload(
    display: Mapping[str, Any],
) -> None:
    if (
        display.get("schema_version") != "costflow.cost_code_display_oracle.v1"
        or tuple(display.get("column_keys") or ()) != COST_CODE_DISPLAY_FIELDS
    ):
        _fail("reference_view_cost_code_display_contract_invalid")
    columns = display.get("columns")
    rows = display.get("rows")
    footer = display.get("footer")
    omissions = display.get("legacy_numeric_oracle_omissions")
    if (
        not isinstance(columns, list)
        or len(columns) != len(COST_CODE_DISPLAY_FIELDS)
        or not isinstance(rows, list)
        or not rows
        or not isinstance(footer, Mapping)
        or not isinstance(omissions, Mapping)
    ):
        _fail("reference_view_cost_code_display_contract_invalid")
    column_keys = [
        str(column.get("key") or "") for column in columns if isinstance(column, Mapping)
    ]
    if tuple(column_keys) != COST_CODE_DISPLAY_FIELDS:
        _fail("reference_view_cost_code_display_columns_invalid")
    expected_nonnumeric = [
        str(column["key"])
        for column in columns
        if isinstance(column, Mapping) and not bool(column.get("is_amount"))
    ]
    expected_hierarchy = set(COST_CODE_DISPLAY_ROW_FIELDS) - {
        "cells",
        "contract_display",
    }
    if (
        omissions.get("nonnumeric_display_fields") != expected_nonnumeric
        or omissions.get("structured_display_fields") != ["subject_contract_amount"]
        or set(omissions.get("hierarchy_fields") or ()) != expected_hierarchy
    ):
        _fail("reference_view_cost_code_display_omissions_invalid")
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or set(row) != set(COST_CODE_DISPLAY_ROW_FIELDS):
            _fail("reference_view_cost_code_display_row_invalid")
        identity_value = str(row.get("identity") or "")
        cells = row.get("cells")
        contract_display = row.get("contract_display")
        scope_lines = (
            contract_display.get("scope_lines") if isinstance(contract_display, Mapping) else None
        )
        amount_lines = (
            contract_display.get("amount_lines") if isinstance(contract_display, Mapping) else None
        )
        if (
            not identity_value
            or identity_value in seen
            or not isinstance(cells, Mapping)
            or set(cells) != set(COST_CODE_DISPLAY_FIELDS)
            or not isinstance(contract_display, Mapping)
            or contract_display.get("scope_text") != cells["subject_contract_names"]
            or contract_display.get("amount_text") != cells["subject_contract_amount"]
            or not isinstance(scope_lines, list)
            or not isinstance(amount_lines, list)
            or len(scope_lines) not in {len(amount_lines), len(amount_lines) * 2}
            or any(
                not isinstance(line, Mapping) or line.get("ordinal") != ordinal
                for ordinal, line in enumerate(amount_lines, start=1)
            )
        ):
            _fail("reference_view_cost_code_display_row_invalid")
        seen.add(identity_value)
    numeric_footer = footer.get("numeric_cells")
    if (
        footer.get("identity") != "__totals__"
        or not isinstance(footer.get("cells"), Mapping)
        or set(footer["cells"]) != set(COST_CODE_DISPLAY_FIELDS)
        or not isinstance(numeric_footer, Mapping)
        or "subject_contract_amount" not in numeric_footer
    ):
        _fail("reference_view_cost_code_display_footer_invalid")
    _decimal_text(numeric_footer["subject_contract_amount"])


def _validate_reference_cost_code_contract_footer(
    display: Mapping[str, Any],
    footer: Any,
) -> None:
    if not isinstance(footer, list):
        _fail("reference_view_cost_code_numeric_footer_invalid")
    expected = display["footer"]["numeric_cells"]["subject_contract_amount"]
    matches = [
        row
        for row in footer
        if isinstance(row, Mapping)
        and str(row.get("record_identity") or "") == "__totals__:subject_contract_amount"
    ]
    if len(matches) != 1 or _decimal_text(matches[0].get("amount")) != _decimal_text(expected):
        _fail("reference_view_cost_code_numeric_footer_mismatch")


def _reference_cost_code_display_records(
    display: Mapping[str, Any],
) -> list[dict[str, Any]]:
    return [
        _semantic_record(
            f"display:{row['identity']}",
            cost_code=(
                str(row["identity"])[len("scope:") :]
                if str(row["identity"]).startswith("scope:")
                else row["cells"]["recognized_cost_code"]
            ),
            split_result={"display_row": _canonical(row)},
        )
        for row in display["rows"]
    ]


def compare_view_surfaces(
    reference: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    ignored_fields: frozenset[str] = frozenset(),
    cross_system: bool = False,
) -> list[dict[str, Any]]:
    """Return complete per-record and aggregate differences."""

    differences: list[dict[str, Any]] = []
    reference_rows = {
        str(row.get("record_identity") or ""): dict(row)
        for row in _rows(reference.get("details"), "reference_surface_details_invalid")
    }
    candidate_rows = {
        str(row.get("record_identity") or ""): dict(row)
        for row in _rows(candidate.get("details"), "candidate_surface_details_invalid")
    }
    if "details" not in ignored_fields:
        for identity in sorted(reference_rows.keys() - candidate_rows.keys()):
            differences.append(
                {
                    "record_identity": identity,
                    "field": "details",
                    "kind": "actual_view_missing_record",
                    "reference": reference_rows[identity],
                    "candidate": None,
                }
            )
        for identity in sorted(candidate_rows.keys() - reference_rows.keys()):
            differences.append(
                {
                    "record_identity": identity,
                    "field": "details",
                    "kind": "actual_view_extra_record",
                    "reference": None,
                    "candidate": candidate_rows[identity],
                }
            )
        for identity in sorted(reference_rows.keys() & candidate_rows.keys()):
            reference_row = reference_rows[identity]
            candidate_row = candidate_rows[identity]
            if cross_system:
                reference_row = _without_cross_system_revisions(reference_row)
                candidate_row = _without_cross_system_revisions(candidate_row)
            if _canonical(reference_row) != _canonical(candidate_row):
                differences.append(
                    {
                        "record_identity": identity,
                        "field": "details",
                        "kind": "actual_view_record_mismatch",
                        "reference": reference_rows[identity],
                        "candidate": candidate_rows[identity],
                    }
                )
    for field in ("footer", "summary", "widget"):
        if field in ignored_fields:
            continue
        reference_value = reference.get(field)
        candidate_value = candidate.get(field)
        if cross_system:
            reference_value = _without_cross_system_revisions(reference_value)
            candidate_value = _without_cross_system_revisions(candidate_value)
        if _canonical(reference_value) != _canonical(candidate_value):
            differences.append(
                {
                    "record_identity": "",
                    "field": field,
                    "kind": f"actual_view_{field}_mismatch",
                    "reference": reference.get(field),
                    "candidate": candidate.get(field),
                }
            )
    return differences


def _validate_snapshot_manifest(
    *,
    view_key: str,
    scope_key: str,
    snapshot: Mapping[str, Any],
    manifest: Mapping[str, Any],
) -> None:
    if (
        str(snapshot.get("view_key") or "") != view_key
        or str(manifest.get("scope_key") or "") != scope_key
        or str(snapshot.get("scope_key") or "") != scope_key
    ):
        _fail("actual_view_scope_binding_mismatch")
    projections = manifest.get("projections")
    if not isinstance(projections, list) or len(projections) != 1:
        _fail("actual_view_manifest_projection_invalid")
    projection = _mapping(projections[0], "actual_view_manifest_projection_invalid")
    if str(projection.get("view_key") or "") != view_key:
        _fail("actual_view_manifest_view_mismatch")
    for field in ("revision", "content_hash", "event_sequence"):
        expected = projection.get(field)
        if manifest.get(field) != expected or snapshot.get(field) != expected:
            _fail(f"actual_view_{field}_binding_mismatch")
    content_hash = str(snapshot.get("content_hash") or "").lower()
    if len(content_hash) != 64 or any(char not in _HEX64 for char in content_hash):
        _fail("actual_view_snapshot_content_hash_invalid")
    payload = _mapping(snapshot.get("payload"), "actual_view_snapshot_payload_missing")
    if (
        payload.get("schema_version") != "cloud_ui_snapshot.v1"
        or str(payload.get("view_key") or "") != view_key
        or payload.get("complete") is not True
        or str(payload.get("projection_revision") or "") != str(snapshot.get("revision") or "")
        or not isinstance(payload.get("presentation"), Mapping)
        or not isinstance(payload.get("rows"), list)
    ):
        _fail("actual_view_snapshot_payload_invalid")
    if canonical_snapshot_content_hash(payload) != content_hash:
        _fail("actual_view_snapshot_content_hash_mismatch")
    presentation = _mapping(payload.get("presentation"), "actual_view_presentation_invalid")
    if (
        str(presentation.get("kind") or "") != view_key
        or not str(presentation.get("source_schema_version") or "").strip()
        or not isinstance(presentation.get("metadata"), Mapping)
    ):
        _fail("actual_view_presentation_invalid")


def _validate_row_identities(rows: list[dict[str, Any]]) -> None:
    row_keys: set[str] = set()
    entities: set[tuple[str, str]] = set()
    for row in rows:
        values = row.get("values")
        row_key = str(row.get("row_key") or "").strip()
        entity_type = str(row.get("entity_type") or "").strip()
        entity_id = str(row.get("entity_id") or "").strip()
        if (
            not row_key
            or not entity_type
            or not entity_id
            or not isinstance(values, Mapping)
            or row.get("row_revision") is None
        ):
            _fail("actual_view_row_identity_missing")
        entity = (entity_type, entity_id)
        if row_key in row_keys or entity in entities:
            _fail("actual_view_row_identity_duplicate")
        row_keys.add(row_key)
        entities.add(entity)


def _validate_required_values(view_key: str, rows: list[dict[str, Any]]) -> None:
    required = CORRECTNESS_VALUE_FIELDS.get(view_key) or REQUIRED_VALUE_FIELDS.get(view_key, ())
    for row in rows:
        values = _mapping(row.get("values"), "actual_view_values_invalid")
        row_required = required
        if view_key == "contract_ledger":
            row_required = (
                CONTRACT_LINE_FIELDS
                if str(row.get("entity_type") or "") == "contract_ledger_line"
                else CONTRACT_HEADER_FIELDS
            )
        missing = [field for field in row_required if field not in values]
        if missing:
            _fail(
                f"actual_view_required_field_missing:{view_key}:{missing[0]}",
                evidence={"row_key": row.get("row_key"), "missing": missing},
            )
        if view_key in CORRECTNESS_VALUE_FIELDS:
            for field in row_required:
                _display_decimal_text(values[field])
        if view_key == "fee_category":
            for field in (
                "fee_unincurred_dynamic_cost",
                "fee_dynamic_cost",
                "fee_budget_overrun",
                "fee_budget_surplus",
            ):
                value = values.get(field)
                if value is not None and str(value).strip():
                    _fail(
                        "actual_view_fee_category_unallocated_value_present",
                        evidence={"row_key": row.get("row_key"), "field": field},
                    )


def _semantic_details(
    *,
    view_key: str,
    rows: list[dict[str, Any]],
    financial: Mapping[str, Any],
    widget: Mapping[str, Any],
    scope_key: str,
) -> list[dict[str, Any]]:
    if view_key in CORRECTNESS_VALUE_FIELDS:
        records: list[dict[str, Any]] = []
        for row in rows:
            values = dict(row["values"])
            identity = _correctness_identity(view_key, row, values)
            for field in SEMANTIC_CORRECTNESS_FIELDS[view_key]:
                if (
                    view_key in {"flow", "cost_code"}
                    and _display_decimal_text(values[field]) == "0"
                ):
                    continue
                records.append(_metric_record(f"{identity}:{field}", field, values[field]))
            optional_overrun = {
                "cost_code": "subject_budget_overrun",
            }.get(view_key)
            if optional_overrun and _display_decimal_text(values.get(optional_overrun)) != "0":
                records.append(
                    _metric_record(
                        f"{identity}:{optional_overrun}",
                        optional_overrun,
                        values[optional_overrun],
                    )
                )
        if view_key == "cost_code":
            records = list({str(record["record_identity"]): record for record in records}.values())
            records.extend(_actual_cost_code_display_records(rows))
        return sorted(records, key=lambda row: row["record_identity"])
    if view_key == "project_info":
        return sorted(
            (
                _semantic_record(
                    str(row["values"]["project_id"]),
                    project=str(row["values"]["project_id"]),
                    split_result={
                        "project_id": row["values"]["project_id"],
                        "project_name": row["values"]["project_name"],
                        "is_sub_row": row["values"]["is_sub_row"],
                    },
                )
                for row in rows
            ),
            key=lambda row: row["record_identity"],
        )
    if view_key == "cost_code_dict":
        return sorted(
            (
                _semantic_record(
                    str(row["values"]["code"]),
                    cost_code=str(row["values"]["code"]),
                    split_result=_selected(row["values"], REQUIRED_VALUE_FIELDS[view_key]),
                    deleted=False,
                )
                for row in rows
            ),
            key=lambda row: row["record_identity"],
        )
    if view_key == "contract_ledger":
        return _contract_records(rows)
    if view_key == "worker_roster":
        return sorted(
            (
                _semantic_record(
                    str(row["values"]["id"]),
                    cost_code=str(row["values"]["scope_cost_code"] or ""),
                    paid_amount=_display_decimal_text(row["values"]["wk_applied_amount"]),
                    split_result={
                        **_selected(
                            row["values"],
                            (
                                "id",
                                "worker_name",
                                "labor_trade",
                                "day_rate",
                                "hour_rate",
                                "scope_cost_code",
                            ),
                        ),
                        "recognized_name": str(row["values"].get("recognized_name") or ""),
                    },
                )
                for row in rows
            ),
            key=lambda row: row["record_identity"],
        )
    if view_key == "off_process_cost":
        return sorted(
            (
                _semantic_record(
                    str(row["values"]["off_process_cost_id"]),
                    project=str(
                        row["values"].get("project_id") or row["values"].get("project_name") or ""
                    ),
                    cost_code=str(row["values"].get("cost_code") or ""),
                    amount=row["values"]["amount"],
                    paid_amount=row["values"]["op_paid_amount"],
                    split_result=_selected(
                        row["values"],
                        (
                            "project_name",
                            "cost_code",
                            "amount",
                            "cost_item",
                            "cost_desc",
                            "vendor_id",
                            "payee",
                            "pay_date",
                            "include_in_dynamic",
                            "project_id",
                        ),
                    ),
                )
                for row in rows
            ),
            key=lambda row: row["record_identity"],
        )
    if view_key == "cost_summary":
        return _cost_summary_records(rows)
    if view_key == "payment":
        return sorted(
            (
                _semantic_record(
                    str(row["row_key"]),
                    project=str(row["values"]["project_id"]),
                    cost_code=str(row["values"]["cost_code"]),
                    amount=row["values"]["payment_amount"],
                    paid_amount=row["values"]["payment_amount"],
                    incurred_cost=row["values"]["incurred_cost"],
                    dynamic_cost=row["values"]["dynamic_cost"],
                    split_result=_selected(
                        row["values"],
                        REQUIRED_VALUE_FIELDS["payment"],
                    ),
                )
                for row in rows
            ),
            key=lambda row: row["record_identity"],
        )
    if view_key == "metrics":
        return sorted(
            (
                _semantic_record(
                    str(row["row_key"]),
                    project=str(row["values"]["project_id"]),
                    amount=row["values"]["dynamic_cost"],
                    dynamic_cost=row["values"]["dynamic_cost"],
                    split_result=_selected(
                        row["values"],
                        REQUIRED_VALUE_FIELDS["metrics"],
                    ),
                )
                for row in rows
            ),
            key=lambda row: row["record_identity"],
        )
    if view_key == "cost_report":
        return _cost_report_records(_widget_source_values(rows))
    if view_key == "project_budget":
        return _project_budget_records(widget)
    _fail(f"actual_view_normalizer_missing:{view_key}")


def _semantic_footer_summary(
    *,
    view_key: str,
    rows: list[dict[str, Any]],
    details: list[dict[str, Any]],
    actual_footer: Any,
    actual_summary: Mapping[str, Any],
    financial: Mapping[str, Any],
    widget: Mapping[str, Any],
) -> tuple[Any, dict[str, Any]]:
    if view_key in CORRECTNESS_VALUE_FIELDS:
        footer = _mapping(actual_footer, f"actual_view_footer_invalid:{view_key}")
        cells = []
        for field in CORRECTNESS_FOOTER_FIELDS[view_key]:
            if field not in footer:
                _fail(f"actual_view_required_footer_missing:{view_key}:{field}")
            cells.append(_metric_record(f"__totals__:{field}", field, footer[field]))
        _validate_actual_record_count(actual_summary, rows)
        return sorted(cells, key=lambda row: row["record_identity"]), {"record_count": len(details)}
    if view_key in FINANCE_VIEW_KEYS:
        metrics = _financial_metrics(financial)
        _validate_actual_record_count(actual_summary, rows)
        return deepcopy(metrics), {"record_count": len(details), **deepcopy(metrics)}
    if view_key == "project_budget":
        _validate_actual_record_count(actual_summary, rows)
        total = _decimal_text(sum(Decimal(row["amount"]) for row in details))
        return {"budget_amount": total}, {
            "record_count": len(details),
            "budget_amount": total,
        }
    _validate_actual_record_count(actual_summary, rows)
    if view_key == "contract_ledger":
        amount = _decimal_text(sum(Decimal(row["amount"]) for row in details))
        return {"amount": amount}, {"record_count": len(details), "amount": amount}
    if view_key == "worker_roster":
        return [], {"record_count": len(details)}
    if view_key == "off_process_cost":
        amount = _decimal_text(sum(Decimal(row["amount"]) for row in details))
        paid = _decimal_text(sum(Decimal(row["paid_amount"]) for row in details))
        return {"amount": amount, "paid_amount": paid}, {
            "record_count": len(details),
            "amount": amount,
            "paid_amount": paid,
        }
    return [], {"record_count": len(details)}


def _actual_cost_code_display_records(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    missing_fields: set[str] = set()
    invalid_fields: set[str] = set()
    for row in rows:
        values = row.get("values")
        if not isinstance(values, Mapping):
            invalid_fields.add("values")
            continue
        missing_fields.update(field for field in COST_CODE_DISPLAY_FIELDS if field not in values)
        missing_fields.update(
            field for field in COST_CODE_ACTUAL_HIERARCHY_FIELDS if field not in values
        )
        if not str(values.get("row_id") or ""):
            invalid_fields.add("row_id")
        if not isinstance(values.get("shared_columns"), list):
            invalid_fields.add("shared_columns")
        if not isinstance(values.get("span_overrides"), Mapping):
            invalid_fields.add("span_overrides")
    if missing_fields or invalid_fields:
        _fail(
            "actual_view_cost_code_display_coverage_incomplete",
            evidence={
                "missing_fields": sorted(missing_fields),
                "invalid_fields": sorted(invalid_fields),
                "required_display_fields": list(COST_CODE_DISPLAY_FIELDS),
                "required_hierarchy_fields": sorted(COST_CODE_ACTUAL_HIERARCHY_FIELDS),
            },
        )

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ordinal, row in enumerate(rows):
        values = dict(row["values"])
        is_group = bool(values["is_group"])
        source_row_id = str(values["row_id"])
        if is_group:
            code = str(values.get("scope_cost_code") or "")
            identity = f"scope:{code or '__unmatched__'}"
        else:
            parent_identity = _actual_display_merge_identity(values["parent_row_key"])
            identity = f"detail:{parent_identity}:{source_row_id}"
        if identity in seen:
            _fail(
                "actual_view_cost_code_display_identity_duplicate",
                evidence={"identity": identity},
            )
        seen.add(identity)
        cells = {field: _display_value(values[field]) for field in COST_CODE_DISPLAY_FIELDS}
        display_row = {
            "display_ordinal": ordinal,
            "identity": identity,
            "parent_identity": _actual_display_merge_identity(values["parent_row_key"]),
            "source_row_id": source_row_id,
            "record_id": int(values["record_id"]),
            "level": int(values["level"]),
            "is_group": is_group,
            "merge_identity": _actual_display_merge_identity(values["merge_group"]),
            "cost_code_level": int(values["cost_code_level"]),
            "default_collapsed": bool(values["default_collapsed"]),
            "shared_columns": sorted(str(field) for field in values["shared_columns"]),
            "span_overrides": {
                str(key): str(value) for key, value in sorted(values["span_overrides"].items())
            },
            "cells": cells,
            "contract_display": _actual_contract_display(
                cells["subject_contract_names"],
                cells["subject_contract_amount"],
            ),
        }
        records.append(
            _semantic_record(
                f"display:{identity}",
                cost_code=(
                    identity[len("scope:") :]
                    if identity.startswith("scope:")
                    else cells["recognized_cost_code"]
                ),
                split_result={"display_row": display_row},
            )
        )
    return records


def _display_value(value: Any) -> str:
    return "" if value is None else str(value)


def _actual_display_merge_identity(value: Any) -> str:
    text = str(value or "")
    return f"scope:{text[3:]}" if text.startswith("cc-") else text


def _actual_contract_display(
    scope_text: str,
    amount_text: str,
) -> dict[str, Any]:
    amount_lines = amount_text.splitlines() if amount_text else []
    parsed_amounts = []
    for ordinal, line in enumerate(amount_lines, start=1):
        contract_amount, separator, paid_amount = line.partition("/")
        if not separator:
            _fail(
                "actual_view_cost_code_contract_display_invalid",
                evidence={"line": line},
            )
        parsed_amounts.append(
            {
                "ordinal": ordinal,
                "contract_amount": contract_amount.strip(),
                "paid_amount": paid_amount.strip(),
                "display": line,
            }
        )
    return {
        "scope_text": scope_text,
        "amount_text": amount_text,
        "scope_lines": scope_text.splitlines() if scope_text else [],
        "amount_lines": parsed_amounts,
    }


def _validated_financial_contract(metadata: Mapping[str, Any]) -> dict[str, Any]:
    contract = metadata.get("financial_contract")
    if not isinstance(contract, Mapping):
        _fail("actual_view_financial_contract_missing")
    try:
        validated = validate_financial_contract(contract)
    except ValueError:
        _fail("actual_view_financial_contract_invalid")
    metrics = validated.get("metrics")
    if not isinstance(metrics, Mapping) or set(metrics) != set(METRIC_FIELDS):
        _fail("actual_view_financial_contract_incomplete")
    return validated


def _validate_summary_financial_binding(
    summary: Mapping[str, Any],
    financial: Mapping[str, Any],
) -> None:
    metrics = _financial_metrics(financial)
    for field, expected in metrics.items():
        if field not in summary or _decimal_text(summary[field]) != expected:
            _fail(f"actual_view_summary_financial_mismatch:{field}")
    if summary.get("financial_revision") != financial.get("revision"):
        _fail("actual_view_summary_financial_revision_mismatch")
    if summary.get("financial_content_hash") != financial.get("content_hash"):
        _fail("actual_view_summary_financial_hash_mismatch")


def _validate_actual_footer_binding(
    *,
    view_key: str,
    footer: Any,
    rows: list[dict[str, Any]],
    financial: Mapping[str, Any],
) -> None:
    """Bind mechanically provable displayed totals to retained source facts."""

    if view_key == "cost_summary":
        cells = _mapping(footer, "actual_view_footer_invalid:cost_summary")
        metrics = _mapping(financial.get("metrics"), "financial_metrics_invalid")
        for metric, provider_field in METRIC_FIELDS.items():
            if provider_field not in cells:
                _fail(f"actual_view_required_footer_missing:cost_summary:{provider_field}")
            if _decimal_text(cells[provider_field]) != _decimal_text(metrics[metric]):
                _fail(f"actual_view_footer_source_mismatch:cost_summary:{provider_field}")
        return
    if view_key == "contract_ledger":
        cells = _mapping(footer, "actual_view_footer_invalid:contract_ledger")
        headers = [
            row for row in rows if str(row.get("entity_type") or "") != "contract_ledger_line"
        ]
        lines = [row for row in rows if str(row.get("entity_type") or "") == "contract_ledger_line"]
        _require_footer_total(
            cells,
            view_key=view_key,
            field="led_contract_amount",
            expected=_sum_row_values(headers, "contract_amount"),
        )
        _require_footer_total(
            cells,
            view_key=view_key,
            field="led_scope_split_amount",
            expected=_sum_row_values(lines, "split_amount"),
        )
        return
    if view_key == "worker_roster":
        cells = _mapping(footer, "actual_view_footer_invalid:worker_roster")
        _require_footer_total(
            cells,
            view_key=view_key,
            field="wk_applied_amount",
            expected=_sum_row_values(rows, "wk_applied_amount"),
        )
        return
    if view_key == "off_process_cost":
        cells = _mapping(footer, "actual_view_footer_invalid:off_process_cost")
        for field, source_field in (
            ("op_amount", "amount"),
            ("op_paid_amount", "op_paid_amount"),
        ):
            _require_footer_total(
                cells,
                view_key=view_key,
                field=field,
                expected=_sum_row_values(rows, source_field),
            )


def _require_footer_total(
    footer: Mapping[str, Any],
    *,
    view_key: str,
    field: str,
    expected: Decimal,
) -> None:
    if field not in footer:
        _fail(f"actual_view_required_footer_missing:{view_key}:{field}")
    if _decimal_text(footer[field]) != _decimal_text(expected):
        _fail(f"actual_view_footer_source_mismatch:{view_key}:{field}")


def _sum_row_values(rows: list[dict[str, Any]], field: str) -> Decimal:
    return sum(
        (Decimal(_display_decimal_text(row["values"][field])) for row in rows),
        Decimal(),
    )


def _validate_composite_widget(
    view_key: str,
    widget: Mapping[str, Any],
    rows: list[dict[str, Any]],
) -> None:
    if set(widget) != set(COMPOSITE_WIDGET_FIELDS[view_key]):
        _fail(f"actual_view_widget_contract_invalid:{view_key}")
    if view_key == "project_budget":
        versions = _rows(widget.get("versions"), "project_budget_widget_versions_invalid")
        tabs = _rows(widget.get("tabs"), "project_budget_widget_tabs_invalid")
        current_id = str(widget.get("current_version_id") or "")
        current = widget.get("current_version")
        matches = [row for row in versions if str(row.get("version_id") or "") == current_id]
        source_versions = [
            {
                key: value
                for key, value in row.items()
                if key
                not in {
                    "source_declared_budget_amount",
                    "authoritative_budget_amount",
                    "budget_total_difference",
                }
            }
            for row in versions
        ]
        if (
            not versions
            or len(tabs) != 1
            or len(matches) != 1
            or current != matches[0]
            or _widget_source_values(rows) != source_versions
        ):
            _fail("actual_view_widget_source_mismatch:project_budget")
    elif view_key == "payment":
        if widget.get("schema_version") != "payment_widget.v1":
            _fail("actual_view_widget_schema_invalid:payment")
        timelines = _mapping(
            widget.get("timelines_by_granularity"),
            "payment_widget_timelines_invalid",
        )
        if set(timelines) != {"month", "week", "half_month", "quarter"}:
            _fail("actual_view_widget_granularity_incomplete:payment")
        canonical = widget.get("timelines")
        month = timelines["month"]
        month_matches = canonical == month
        if (
            not month_matches
            and isinstance(canonical, Mapping)
            and len(canonical) == 1
            and isinstance(month, Mapping)
        ):
            month_matches = next(iter(canonical.values())) == month
        if widget.get("granularity") != "month" or not month_matches:
            _fail("actual_view_widget_month_mismatch:payment")
    elif view_key == "metrics":
        for table in ("building", "benchmark", "contract"):
            value = widget.get(table)
            if not isinstance(value, Mapping) or not isinstance(value.get("rows"), list):
                _fail(f"actual_view_widget_table_invalid:metrics:{table}")
    elif view_key == "cost_report":
        snapshots = _rows(widget.get("snapshots"), "cost_report_widget_snapshots_invalid")
        if _widget_source_values(rows) != snapshots:
            _fail("actual_view_widget_source_mismatch:cost_report")


def _widget_source_values(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove runtime-only presentation fields before binding native widget rows."""

    presentation_fields = frozenset(PRESENTATION_STRUCTURE_FIELDS)
    return [
        {
            key: value
            for key, value in _mapping(
                row.get("values"),
                "actual_view_widget_row_values_invalid",
            ).items()
            if key not in presentation_fields
        }
        for row in rows
    ]


def _payment_compact_semantic_rows(
    widget: Mapping[str, Any],
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Rebuild payment semantics while binding every compact identity to the widget."""

    timelines = _mapping(widget.get("timelines"), "payment_widget_timelines_invalid")
    project_names = _mapping(
        widget.get("project_names"),
        "payment_widget_project_names_invalid",
    )
    amounts_by_project = _mapping(
        widget.get("amounts_by_project"),
        "payment_widget_amounts_invalid",
    )
    descriptions = _mapping(
        widget.get("desc_by_code"),
        "payment_widget_descriptions_invalid",
    )
    combined_by_code = _mapping(
        widget.get("combined_by_code"),
        "payment_widget_combined_codes_invalid",
    )
    incurred_by_project = _mapping(
        widget.get("incurred_total_by_project"),
        "payment_widget_incurred_invalid",
    )
    expected: dict[str, dict[str, Any]] = {}
    for raw_project_id, raw_timeline in sorted(timelines.items()):
        project_id = str(raw_project_id or "").strip()
        timeline = _mapping(raw_timeline, "payment_widget_timeline_invalid")
        if (
            not project_id
            or set(timeline) != {"project_id", "months", "by_code", "code_total"}
            or str(timeline.get("project_id") or "").strip() != project_id
        ):
            _fail("payment_widget_timeline_identity_invalid")
        raw_periods = timeline.get("months")
        if not isinstance(raw_periods, list):
            _fail("payment_widget_periods_invalid")
        periods = [str(period or "").strip() for period in raw_periods]
        if len(periods) != len(set(periods)):
            _fail("payment_widget_period_duplicate")
        period_starts: dict[str, str] = {}
        for period in periods:
            match = re.fullmatch(r"(\d{2})M(1[0-2]|[1-9])", period)
            if match is None:
                _fail("payment_widget_period_invalid")
            period_starts[period] = f"20{match.group(1)}-{int(match.group(2)):02d}-01"
        by_code = _mapping(timeline.get("by_code"), "payment_widget_codes_invalid")
        code_totals = _mapping(
            timeline.get("code_total"),
            "payment_widget_code_totals_invalid",
        )
        if set(by_code) != set(code_totals):
            _fail("payment_widget_code_total_coverage_mismatch")
        project_amounts = _mapping(
            amounts_by_project.get(project_id),
            "payment_widget_project_amounts_missing",
        )
        if project_id not in project_names or project_id not in incurred_by_project:
            _fail("payment_widget_project_binding_missing")
        for raw_code, raw_period_amounts in sorted(by_code.items()):
            code = str(raw_code or "").strip()
            period_amounts = _mapping(
                raw_period_amounts,
                "payment_widget_period_amounts_invalid",
            )
            if not code or set(period_amounts) != set(periods):
                _fail("payment_widget_code_period_coverage_mismatch")
            raw_code_amounts = project_amounts.get(code, {})
            code_amounts = _mapping(
                raw_code_amounts,
                "payment_widget_code_amounts_invalid",
            )
            total = sum(
                (Decimal(_decimal_text(period_amounts[period])) for period in periods),
                Decimal(),
            )
            if _decimal_text(code_totals[code]) != _decimal_text(total):
                _fail("payment_widget_code_total_mismatch")
            combined = str(combined_by_code.get(code) or code).strip()
            english_description = combined
            if combined.startswith(code):
                english_description = combined[len(code) :].strip()
            for period in periods:
                row_key = f"payment:{project_id}\x1f{code}\x1f{period_starts[period]}"
                if row_key in expected:
                    _fail("payment_widget_semantic_identity_duplicate")
                expected[row_key] = {
                    "project_id": project_id,
                    "project_name": str(project_names[project_id] or project_id),
                    "cost_code": code,
                    "cost_code_description": english_description,
                    "cost_code_description_zh": str(descriptions.get(code) or ""),
                    "budget_amount": code_amounts.get("budget", 0.0),
                    "dynamic_cost": code_amounts.get("dynamic", 0.0),
                    "incurred_cost": incurred_by_project[project_id],
                    "period_start": period_starts[period],
                    "period_label": period,
                    "payment_amount": period_amounts[period],
                }

    actual: dict[str, dict[str, Any]] = {}
    for row in rows:
        row_key = str(row.get("row_key") or "").strip()
        if (
            str(row.get("entity_type") or "") != "projection_row"
            or str(row.get("entity_id") or "").strip() != row_key
        ):
            _fail("payment_compact_identity_binding_invalid")
        if row_key in actual:
            _fail("payment_compact_identity_duplicate")
        actual[row_key] = row
    if set(actual) != set(expected):
        _fail(
            "payment_compact_widget_coverage_mismatch",
            evidence={
                "missing": sorted(set(expected) - set(actual)),
                "extra": sorted(set(actual) - set(expected)),
            },
        )

    rebuilt: list[dict[str, Any]] = []
    for row in rows:
        row_key = str(row["row_key"])
        values = _mapping(row.get("values"), "actual_view_values_invalid")
        expected_values = expected[row_key]
        for field in set(values) & set(expected_values):
            if _canonical(values[field]) != _canonical(expected_values[field]):
                _fail(f"payment_compact_value_mismatch:{field}")
        rebuilt.append({**row, "values": expected_values})
    return rebuilt


def _cost_summary_records(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for row in rows:
        values = dict(row["values"])
        project_id = str(values["summary_project_id"])
        records.append(
            _semantic_record(
                f"cost_summary:{project_id}",
                project=project_id,
                amount=values["summary_dynamic_cost"],
                incurred_cost=values["summary_incurred_cost"],
                paid_amount=values["summary_paid_amount"],
                pending_cost=values["summary_pending_cost"],
                dynamic_cost=values["summary_dynamic_cost"],
                remaining_unpaid=values["summary_remaining_payment"],
                budget_overrun=values["summary_budget_overrun"],
            )
        )
    return sorted(records, key=lambda row: row["record_identity"])


def _financial_contract_record(
    financial: Mapping[str, Any],
    *,
    scope_key: str,
) -> dict[str, Any]:
    scope = _mapping(financial.get("scope"), "financial_scope_invalid")
    project_ids = list(scope.get("project_ids") or [])
    if int(financial.get("project_count") or 0) != 1 or len(project_ids) != 1:
        _fail("actual_view_financial_project_detail_uncovered")
    project_id = str(project_ids[0] or scope_key)
    metrics = _mapping(financial.get("metrics"), "financial_metrics_invalid")
    return _semantic_record(
        f"cost_summary:{project_id}",
        project=project_id,
        amount=metrics["dynamic_cost"],
        incurred_cost=metrics["incurred_cost"],
        paid_amount=metrics["paid_amount"],
        pending_cost=metrics["pending_cost"],
        dynamic_cost=metrics["dynamic_cost"],
        remaining_unpaid=metrics["remaining_unpaid"],
        budget_overrun=metrics["budget_overrun"],
    )


def _project_budget_records(widget: Mapping[str, Any]) -> list[dict[str, Any]]:
    project_id = str(widget.get("project_id") or "").strip()
    tabs = _rows(widget.get("tabs"), "project_budget_tabs_invalid")
    tab = tabs[0]
    records = []
    for version in _rows(widget.get("versions"), "project_budget_versions_invalid"):
        version_id = str(version.get("version_id") or "").strip()
        if not project_id or not version_id:
            _fail("project_budget_identity_invalid")
        snapshot = {
            "version_id": version_id,
            "imported_at": str(version.get("imported_at") or ""),
            "imported_by": str(version.get("imported_by") or ""),
            "source_file_name": str(version.get("source_file_name") or ""),
            "source_sheet_name": str(version.get("source_sheet_name") or ""),
            "header_row_number": int(version.get("header_row_number") or 0),
            "summary_row_index": int(version.get("summary_row_index") or 0),
            "summary_row_manual": bool(version.get("summary_row_manual")),
            "original_columns": _json_value(version.get("original_columns_json"), list),
            "snapshot": _json_value(version.get("snapshot_json"), (list, dict)),
            "column_label_map": _json_value(version.get("column_label_map_json"), dict),
            "recognized": _json_value(version.get("recognized_json"), dict),
            "is_current": bool(version.get("is_current")),
            "tab_alias": str(tab.get("tab_alias") or ""),
            "tab_order": int(tab.get("tab_order") or 0),
            "tab_revision": int(tab.get("revision") or 0),
        }
        records.append(
            _semantic_record(
                f"project_budget:{project_id}:{version_id}",
                project=project_id,
                amount=version.get("budget_amount"),
                split_result=[snapshot],
            )
        )
    return sorted(records, key=lambda row: row["record_identity"])


def _cost_report_records(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for snapshot in _stable_cost_report_snapshots(rows):
        project_id = str(snapshot["project_id"])
        budget_version_id = str(snapshot["budget_version_id"])
        totals = _mapping(snapshot.get("totals"), "cost_report_totals_invalid")
        records.append(
            _semantic_record(
                f"cost_report:{project_id}:{budget_version_id}",
                project=project_id,
                amount=totals["dynamic"],
                dynamic_cost=totals["dynamic"],
                split_result=snapshot,
            )
        )
    return sorted(records, key=lambda row: row["record_identity"])


def _contract_records(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    headers: dict[str, dict[str, Any]] = {}
    lines: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        values = dict(row["values"])
        if str(row.get("entity_type") or "") == "contract_ledger_line":
            contract_id = str(values.get("contract_id") or "")
            if not contract_id:
                _fail("contract_line_parent_missing")
            lines.setdefault(contract_id, []).append(_selected(values, CONTRACT_LINE_FIELDS))
        else:
            contract_id = str(values.get("id") or "")
            if not contract_id or contract_id in headers:
                _fail("contract_header_identity_invalid")
            headers[contract_id] = values
    if set(lines) - set(headers):
        _fail("contract_line_orphan")
    records = []
    for contract_id, contract in headers.items():
        contract_lines = sorted(
            lines.get(contract_id, []), key=lambda row: str(row.get("id") or "")
        )
        records.append(
            _semantic_record(
                contract_id,
                project=str(contract.get("project_id") or ""),
                cost_code=(
                    sorted(str(line.get("scope_cost_code") or "") for line in contract_lines)
                    if contract_lines
                    else ""
                ),
                amount=contract.get("contract_amount"),
                contract_attribution=[contract_id],
                split_result={
                    "contract": _selected(contract, CONTRACT_HEADER_FIELDS),
                    "lines": contract_lines,
                },
            )
        )
    return sorted(records, key=lambda row: row["record_identity"])


def _correctness_identity(
    view_key: str,
    row: Mapping[str, Any],
    values: Mapping[str, Any],
) -> str:
    if view_key == "flow":
        return str(row.get("row_key") or "")
    if view_key == "cost_code":
        row_key = str(row.get("row_key") or "")
        identity = (
            str(values.get("row_id") or row_key) if not bool(values.get("is_group")) else row_key
        )
        if not identity:
            _fail("actual_view_cost_code_identity_missing")
        return identity
    if view_key == "supplier":
        vendor_id = str(values.get("vendor_id") or "")
        if vendor_id:
            return f"supplier-{vendor_id}"
        name = str(values.get("vendor_name") or "").strip()
        if not name:
            return "supplier-empty"
        return f"supplier-na-{name}"
    category = str(values.get("fee_category") or "").strip()
    if not category:
        _fail("actual_view_fee_category_identity_missing")
    code = str(values.get("scope_cost_code") or "").strip()
    return f"fee-{category}-{code}" if code else f"fee-{category}"


def _metric_record(identity: str, metric: str, value: Any) -> dict[str, Any]:
    display_value = _display_decimal_text(value)
    kwargs: dict[str, Any] = {"amount": display_value}
    if "incurred" in metric and "unincurred" not in metric:
        kwargs["incurred_cost"] = display_value
    elif "paid" in metric:
        kwargs["paid_amount"] = display_value
    elif "pending" in metric or "unincurred" in metric:
        kwargs["pending_cost"] = display_value
    elif "dynamic" in metric:
        kwargs["dynamic_cost"] = display_value
    elif "remaining" in metric:
        kwargs["remaining_unpaid"] = display_value
    elif "overrun" in metric:
        kwargs["budget_overrun"] = display_value
    return _semantic_record(identity, **kwargs)


def _semantic_record(
    identity: str,
    *,
    project: Any = "",
    cost_code: Any = "",
    amount: Any = 0,
    contract_attribution: Any = None,
    split_result: Any = None,
    incurred_cost: Any = 0,
    paid_amount: Any = 0,
    pending_cost: Any = 0,
    dynamic_cost: Any = 0,
    remaining_unpaid: Any = 0,
    budget_overrun: Any = 0,
    deleted: bool = False,
) -> dict[str, Any]:
    clean_identity = str(identity or "").strip()
    if not clean_identity:
        _fail("actual_view_semantic_identity_missing")
    return {
        "record_identity": clean_identity,
        "project": deepcopy(project),
        "cost_code": deepcopy(cost_code),
        "amount": _decimal_text(amount),
        "contract_attribution": deepcopy(contract_attribution or []),
        "split_result": deepcopy(split_result if split_result is not None else []),
        "incurred_cost": _decimal_text(incurred_cost),
        "paid_amount": _decimal_text(paid_amount),
        "pending_cost": _decimal_text(pending_cost),
        "dynamic_cost": _decimal_text(dynamic_cost),
        "remaining_unpaid": _decimal_text(remaining_unpaid),
        "budget_overrun": _decimal_text(budget_overrun),
        "deleted": bool(deleted),
    }


def _reference_semantic_record(row: Mapping[str, Any]) -> dict[str, Any]:
    if any(field not in row for field in (*SEMANTIC_FIELDS, "revision")):
        _fail("reference_view_semantic_record_incomplete")
    return _semantic_record(
        str(row["record_identity"]),
        project=row["project"],
        cost_code=row["cost_code"],
        amount=row["amount"],
        contract_attribution=row["contract_attribution"],
        split_result=row["split_result"],
        incurred_cost=row["incurred_cost"],
        paid_amount=row["paid_amount"],
        pending_cost=row["pending_cost"],
        dynamic_cost=row["dynamic_cost"],
        remaining_unpaid=row["remaining_unpaid"],
        budget_overrun=row["budget_overrun"],
        deleted=bool(row["deleted"]),
    )


def _financial_metrics(financial: Mapping[str, Any]) -> dict[str, str]:
    metrics = _mapping(financial.get("metrics"), "financial_metrics_invalid")
    return {field: _decimal_text(metrics[field]) for field in FINANCE_SURFACE_FIELDS}


def _canonical_finance_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, item in value.items():
        normalized[str(key)] = (
            _decimal_text(item)
            if str(key) in {*FINANCE_SURFACE_FIELDS, "amount"}
            else _canonical(item)
        )
    return normalized


def _canonical_composite_widget(
    view_key: str,
    widget: Mapping[str, Any],
) -> dict[str, Any]:
    if view_key == "project_budget":
        project_id = str(widget.get("project_id") or "")
        versions = [
            _canonical_project_budget_version(row, project_id=project_id)
            for row in _rows(widget.get("versions"), "project_budget_widget_versions_invalid")
        ]
        tabs = [
            {
                "project_id": str(row.get("project_id") or project_id),
                "tab_alias": str(row.get("tab_alias") or ""),
                "tab_order": int(row.get("tab_order") or 0),
                "revision": int(row.get("revision") or 0),
            }
            for row in _rows(widget.get("tabs"), "project_budget_widget_tabs_invalid")
        ]
        current_version_id = str(widget.get("current_version_id") or "")
        current = next(
            (row for row in versions if str(row.get("version_id") or "") == current_version_id),
            None,
        )
        return _canonical(
            {
                "schema_version": str(widget.get("schema_version") or ""),
                "project_id": project_id,
                "project_ids": list(widget.get("project_ids") or []),
                "versions": versions,
                "tabs": tabs,
                "current_version_id": current_version_id,
                "current_version": current,
                "summary": _mapping(
                    widget.get("summary"),
                    "project_budget_widget_summary_invalid",
                ),
            }
        )
    if view_key == "cost_report":
        return _canonical(
            {
                "schema_version": str(widget.get("schema_version") or ""),
                "snapshots": _stable_cost_report_snapshots(
                    _rows(widget.get("snapshots"), "cost_report_widget_snapshots_invalid")
                ),
                "capture_action": _mapping(
                    widget.get("capture_action"),
                    "cost_report_capture_action_invalid",
                ),
                "history_action": _mapping(
                    widget.get("history_action"),
                    "cost_report_history_action_invalid",
                ),
                "export_authority": str(widget.get("export_authority") or ""),
            }
        )
    return _canonical(widget)


def _canonical_project_budget_version(
    row: Mapping[str, Any],
    *,
    project_id: str,
) -> dict[str, Any]:
    def _structured(field: str, alias: str, expected: type[Any]) -> Any:
        value = row.get(field, row.get(alias))
        return _json_value(value, expected)

    return {
        "project_id": str(row.get("project_id") or project_id),
        "version_id": str(row.get("version_id") or ""),
        "imported_at": str(row.get("imported_at") or ""),
        "imported_by": str(row.get("imported_by") or ""),
        "budget_amount": deepcopy(row.get("budget_amount")),
        "source_file_name": str(row.get("source_file_name") or ""),
        "source_sheet_name": str(row.get("source_sheet_name") or ""),
        "header_row_number": int(row.get("header_row_number") or 0),
        "summary_row_index": int(row.get("summary_row_index") or 0),
        "summary_row_manual": bool(row.get("summary_row_manual")),
        "original_columns": _structured(
            "original_columns",
            "original_columns_json",
            list,
        ),
        "snapshot": _structured("snapshot", "snapshot_json", (list, dict)),
        "column_label_map": _structured(
            "column_label_map",
            "column_label_map_json",
            dict,
        ),
        "recognized": _structured("recognized", "recognized_json", dict),
        "is_current": bool(row.get("is_current")),
        "revision": int(row.get("revision") or 0),
    }


def _stable_cost_report_snapshots(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Select one deterministic capture per project and normalize P1 totals."""

    selected: dict[str, tuple[tuple[int, int, int, str], dict[str, Any]]] = {}
    for row in rows:
        project_id = str(row.get("project_id") or "").strip()
        if not project_id:
            _fail("cost_report_project_identity_invalid")
        snapshot = _json_value(row.get("snapshot_json"), dict)
        try:
            rank = (
                int(snapshot.get("output_revision") or 0),
                int(snapshot.get("project_rollup_revision") or 0),
                int(row.get("revision") or 0),
                str(row.get("created_at") or ""),
            )
        except (TypeError, ValueError):
            _fail("cost_report_snapshot_revision_invalid")
        if any(value < 0 for value in rank[:3]):
            _fail("cost_report_snapshot_revision_invalid")
        current = selected.get(project_id)
        if current is None or rank > current[0]:
            selected[project_id] = (rank, row)
        elif rank == current[0]:
            if _canonical_cost_report_snapshot(row) != _canonical_cost_report_snapshot(current[1]):
                _fail("cost_report_snapshot_authority_conflict")
            if str(row.get("id") or "") > str(current[1].get("id") or ""):
                selected[project_id] = (rank, row)
    return [
        _canonical_cost_report_snapshot(selected[project_id][1]) for project_id in sorted(selected)
    ]


def _canonical_cost_report_snapshot(row: Mapping[str, Any]) -> dict[str, Any]:
    project_id = str(row.get("project_id") or "").strip()
    budget_version_id = str(row.get("budget_version_id") or "").strip()
    if not project_id or not budget_version_id:
        _fail("cost_report_snapshot_identity_invalid")
    raw_snapshot = row.get("snapshot_json")
    snapshot = _json_value(raw_snapshot, dict)
    if isinstance(snapshot.get("totals"), Mapping):
        raw_totals = dict(snapshot["totals"])
        totals = {
            "budget": _decimal_text(raw_totals.get("budget")),
            "incurred": _decimal_text(raw_totals.get("incurred")),
            "dynamic": _decimal_text(raw_totals.get("dynamic")),
            "unincurred": _decimal_text(raw_totals.get("unincurred")),
            "overrun": _decimal_text(raw_totals.get("overrun")),
            "surplus": _decimal_text(raw_totals.get("surplus")),
        }
    else:
        rollup = _mapping(
            snapshot.get("project_rollup"),
            "cost_report_project_rollup_invalid",
        )
        facts = _rows(
            rollup.get("financial_by_cost_code"),
            "cost_report_financial_facts_invalid",
        )
        totals = {
            "budget": _decimal_text(
                sum(
                    (Decimal(str(item.get("own_budget_amount") or 0)) for item in facts),
                    Decimal(),
                )
            ),
            "incurred": _decimal_text(
                sum(
                    (Decimal(str(item.get("footer_incurred_amount") or 0)) for item in facts),
                    Decimal(),
                )
            ),
            "dynamic": _decimal_text(
                sum(
                    (Decimal(str(item.get("footer_dynamic_amount") or 0)) for item in facts),
                    Decimal(),
                )
            ),
            "unincurred": _decimal_text(
                sum(
                    (Decimal(str(item.get("footer_pending_amount") or 0)) for item in facts),
                    Decimal(),
                )
            ),
            "overrun": _decimal_text(
                sum(
                    (Decimal(str(item.get("footer_budget_overrun") or 0)) for item in facts),
                    Decimal(),
                )
            ),
            "surplus": _decimal_text(
                sum(
                    (Decimal(str(item.get("footer_budget_surplus") or 0)) for item in facts),
                    Decimal(),
                )
            ),
        }
    return {
        "project_id": project_id,
        "project_name": str(row.get("project_name") or ""),
        "budget_version_id": budget_version_id,
        "totals": totals,
    }


def _validate_actual_record_count(
    summary: Mapping[str, Any],
    rows: list[dict[str, Any]],
) -> None:
    if int(summary.get("record_count", -1)) != len(rows):
        _fail("actual_view_record_count_mismatch")


def _selected(row: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: deepcopy(row.get(field)) for field in fields}


def _json_value(value: Any, expected: type[Any] | tuple[type[Any], ...]) -> Any:
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            _fail("project_budget_json_invalid")
    if not isinstance(parsed, expected):
        _fail("project_budget_json_invalid")
    return deepcopy(parsed)


def _decimal_text(value: Any) -> str:
    try:
        decimal_value = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, TypeError, ValueError):
        _fail("actual_view_numeric_value_invalid")
    if decimal_value == 0:
        return "0"
    return format(decimal_value.normalize(), "f")


def _display_decimal_text(value: Any) -> str:
    """Normalize one numeric value emitted by the real Qt presentation layer."""

    normalized = value
    if isinstance(value, str):
        display_text = value.strip()
        if not display_text:
            normalized = 0
        elif _QT_DISPLAY_DECIMAL.fullmatch(display_text) is None:
            _fail("actual_view_numeric_value_invalid")
        else:
            normalized = display_text.replace(",", "")
    return _decimal_text(normalized)


def normalize_display_decimal_text(value: Any) -> str:
    """Public actual-display boundary for strict Qt numeric normalization."""

    return _display_decimal_text(value)


def _canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, tuple):
        return [_canonical(item) for item in value]
    return value


def _without_cross_system_revisions(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _without_cross_system_revisions(item)
            for key, item in value.items()
            if str(key) != "revision"
        }
    if isinstance(value, list):
        return [_without_cross_system_revisions(item) for item in value]
    if isinstance(value, tuple):
        return [_without_cross_system_revisions(item) for item in value]
    return value


def _mapping(value: Any, code: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail(code)
    return dict(value)


def _rows(value: Any, code: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(row, Mapping) for row in value):
        _fail(code)
    return [dict(row) for row in value]


def _fail(
    code: str,
    *,
    evidence: Mapping[str, Any] | None = None,
) -> None:
    raise SemanticViewSurfaceError(code, evidence=evidence)

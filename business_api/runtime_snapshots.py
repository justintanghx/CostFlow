"""Complete, UI-facing cloud snapshot envelopes.

Provider read models intentionally keep their own keyset pagination and native
shapes.  This module is the single boundary that turns those internal pages
into one complete, revision-bound payload for the desktop runtime.  The UI does
not infer entity identity, editable fields, or mutation routes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from costflow.services.cloud_dropdown_candidates import source_key_for_field
from costflow.services.cloud_runtime import canonical_preferences_hash
from costflow.services.runtime_presentation import (
    COST_CODE_DISPLAY_FIELDS as COST_CODE_DISPLAY_FIELDS,
)
from costflow.services.runtime_presentation import (
    PRESENTATION_CONTRACT_VERSION,
    missing_presentation_requirements,
    normalize_runtime_presentation_row,
    presentation_contract_payload,
    presentation_state,
    presentation_widget_fields,
    semantic_presentation_total_count,
    validate_runtime_presentation_rows,
)

from .financial_consistency import validate_financial_contract
from .widget_projections import cost_report_widget_payload, project_budget_widget_payload

SCHEMA_VERSION = "cloud_ui_snapshot.v1"

CONTRACT_LEDGER_FIELDS = {
    "led_seq": "sequence",
    "led_projects": "project_id",
    "led_scope": "contract_name",
    "led_vendor_name": "vendor_name",
    "led_recognized_vendor": "recognized_vendor_name",
    "led_contracting_method": "contracting_method",
    "led_award_status": "award_status",
    "led_contract_amount": "contract_amount",
    "led_signed_date": "signed_date",
    "led_remark": "remark",
    "led_preview_link": "preview_url",
    "led_download_link": "download_url",
}

CONTRACT_LEDGER_DISPLAY_FIELDS = {
    **CONTRACT_LEDGER_FIELDS,
    "led_projects": "project_name",
}

CONTRACT_LEDGER_LINE_FIELDS = {
    "led_split_project": "project_id",
    "led_scope_code": "scope_cost_code",
    "led_scope_split_amount": "split_amount",
}

CONTRACT_LEDGER_LINE_DISPLAY_FIELDS = {
    **CONTRACT_LEDGER_LINE_FIELDS,
    "led_split_project": "project_name",
}

COST_CODE_DICT_FIELDS = {
    "ccd_code": "code",
    "ccd_desc": "description",
    "ccd_desc_zh": "desc_zh",
    "ccd_scope_en": "scope_en",
    "ccd_scope_zh": "scope_zh",
}

OFF_PROCESS_COST_FIELDS = {
    "op_project": "project_id",
    "op_attributed_contract": "contract_ids",
    "op_cost_code": "cost_code",
    "op_payee": "payee",
    "op_amount": "amount",
    "op_cost_item": "cost_item",
    "op_cost_desc": "cost_desc",
    "op_pay_date": "pay_date",
    "op_include_dynamic": "include_in_dynamic",
    "op_paid_amount": "op_paid_amount",
}

OFF_PROCESS_COST_DISPLAY_FIELDS = {
    **OFF_PROCESS_COST_FIELDS,
    "op_project": "project_name",
}

SUPPLIER_VALUE_FIELDS = {"supplier_name": "vendor_name"}

FLOW_VALUE_FIELDS = {
    "attributed_contract": "contract_ids",
    "flow_amount": "flow_amount",
    "split_amount": "split_amount",
}


READ_ONLY_DERIVED_FIELDS_BY_VIEW = {
    "contract_ledger": frozenset(
        {
            "led_seq",
            "led_preview_link",
            "led_download_link",
        }
    ),
    "cost_code_dict": frozenset({"ccd_code"}),
    "off_process_cost": frozenset({"op_paid_amount"}),

}

VIEW_ALIASES = {
    "contracts": "contract_ledger",
    "contract": "contract_ledger",
    "cost_reports": "cost_report",
    "off_process_costs": "off_process_cost",
    "project_budgets": "project_budget",
    "projects": "project_master",
    "vendors": "vendor_master",

}

PAGED_COLLECTIONS: dict[str, tuple[str, ...]] = {
    "ai_cost_analysis": ("rows",),
    "contract_ledger": ("contracts", "lines"),
    "cost_code": ("rows",),
    "cost_code_dict": ("rows",),
    "cost_report": ("snapshots",),
    "fee_category": ("rows",),
    "flow": ("details",),
    "flow_projection": ("details",),
    "knowledge_base": ("rows",),
    "metrics": ("rows",),
    "payment": ("rows",),
    "project_budget": ("versions",),
    "reconciliation_results": ("rows",),
    "source_import_versions": ("rows",),
    "source_metadata": ("rows",),
    "source_transactions": ("rows",),
    "source_versions": ("rows",),
    "supplier": ("rows",),

}

PROJECT_INFO_PROFILE_FIELDS = {
    "project_info_project_type": "project_type",
    "project_info_cost_owner": "cost_owner",
    "project_info_latest_progress": "latest_progress",
    "project_info_area_type": "area_type",
    "project_info_house_type": "house_type",
    "project_info_floor_count": "floor_count",
    "project_info_construction_type": "construction_type",
    "project_info_zone": "zone",
    "project_info_occupancy_group": "occupancy_group",
    "project_info_plot_area": "plot_area",
    "project_info_main_living_area": "main_living_area",
    "project_info_main_floor_1_area": "main_floor_1_area",
    "project_info_main_floor_2_area": "main_floor_2_area",
    "project_info_main_floor_3_area": "main_floor_3_area",
    "project_info_main_garage_area": "main_garage_area",
    "project_info_main_porch_area": "main_porch_area",
    "project_info_main_balcony_deck_area": "main_balcony_deck_area",
    "project_info_main_exterior_wall_area": "main_exterior_wall_area",
    "project_info_main_roof_area": "main_roof_area",
    "project_info_adu_living_area": "adu_living_area",
    "project_info_adu_garage_area": "adu_garage_area",
    "project_info_adu_porch_area": "adu_porch_area",
    "project_info_adu_balcony_deck_area": "adu_balcony_deck_area",
    "project_info_adu_exterior_wall_area": "adu_exterior_wall_area",
    "project_info_adu_roof_area": "adu_roof_area",
    "project_info_show_in_cost_summary": "show_in_cost_summary",
}

PROJECT_INFO_VALUE_FIELDS = {
    "project_info_project_id": "project_number",
    "project_info_project_name": "project_name",
    "project_info_is_sub_row": "is_sub_row",
    "project_info_project_type": "project_type",
    "project_info_cost_owner": "project_cost_owner",
    "project_info_latest_progress": "project_latest_progress",
    "project_info_area_type": "area_type",
    "project_info_house_type": "house_type",
    "project_info_floor_count": "floor_count",
    "project_info_construction_type": "construction_type",
    "project_info_zone": "zone",
    "project_info_occupancy_group": "occupancy_group",
    "project_info_plot_area": "plot_area",
    "project_info_building_area": "building_area",
    "project_info_main_building_area": "main_building_area",
    "project_info_adu_building_area": "adu_building_area",
    "project_info_living_area": "living_area",
    "project_info_garage_area": "garage_area",
    "project_info_porch_balcony_deck_area": "porch_balcony_deck_area",
    "project_info_exterior_wall_area": "exterior_wall_area",
    "project_info_roof_area": "roof_area",
    "project_info_main_living_area": "main_living_area",
    "project_info_main_floor_1_area": "main_floor_1_area",
    "project_info_main_floor_2_area": "main_floor_2_area",
    "project_info_main_floor_3_area": "main_floor_3_area",
    "project_info_main_garage_area": "main_garage_area",
    "project_info_main_porch_area": "main_porch_area",
    "project_info_main_balcony_deck_area": "main_balcony_deck_area",
    "project_info_main_exterior_wall_area": "main_exterior_wall_area",
    "project_info_main_roof_area": "main_roof_area",
    "project_info_adu_living_area": "adu_living_area",
    "project_info_adu_garage_area": "adu_garage_area",
    "project_info_adu_porch_area": "adu_porch_area",
    "project_info_adu_balcony_deck_area": "adu_balcony_deck_area",
    "project_info_adu_exterior_wall_area": "adu_exterior_wall_area",
    "project_info_adu_roof_area": "adu_roof_area",
    "project_info_show_in_cost_summary": "show_in_cost_summary",
}

DISPLAY_VALUE_FIELDS_BY_VIEW = {
    "cost_code_dict": COST_CODE_DICT_FIELDS,
    "flow": FLOW_VALUE_FIELDS,
    "flow_projection": FLOW_VALUE_FIELDS,
    "off_process_cost": OFF_PROCESS_COST_DISPLAY_FIELDS,
    "project_info": PROJECT_INFO_VALUE_FIELDS,
    "supplier": SUPPLIER_VALUE_FIELDS,

}


def canonical_view_key(view_key: str) -> str:
    clean = str(view_key or "").strip().replace("-", "_")
    return VIEW_ALIASES.get(clean, clean)


def merge_runtime_pages(view_key: str, pages: Sequence[Any]) -> Any:
    """Merge provider pages without duplicating non-paged presentation metadata."""
    if not pages:
        return {}
    first = pages[0]
    if not isinstance(first, dict):
        if len(pages) != 1:
            raise ValueError("non-object runtime snapshot cannot be paginated")
        return first
    merged = dict(first)
    clean_view = canonical_view_key(view_key)
    collections = PAGED_COLLECTIONS.get(clean_view, ())
    seen_collection_identities: dict[str, set[tuple[str, ...]]] = {
        key: set() for key in collections
    }
    for key in collections:
        merged[key] = []
        _extend_unique_collection(
            merged[key],
            first.get(key) or [],
            view_key=clean_view,
            collection_key=key,
            seen=seen_collection_identities[key],
        )
    expected_revision = str(first.get("projection_revision") or "")
    expected_contract_links = first.get("contract_links")
    for page in pages[1:]:
        if not isinstance(page, dict):
            raise ValueError("runtime snapshot page shape changed during pagination")
        if str(page.get("projection_revision") or "") != expected_revision:
            raise ValueError("runtime snapshot revision changed during pagination")
        if page.get("contract_links") != expected_contract_links:
            raise ValueError("runtime snapshot contract links changed during pagination")
        for key in collections:
            _extend_unique_collection(
                merged[key],
                page.get(key) or [],
                view_key=clean_view,
                collection_key=key,
                seen=seen_collection_identities[key],
            )
    source_complete = all(
        bool(page.get("source_complete", page.get("complete", False)))
        for page in pages
        if isinstance(page, dict)
    )
    merged["has_more"] = False
    merged["next_cursor"] = ""
    merged["complete"] = source_complete
    if any("source_complete" in page for page in pages if isinstance(page, dict)):
        merged["source_complete"] = source_complete
    if any(
        "empty_authority_verified" in page
        for page in pages
        if isinstance(page, dict)
    ):
        merged["empty_authority_verified"] = bool(
            source_complete
            and all(
                bool(page.get("empty_authority_verified"))
                for page in pages
                if isinstance(page, dict)
            )
        )
    merged.pop("canonical_hash", None)
    if clean_view == "project_budget":
        widget_payload = project_budget_widget_payload(merged)
        merged["widget_payload"] = widget_payload
    elif clean_view == "cost_report":
        merged["widget_payload"] = cost_report_widget_payload(merged)
    return merged


def attach_financial_contract(
    payload: Mapping[str, Any],
    contract: Mapping[str, Any],
    *,
    scope_key: str,
    project_ids: Sequence[str],
    allow_financial_project_subset: bool = False,
) -> dict[str, Any]:
    """Bind one authorized financial definition to a complete runtime payload."""
    bound = validate_financial_contract(contract)
    contract_scope = _json_object(bound.get("scope"))
    expected_projects = sorted(
        {str(project_id or "").strip() for project_id in project_ids if str(project_id or "").strip()}
    )
    actual_projects = sorted(str(item or "").strip() for item in contract_scope.get("project_ids") or ())
    projects_match = (
        set(actual_projects).issubset(expected_projects)
        if allow_financial_project_subset
        else actual_projects == expected_projects
    )
    if (
        str(contract_scope.get("scope_key") or "").strip() != str(scope_key or "").strip()
        or not projects_match
    ):
        raise ValueError("financial contract scope mismatch")
    projection_revision = str(payload.get("projection_revision") or "").strip()
    if projection_revision.startswith("cost_summary:"):
        try:
            expected_revision = int(projection_revision.rsplit(":", 1)[1])
        except (TypeError, ValueError) as exc:
            raise ValueError("cost summary projection revision is invalid") from exc
        project_revisions = _json_object(bound.get("project_revisions"))
        scoped_revisions = payload.get("project_financial_revisions")
        mismatched = (dict(scoped_revisions) != project_revisions if isinstance(scoped_revisions, Mapping)
                      else any(int(value or 0) != expected_revision for value in project_revisions.values()))
        if mismatched:
            raise ValueError("cost summary financial contract revision mismatch")
    attached = dict(payload)
    attached["financial_contract"] = bound
    return attached


def normalize_runtime_snapshot(
    view_key: str,
    payload: Any,
    *,
    preferences: Mapping[str, Any] | None = None,
    candidate_sources: Mapping[str, Any] | None = None,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
    consume_flow_rows: bool = False,
) -> dict[str, Any]:
    """Return a complete UI projection with server-declared mutation routes.

    consume_flow_rows transfers ownership of details to this function. Its
    entries are replaced progressively; discard the candidate on any failure.
    Ordinary callers retain their original input without mutation.
    """
    clean_view = canonical_view_key(view_key)
    native = dict(payload) if isinstance(payload, dict) else {"rows": list(payload or [])}
    native.setdefault("view_key", clean_view)
    if clean_view == "project_budget":
        # Rebuild after the financial contract is attached.  The raw workbook
        # keeps its declared total; the widget publishes bottom-up authority and
        # explicit mismatch metadata from that same contract.
        native["widget_payload"] = project_budget_widget_payload(native)
    elif clean_view == "cost_report" and "widget_payload" not in native:
        native["widget_payload"] = cost_report_widget_payload(native)
    owned_rows = None
    if consume_flow_rows:
        owned_rows = native.get("details")
        if (clean_view != "flow" or type(owned_rows) is not list
                or any(not isinstance(row, Mapping) for row in owned_rows)):
            raise ValueError("consumed FLOW input must be an owned list of rows")
    source_rows = owned_rows if owned_rows is not None else _source_rows(clean_view, native)
    source_empty = not source_rows
    candidate_sources = {str(key): dict(value) for key, value in (candidate_sources or {}).items()}
    if clean_view in {"flow", "cost_code", "off_process_cost"}:
        from .contract_candidates import iter_bound_contract_candidates

        source_rows = iter_bound_contract_candidates(source_rows, candidate_sources,
            allocation_lines=clean_view in {"flow", "cost_code"})
    native.setdefault(
        "source_complete",
        bool(native.get("complete", False)),
    )
    native.setdefault(
        "empty_authority_verified",
        bool(
            native["source_complete"]
            and source_empty
            and not bool(native.get("has_more"))
        ),
    )
    rows = owned_rows if owned_rows is not None else []
    edit_templates = {}
    value_layouts = {}
    if owned_rows is not None:
        from costflow.services.flow_row_profiles import FlowProfileInterner

        profiles = FlowProfileInterner()
    for position, row in enumerate(source_rows):
        normalized_row = _normalize_row(
            clean_view,
            row,
            native,
            candidate_sources=candidate_sources,
            presentation_contract_version=presentation_contract_version,
            flow_edit_templates=edit_templates if owned_rows is not None else None,
        )
        if owned_rows is not None:
            profiles.apply(normalized_row)
            from costflow.services.flow_column_values import pack_flow_values

            normalized_row["values"] = pack_flow_values(normalized_row["values"], value_layouts)
            rows[position] = normalized_row
        else:
            rows.append(normalized_row)
    # These dictionaries were just created above and are owned by this builder.
    # Validate in place without duplicating the complete row/value collection.
    validate_runtime_presentation_rows(
        clean_view,
        rows,
        allow_external_parents=(clean_view == "flow" and bool(native.get("page_cursor"))),
        copy_rows=False,
    )
    presentation = _presentation(
        clean_view,
        native,
        presentation_contract_version=presentation_contract_version,
    )
    expected_project_ids = tuple(
        str(value or "").strip()
        for value in native.get("project_ids") or ()
        if str(value or "").strip()
    )
    single_project_id = str(native.get("project_id") or "").strip()
    if not expected_project_ids and single_project_id and single_project_id != "__org__":
        expected_project_ids = (single_project_id,)
    if expected_project_ids and native["source_complete"] is True:
        evidence = dict(presentation.get("authority_evidence") or {})
        evidence["project_row_counts"] = _runtime_project_row_counts(
            clean_view,
            rows,
            expected_project_ids,
        )
        presentation["authority_evidence"] = evidence
    missing_requirements = missing_presentation_requirements(
        clean_view,
        rows,
        presentation,
        native,
        presentation_contract_version,
    )
    total_count = _semantic_total_count(clean_view, native=native, rows=rows, presentation=presentation)
    state, missing_requirements = presentation_state(
        native,
        total_count=total_count,
        missing_requirements=missing_requirements,
    )
    normalized = {
        "schema_version": SCHEMA_VERSION,
        "view_key": clean_view,
        "presentation_contract_version": presentation_contract_version,
        "state": state,
        "missing_requirements": list(missing_requirements),
        "total_count": total_count,
        "complete": bool(native.get("source_complete", native.get("complete", False))),
        "projection_revision": (
            str(native.get("projection_revision"))
            if native.get("projection_revision") is not None
            else "0"
        ),
        "generated_at": str(native.get("generated_at") or ""),
        "rows": rows,
        "presentation": presentation,
        "preferences": normalize_runtime_preferences(clean_view, preferences),
    }
    if candidate_sources:
        normalized["candidate_sources"] = {
            str(key): dict(value)
            for key, value in candidate_sources.items()
            if str(key).strip() and isinstance(value, Mapping)
        }
    if clean_view == "flow" and "logical_hash" in native:
        normalized["paging"] = {
            "cursor": str(native.get("page_cursor") or ""),
            "next_cursor": str(native.get("next_cursor") or ""),
            "has_more": bool(native.get("has_more")),
            "page_count": len(rows),
            "total_count": _int(native.get("total_count")),
            "logical_hash": str(native.get("logical_hash") or ""),
            "base_total_count": _int(
                native.get("base_total_count", native.get("total_count"))
            ),
            "base_logical_hash": str(
                native.get("base_logical_hash") or native.get("logical_hash") or ""
            ),
            "query_hash": str(native.get("query_hash") or ""),
            "full_content_hash": str(native.get("full_content_hash") or ""),
            "result_content_hash": str(
                native.get("result_content_hash") or native.get("full_content_hash") or ""
            ),
        }
    return normalized


def normalize_runtime_preferences(view_key: str, preferences: Mapping[str, Any] | None) -> dict[str, Any]:
    """Account preferences are a small overlay, independent of shared rows."""
    pref = dict(preferences or {})
    envelope = {
        "view_key": canonical_view_key(view_key),
        "preferences": _json_object(pref.get("preferences") or pref.get("preferences_json")),
        "revision": _int(pref.get("revision")),
    }
    envelope["content_hash"] = canonical_preferences_hash(envelope)
    return envelope


def _runtime_project_row_counts(
    view_key: str,
    rows: list[dict[str, Any]],
    project_ids: tuple[str, ...],
) -> dict[str, int]:
    counts = {project_id: 0 for project_id in project_ids}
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
        return counts
    for row in rows:
        values = row.get("values") if isinstance(row.get("values"), dict) else {}
        project_id = str(values.get(field) or "").strip()
        if project_id in counts:
            counts[project_id] += 1
    return counts


def _semantic_total_count(
    view_key: str,
    *,
    native: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    presentation: Mapping[str, Any],
) -> int:
    """Count the actual visible authority for grid and composite views."""

    if view_key == "flow":
        return _int(native.get("total_count"))
    return semantic_presentation_total_count(view_key, rows, presentation)


def _source_rows(view_key: str, native: Mapping[str, Any]) -> list[dict[str, Any]]:
    if view_key == "contract_ledger":
        contracts: list[dict[str, Any]] = []
        contract_ids: set[str] = set()
        for sequence, raw in enumerate(native.get("contracts") or [], start=1):
            if not isinstance(raw, Mapping):
                continue
            row = dict(
                raw,
                row_kind="contract",
                level=0,
                is_group=False,
                cost_code_level=1,
                parent_row_key="",
            )
            row.setdefault("sequence", str(sequence))
            row.setdefault("recognized_vendor_name", row.get("vendor_name") or "")
            contract_id = str(row.get("id") or row.get("row_key") or "").strip()
            if not contract_id or contract_id in contract_ids:
                raise ValueError("contract ledger contains an ambiguous contract identity")
            contract_ids.add(contract_id)
            contracts.append(row)
        lines_by_contract: dict[str, list[dict[str, Any]]] = {
            contract_id: [] for contract_id in contract_ids
        }
        for raw in native.get("lines") or []:
            if not isinstance(raw, Mapping):
                continue
            line = dict(raw, row_kind="line")
            contract_id = str(line.get("contract_id") or "").strip()
            if contract_id not in lines_by_contract:
                raise ValueError("contract ledger contains an orphan split line")
            line.update(
                level=1,
                is_group=False,
                cost_code_level=2,
                parent_row_key=contract_id,
            )
            lines_by_contract[contract_id].append(line)
        rows: list[dict[str, Any]] = []
        for contract in contracts:
            contract_id = str(contract.get("id") or contract.get("row_key") or "").strip()
            rows.append(contract)
            rows.extend(lines_by_contract[contract_id])
        return rows
    key = {
        "cost_report": "snapshots",
        "flow": "details",
        "flow_projection": "details",
        "project_budget": "versions",
    }.get(view_key, "rows")
    if view_key == "flow":
        # Binding and normalization each copy the current row before changing it;
        # retaining references avoids another complete set of raw dictionaries.
        return [row for row in native.get(key) or [] if isinstance(row, Mapping)]
    return [dict(row) for row in native.get(key) or [] if isinstance(row, Mapping)]


def _normalize_row(
    view_key: str,
    raw: Mapping[str, Any],
    native: Mapping[str, Any],
    *,
    candidate_sources: Mapping[str, Any] | None,
    presentation_contract_version: str,
    flow_edit_templates=None,
) -> dict[str, Any]:
    row = dict(raw)
    values = dict(row.get("values") or row)
    if view_key == "contract_ledger":
        fields = (
            CONTRACT_LEDGER_LINE_DISPLAY_FIELDS
            if row.get("row_kind") == "line"
            else CONTRACT_LEDGER_DISPLAY_FIELDS
        )
    else:
        fields = DISPLAY_VALUE_FIELDS_BY_VIEW.get(view_key, {})
    if fields:
        for display_field, canonical_field in fields.items():
            if display_field not in values and canonical_field in values:
                values[display_field] = values[canonical_field]
    row_key = _row_key(view_key, row, values)
    if view_key == "source_metadata":
        # Metadata is one row per source, not a flow transaction. Bind the
        # existing source key to its own stable record identity for transport.
        row["record_key"] = row_key
    presentation, values = normalize_runtime_presentation_row(
        view_key,
        row_key=row_key,
        raw=row,
        values=values,
        presentation_contract_version=presentation_contract_version,
    )
    return {**presentation, "row_key": row_key, "values": values,
            **runtime_row_authority(view_key, row, values, native, row_key=row_key,
                                    flow_edit_templates=flow_edit_templates)}


def runtime_row_authority(view_key, row, values, native, *, row_key, flow_edit_templates=None):
    """Server-only identity/OCC descriptors, independent of table geometry."""
    entity_type, entity_id = _entity_identity(view_key, row, values, row_key)
    row_revision = _row_revision(view_key, row, native, entity_id)
    if view_key == "flow" and flow_edit_templates is not None:
        mutations = _compact_flow_mutations(row, values, row_revision, flow_edit_templates)
        field_revisions = {field: binding[2] for field, binding in dict.items(mutations)}
    else:
        mutations = _field_mutations(
            view_key,
            row,
            values,
            entity_type=entity_type,
            entity_id=entity_id,
            row_revision=row_revision,
            native=native,
        )
        read_only_derived = READ_ONLY_DERIVED_FIELDS_BY_VIEW.get(view_key, frozenset())
        mutations = {
            field_key: descriptor
            for field_key, descriptor in mutations.items()
            if field_key not in read_only_derived
        }
        normalized_mutations: dict[str, dict[str, Any]] = {}
        for field_key, descriptor in mutations.items():
            normalized_descriptor = {**descriptor, "field_key": field_key}
            source_key = source_key_for_field(field_key)
            if field_key in {"attributed_contract", "op_attributed_contract"}:
                source_key = str(values.get("_contract_options_source") or source_key)
            if source_key:
                normalized_descriptor["options_source"] = source_key
            normalized_mutations[field_key] = normalized_descriptor
        mutations = normalized_mutations
        field_revisions = {
            field: _int(descriptor.get("expected_revision", row_revision))
            for field, descriptor in mutations.items()
        }
    row_actions = _row_actions(
        view_key,
        row,
        values,
        entity_id=entity_id,
        row_revision=row_revision,
        native=native,
    )
    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "row_revision": row_revision,
        "field_revisions": field_revisions,
        "editable_fields": list(mutations),
        "field_mutations": mutations,
        "row_actions": row_actions,
    }


def _row_key(view_key: str, row: Mapping[str, Any], values: Mapping[str, Any]) -> str:
    if view_key == "source_transactions":
        source_key = str(row.get("source_key", values.get("source_key")) or "").strip()
        record_key = str(row.get("record_key", values.get("record_key")) or "").strip()
        if source_key and record_key:
            return f"{source_key}:{record_key}"
    candidates = {
        "contract_ledger": ("row_key", "id"),
        "cost_code_dict": ("row_key", "code"),
        "flow": ("row_id", "row_key", "record_key"),
        "flow_projection": ("row_id", "row_key", "record_key"),
        "off_process_cost": ("row_key", "id"),
        "project_budget": ("row_key", "version_id"),
        "project_info": ("row_key", "project_id"),
        "project_master": ("row_key", "project_uid", "project_id"),
        "vendor_master": ("row_key", "vendor_uid", "vendor_id"),
        "source_metadata": ("source_key",),

    }.get(view_key, ("row_key", "id", "record_key"))
    for key in candidates:
        value = row.get(key, values.get(key))
        if str(value or "").strip():
            return str(value).strip()
    raise ValueError(f"runtime {view_key!r} row has no stable identity")


def _extend_unique_collection(
    target: list[Any],
    values: Any,
    *,
    view_key: str,
    collection_key: str,
    seen: set[tuple[str, ...]],
) -> None:
    if not isinstance(values, list):
        raise ValueError(f"runtime snapshot collection {collection_key!r} is not a list")
    for raw in values:
        if not isinstance(raw, Mapping):
            raise ValueError(
                f"runtime snapshot collection {collection_key!r} contains a malformed row"
            )
        identity = _provider_collection_identity(
            view_key,
            collection_key,
            raw,
        )
        if identity in seen:
            raise ValueError(
                f"runtime snapshot collection {collection_key!r} contains a duplicate identity"
            )
        seen.add(identity)
        target.append(raw)


def _provider_collection_identity(
    view_key: str,
    collection_key: str,
    row: Mapping[str, Any],
) -> tuple[str, ...]:
    row_key = str(row.get("row_key") or "").strip()
    if row_key:
        return ("row_key", row_key)
    source_key = str(row.get("source_key") or "").strip()
    record_key = str(row.get("record_key") or "").strip()
    source_row_id = str(row.get("row_id") or "").strip()
    if source_key and record_key and source_row_id:
        return ("source_row", source_key, record_key, source_row_id)
    if source_key and record_key:
        return ("source_record", source_key, record_key)
    for field in (
        "id",
        "version_id",
        "code",
        "project_uid",
        "vendor_uid",
        "project_id",
        "record_key",
    ):
        value = str(row.get(field) or "").strip()
        if value:
            return (field, value)
    raise ValueError(
        f"runtime {view_key!r} collection {collection_key!r} row has no stable identity"
    )


def _entity_identity(
    view_key: str,
    row: Mapping[str, Any],
    values: Mapping[str, Any],
    row_key: str,
) -> tuple[str, str]:
    if view_key == "contract_ledger":
        return (
            ("contract_ledger_line", row_key)
            if row.get("row_kind") == "line"
            else ("contract_ledger", row_key)
        )
    mapping = {
        "cost_code_dict": "cost_code_dict",
        "cost_summary": "project_profile",
        "flow": "split_row",
        "flow_projection": "split_row",
        "off_process_cost": "off_process_cost",
        "project_budget": "project_budget_version",
        "project_info": "project_profile",
        "project_master": "project_master",
        "vendor_master": "vendor_master",

    }
    if view_key == "supplier" and str(values.get("vendor_id") or "").strip():
        return "vendor_master", str(values["vendor_id"]).strip()
    return mapping.get(view_key, "projection_row"), row_key


def _row_revision(
    view_key: str,
    row: Mapping[str, Any],
    native: Mapping[str, Any],
    entity_id: str,
) -> int:
    revisions = native.get("entity_revisions") or {}
    if isinstance(revisions, Mapping) and entity_id in revisions:
        return _int(revisions.get(entity_id))
    nested_values = row.get("values") if isinstance(row.get("values"), Mapping) else {}
    for key in ("row_revision", "revision", "output_revision"):
        value = row.get(key)
        if value is None:
            value = nested_values.get(key)
        if value is not None:
            return _int(value)
    return 0


def _field_mutations(
    view_key: str,
    row: Mapping[str, Any],
    values: Mapping[str, Any],
    *,
    entity_type: str,
    entity_id: str,
    row_revision: int,
    native: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    if view_key == "project_info":
        return _project_info_mutations(entity_id, row, values, native, row_revision)
    if view_key == "cost_summary":
        return _cost_summary_mutations(entity_id, row, values, native, row_revision)
    if view_key in {"project_master", "vendor_master"}:
        fields = (
            {
                "project_info_project_id": "project_info_project_id",
                "project_info_project_name": "project_info_project_name",
                "project_info_is_sub_row": "project_info_is_sub_row",
            }
            if view_key == "project_master"
            else {
                "vendor_id": "vendor_id",
                "supplier_name": "supplier_name",
                "vendor_scope_of_work": "vendor_scope_of_work",
                "vendor_scope_cost_codes": "vendor_scope_cost_codes",
            }
        )
        return {
            column: _descriptor(
                entity_type=entity_type,
                entity_id=entity_id,
                field_key=field,
                expected_revision=row_revision,
                payload={"field_key": field},
            )
            for column, field in fields.items()
        }
    if view_key == "supplier" and entity_type == "vendor_master":
        return {
            column: _descriptor(
                entity_type="vendor_master",
                entity_id=entity_id,
                field_key=column,
                expected_revision=row_revision,
                payload={"field_key": column},
            )
            for column in ("vendor_id", "supplier_name", "vendor_scope_of_work", "vendor_scope_cost_codes")
        }
    if view_key == "cost_code_dict":
        return {
            column: _descriptor(
                entity_type="cost_code_dict",
                entity_id=entity_id,
                field_key=field,
                expected_revision=row_revision,
                payload={"code": entity_id, "field_key": field},
            )
            for column, field in COST_CODE_DICT_FIELDS.items()
        }
    if view_key == "off_process_cost":
        project_id = str(values.get("project_id") or "")
        return {
            column: _descriptor(
                entity_type="off_process_cost",
                entity_id=entity_id,
                field_key=column,
                expected_revision=row_revision,
                payload={"row_id": entity_id, "project_id": project_id, "field_key": field},
            )
            for column, field in OFF_PROCESS_COST_FIELDS.items()
        }
    if view_key in {"flow", "flow_projection"}:
        return _flow_mutations(row, values, row_revision)
    if view_key == "cost_code":
        if str(values.get("row_kind") or "") == "detail":
            if values.get("is_off_process"):
                cost_id = str(values.get("off_process_id") or "")
                project_id = str(values.get("project_id") or values.get("recognized_project_id") or "")
                return {
                    column: _descriptor(
                        entity_type="off_process_cost", entity_id=cost_id,
                        field_key=column, expected_revision=row_revision,
                        payload={"row_id": cost_id, "project_id": project_id, "field_key": field},
                    )
                    for column, field in {
                        "attributed_contract": "contract_ids",
                        "recognized_cost_code": "cost_code",
                        "split_amount": "amount",
                        "include_in_dynamic": "include_in_dynamic",
                    }.items()
                }
            return _flow_mutations(row, values, row_revision)
        if str(values.get("row_kind") or "") == "header":
            return _cost_code_header_mutations(values, native)
    if view_key == "contract_ledger":
        return _contract_mutations(row, values, entity_type, entity_id, row_revision)
    return {}


def _row_actions(
    view_key: str,
    row: Mapping[str, Any],
    values: Mapping[str, Any],
    *,
    entity_id: str,
    row_revision: int,
    native: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    del row
    if view_key == "project_budget":
        project_id = str(values.get("project_id") or native.get("project_id") or "")
        return {
            "budget_version": {
                "entity_type": "project_budget_version",
                "entity_id": project_id,
                "expected_revision": row_revision,
                "operations": [
                    "upsert",
                    "set_current",
                    "update_current",
                    "soft_delete",
                    "restore",
                    "hard_delete",
                    "rename",
                ],
                "payload": {"project_id": project_id, "version_id": entity_id},
            }
        }
    if view_key == "cost_report":
        project_id = str(values.get("project_id") or native.get("project_id") or "")
        return {
            "snapshot_lifecycle": {
                "entity_type": "cost_report_snapshot",
                "entity_id": entity_id,
                "expected_revision": row_revision,
                "operations": ["delete", "restore"],
                "payload": {"project_id": project_id},
            }
        }
    return {}


def _project_info_mutations(
    project_id: str,
    row: Mapping[str, Any],
    values: Mapping[str, Any],
    native: Mapping[str, Any],
    row_revision: int,
) -> dict[str, dict[str, Any]]:
    mutations: dict[str, dict[str, Any]] = {}
    master_revision = _int(row.get("project_revision", row_revision))
    for column in (
        "project_info_project_id",
        "project_info_project_name",
        "project_info_is_sub_row",
    ):
        mutations[column] = _descriptor(
            entity_type="project_master",
            entity_id=project_id,
            field_key=column,
            expected_revision=master_revision,
            payload={"field_key": column},
        )
    for column, field in PROJECT_INFO_PROFILE_FIELDS.items():
        mutations[column] = _descriptor(
            entity_type="project_profile",
            entity_id=project_id,
            field_key=field,
            expected_revision=_int(row.get("profile_revision", row_revision)),
            payload={"field_key": field},
        )
    _add_custom_mutations(mutations, "project_info", project_id, native)
    return mutations


def _cost_summary_mutations(
    project_id: str,
    row: Mapping[str, Any],
    values: Mapping[str, Any],
    native: Mapping[str, Any],
    row_revision: int,
) -> dict[str, dict[str, Any]]:
    mutations = {
        column: _descriptor(
            entity_type="project_profile",
            entity_id=project_id,
            field_key=field,
            expected_revision=_int(row.get("profile_revision", row_revision)),
            payload={"field_key": field},
        )
        for column, field in {
            "summary_project_type": "project_type",
            "summary_cost_owner": "cost_owner",
            "summary_latest_progress": "latest_progress",
            "summary_area_type": "area_type",
        }.items()
    }
    revisions = native.get("entity_revisions") or {}
    for column, field in {
        "summary_pending_cost_note": "override_pending_cost_note",
    }.items():
        override_id = f"{project_id}:{field}"
        mutations[column] = _descriptor(
            entity_type="project_cost_override",
            entity_id=override_id,
            field_key=field,
            expected_revision=_int(revisions.get(override_id)) if isinstance(revisions, Mapping) else 0,
            payload={"project_id": project_id, "field_key": field},
        )
    _add_custom_mutations(mutations, "cost_summary", project_id, native)
    return mutations


def _add_custom_mutations(
    target: dict[str, dict[str, Any]],
    view_key: str,
    row_key: str,
    native: Mapping[str, Any],
) -> None:
    revisions = native.get("entity_revisions") or {}
    for column in native.get("custom_columns") or []:
        column_key = str((column or {}).get("column_key") or "").strip()
        if not column_key:
            continue
        entity_id = f"{view_key}:{row_key}:{column_key}"
        target[column_key] = _descriptor(
            entity_type="custom_cell_value",
            entity_id=entity_id,
            field_key=column_key,
            expected_revision=(
                _int(revisions.get(f"{row_key}:{column_key}"))
                if isinstance(revisions, Mapping)
                else 0
            ),
            payload={
                "view_key": view_key,
                "row_key": row_key,
                "column_key": column_key,
                "project_id": row_key,
            },
        )


def _compact_flow_mutations(row, values, row_revision, templates):
    """Apply the same route rules, constructing full descriptors only per template."""
    from costflow.services.flow_row_store import FlowEditBindings, freeze_flow_value

    bindings, variables = {}, {}
    routes = _flow_mutations(row, values, row_revision, descriptor=lambda **route: route)
    excluded = READ_ONLY_DERIVED_FIELDS_BY_VIEW.get("flow", frozenset())
    for field, route in routes.items():
        if field in excluded:
            continue
        options = source_key_for_field(field)
        if field == "attributed_contract":
            options = str(values.get("_contract_options_source") or options)
        payload = route["payload"]
        key = (field, route["entity_type"], route.get("operation", "upsert"),
               route["field_key"], options)
        template = templates.get(key)
        if template is None:
            descriptor = _descriptor(**route)
            descriptor["field_key"] = field
            if options:
                descriptor["options_source"] = options
            descriptor.pop("entity_id")
            descriptor.pop("expected_revision")
            descriptor.pop("payload")
            template = freeze_flow_value({"field": field, "descriptor": descriptor,
                                          "payload": {"field_key": payload["field_key"]}})
            templates[key] = template
        variable = {key: value for key, value in payload.items() if key != "field_key"}
        variable_key = tuple(variable.items())
        shared = variables.get(variable_key)
        if shared is None:
            shared = freeze_flow_value(variable)
            variables[variable_key] = shared
        bindings[field] = (template, route["entity_id"], route["expected_revision"], shared)
    return FlowEditBindings(bindings)


def _flow_mutations(
    row: Mapping[str, Any], values: Mapping[str, Any], row_revision: int, *, descriptor=None
) -> dict[str, dict[str, Any]]:
    descriptor = descriptor or _descriptor
    row_id = str(row.get("row_id") or values.get("row_id") or "")
    project_id = str(values.get("recognized_project_id") or "")
    mutations = {
        column: descriptor(
            entity_type="split_row",
            entity_id=row_id,
            field_key=field,
            expected_revision=row_revision,
            operation="update",
            payload={"row_id": row_id, "project_id": project_id, "field_key": field},
        )
        for column, field in {
            "recognized_project_name": "recognized_project_name",
            "recognized_cost_code": "recognized_cost_code",
            "split_amount": "split_amount",
            "include_in_dynamic": "include_in_dynamic",
            "remark": "remark",
            "recognized_vendor_name": "recognized_vendor_name",
        }.items()
    }
    # Source amount is display-only. Users edit the recognized leaf split amount;
    # never publish a route that offers to change the original flow amount.
    mutations["attributed_contract"] = descriptor(
        entity_type="contract_row_override",
        entity_id=row_id,
        field_key="contract_ids",
        expected_revision=_int(values.get("contract_override_revision")),
        payload={"row_id": row_id, "project_id": project_id, "field_key": "contract_ids"},
    )
    if values.get("_contract_allocation_selection"):
        mutations["attributed_contract"] = descriptor(
            entity_type="split_row", entity_id=row_id, field_key="attributed_contract",
            expected_revision=row_revision, operation="update",
            payload={"row_id": row_id, "project_id": project_id, "field_key": "attributed_contract",
                     "expected_assignment_revision": _int(values.get("allocation_assignment_revision"))},
        )
    return mutations


def _contract_mutations(
    row: Mapping[str, Any],
    values: Mapping[str, Any],
    entity_type: str,
    entity_id: str,
    row_revision: int,
) -> dict[str, dict[str, Any]]:
    if entity_type == "contract_ledger_line":
        fields = CONTRACT_LEDGER_LINE_FIELDS
        base = {"id": entity_id, "contract_id": str(values.get("contract_id") or "")}
    else:
        fields = CONTRACT_LEDGER_FIELDS
        base = {"id": entity_id, "project_id": str(values.get("project_id") or "")}
    mutations = {
        column: _descriptor(
            entity_type=entity_type,
            entity_id=entity_id,
            field_key=field,
            expected_revision=row_revision,
            payload={**base, "field_key": field},
        )
        for column, field in fields.items()
    }
    if entity_type == "contract_ledger":
        mutations["led_recognized_vendor"] = _descriptor(
            entity_type="contract_vendor_resolution_override",
            entity_id=entity_id,
            # The desktop requires the descriptor field to equal the visible
            # grid key.  The typed mutation reads the canonical key from the
            # payload, keeping transport identity and domain identity separate.
            field_key="led_recognized_vendor",
            expected_revision=_int(values.get("contract_vendor_override_revision")),
            payload={
                "contract_id": entity_id,
                "project_id": str(values.get("project_id") or ""),
                "project_ids": list(values.get("project_ids") or []),
                "field_key": "recognized_vendor_name",
            },
        )
    return mutations


def _cost_code_header_mutations(
    values: Mapping[str, Any], native: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    project_ids = tuple(
        dict.fromkeys(
            str(value or "").strip()
            for value in native.get("project_ids") or ()
            if str(value or "").strip()
        )
    )
    # A combined header has no unique persistence identity.  Keep the whole
    # organization and every multi-project scope read-only instead of guessing
    # how one edit should be allocated.
    if len(project_ids) != 1:
        return {}
    project_id = project_ids[0]
    cost_code = str(values.get("scope_cost_code") or "").strip()
    description = str(values.get("cost_code_description") or "").strip()
    if not cost_code or not description:
        return {}
    try:
        level = int(values.get("cost_code_level") or 0)
    except (TypeError, ValueError):
        return {}
    revisions = values.get("cost_code_override_revisions")
    revisions = revisions if isinstance(revisions, Mapping) else {}
    fields = {
        "subject_incurred_dynamic_cost": "incurred_manual",
        "subject_unincurred_dynamic_cost": "unincurred",
        "subject_unincurred_remark": "unincurred_remark",
    }
    if level not in {1, 2, 3}:
        # Numeric overrides require a standard single-project cost-code header.
        # Dynamic remains a formula; the free-text pending note is independent.
        fields.pop("subject_unincurred_dynamic_cost", None)
        fields.pop("subject_incurred_dynamic_cost", None)
    return {
        column: _descriptor(
            entity_type="cost_code_override",
            entity_id=f"{project_id}:{cost_code}:{field_key}",
            # The snapshot/desktop contract keys mutation authority by the
            # visible grid column.  The canonical persistence field remains
            # explicit in payload, just like project/vendor alias mutations.
            field_key=column,
            expected_revision=_int(revisions.get(field_key)),
            payload={
                "project_id": project_id,
                "cost_code": cost_code,
                "field_key": field_key,
                "cost_code_level": level,
            },
        )
        for column, field_key in fields.items()
    }


def _descriptor(
    *,
    entity_type: str,
    entity_id: str,
    field_key: str,
    expected_revision: int,
    payload: Mapping[str, Any],
    operation: str = "upsert",
) -> dict[str, Any]:
    return {
        "operation": operation,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "field_key": field_key,
        # The maintained read models publish one authoritative revision per
        # persisted entity row.  Using a field-scoped key here made the client
        # compare that row revision with a different, usually nonexistent,
        # ``field:<entity>:<id>:<field>`` authority and every real edit could
        # fail with a false 409.  Row scope also makes consecutive edits share
        # the same OCC authority, which the desktop queue already rebases.
        "revision_scope": "row",
        "expected_revision": expected_revision,
        "payload": dict(payload),
    }


def _presentation(
    view_key: str,
    native: Mapping[str, Any],
    *,
    presentation_contract_version: str,
) -> dict[str, Any]:
    row_keys = set(PAGED_COLLECTIONS.get(view_key, ())) | {
        "canonical_hash",
        "complete",
        "has_more",
        "logical_hash",
        "next_cursor",
        "page_cursor",
        "rows",
        "source_complete",
        "empty_authority_verified",
        "view_key",
        "tabs",
        "total_count",
    }
    metadata = {key: value for key, value in native.items() if key not in row_keys}
    metadata.pop("projection_revision", None)
    metadata.pop("generated_at", None)
    metadata.pop("schema_version", None)
    widget_payload = metadata.pop("widget_payload", None)
    if isinstance(widget_payload, Mapping):
        allowed_widget_fields = presentation_widget_fields(
            view_key, presentation_contract_version
        )
        widget_payload = {
            field: widget_payload[field]
            for field in allowed_widget_fields
            if field in widget_payload
        }
    presentation = {
        "kind": view_key,
        "source_schema_version": str(native.get("schema_version") or "provider_native.v1"),
        "contract": presentation_contract_payload(
            view_key, presentation_contract_version
        ),
        "metadata": metadata,
        "authority_evidence": {
            "source_complete": bool(
                native.get("source_complete", native.get("complete", False))
            ),
            "empty_query_complete": bool(native.get("empty_authority_verified")),
        },
    }
    if widget_payload is not None:
        presentation["widget_payload"] = widget_payload
    return presentation


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0

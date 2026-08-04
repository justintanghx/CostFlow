"""Strict, transport-neutral presentation rows for cloud business snapshots.

The provider, runtime validator, desktop grid, exports, and parity tooling must
all consume this one schema.  The helpers in this module deliberately avoid Qt,
HTTP, database, and ``business_api`` imports so every boundary can reuse the
same normalization and fail-closed validation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from costflow.constants import SPLIT_ROW_LEVEL_LABELS
from costflow.services.off_process_cost import normalised_in_dynamic
from costflow.text_utils import attachment_display

RUNTIME_PRESENTATION_SCHEMA = "runtime_presentation.v1"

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
)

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
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return top-level presentation fields and complete display values."""

    clean_view = str(view_key or "").strip()
    normalized_values = dict(values)
    if clean_view == "cost_code":
        normalized_values.update(cost_code_display_aliases(normalized_values))
    elif clean_view == "flow":
        normalized_values.update(flow_display_aliases(normalized_values))
    elif clean_view == "fee_category":
        normalized_values.update(fee_category_display_aliases(normalized_values))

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
    }
    normalized_values.update({field: structure[field] for field in PRESENTATION_STRUCTURE_FIELDS})
    return structure, normalized_values


def flow_display_aliases(values: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact visible FLOW cells derived by the desktop presenter."""

    aliases = cost_code_display_aliases(values)
    aliases["sw_cost_code"] = _text(values.get("cost_code") or values.get("sw_cost_code"))
    return {field: aliases[field] for field in COST_CODE_DISPLAY_FIELDS[17:]}


def validate_runtime_presentation_rows(
    view_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    allow_external_parents: bool = False,
) -> tuple[dict[str, Any], ...]:
    """Validate identities and hierarchy for one ordered snapshot page."""

    clean_view = str(view_key or "").strip()
    normalized: list[dict[str, Any]] = []
    seen_row_keys: set[str] = set()
    seen_source_row_ids: set[tuple[str, str]] = set()
    seen_entities: set[tuple[str, str]] = set()
    source_by_record_id: dict[int, tuple[str, str]] = {}
    record_id_by_source: dict[tuple[str, str], int] = {}
    by_row_key: dict[str, dict[str, Any]] = {}

    for raw_row in rows:
        row = dict(raw_row)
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
            if _canonical_structure_value(field, row[field]) != _canonical_structure_value(
                field, values[field]
            ):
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

        normalized_row = dict(row)
        normalized_row["values"] = dict(values)
        normalized.append(normalized_row)
        by_row_key[row_key] = normalized_row

        if clean_view == "cost_code":
            _validate_cost_code_row(normalized_row, by_row_key)
        elif clean_view == "fee_category":
            _validate_fee_category_row(normalized_row, by_row_key)

    return tuple(normalized)


def cost_code_display_aliases(values: Mapping[str, Any]) -> dict[str, Any]:
    """Return the complete 38-field Cost Code desktop display contract."""

    if values.get("_exact_p1_display") is True:
        return {field: values.get(field, "") for field in COST_CODE_DISPLAY_FIELDS}

    code = _text(values.get("scope_cost_code"))
    description = _text(values.get("cost_code_description"))
    flow_reason = _text(values.get("flow_reason") or values.get("desc_reason"))
    flow_details = _text(values.get("flow_details") or values.get("desc_details"))
    flow_project = _text(values.get("flow_project") or values.get("desc_project"))
    recognized_code = (
        _text(values.get("recognized_cost_code"))
        if "recognized_cost_code" in values
        else _text(values.get("flow_cost_code") or values.get("scope_cost_code"))
    )
    recognized_description = description or _text(values.get("recognized_cost_code_desc"))
    if recognized_code and recognized_description:
        recognized_code = f"{recognized_code} {recognized_description}"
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
        "attributed_contract": values.get("attributed_contract")
        or _joined(values.get("contract_ids")),
        "sw_cost_code": recognized_code,
        "recognized_cost_code": recognized_code,
        "flow_detail": _text(values.get("flow_detail"))
        or "\n".join(item for item in detail_parts if item),
        "flow_amount": values.get("flow_amount", ""),
        "split_amount": values.get("split_amount", ""),
        "include_in_dynamic": (
            normalised_in_dynamic(values.get("include_in_dynamic"))
            if is_detail
            else values.get("include_in_dynamic", "")
        ),
        "payer": values.get("payer", ""),
        "payee": values.get("payee") or values.get("vendor_name", ""),
        "recognized_vendor_name": values.get("recognized_vendor_name")
        or values.get("vendor_name", ""),
        "project_name": values.get("project_name", ""),
        "recognized_project_name": values.get("recognized_project_name")
        or values.get("project_name", ""),
        "flow_type": values.get("flow_type", ""),
        "request_no": values.get("request_no", ""),
        "flow_status": values.get("flow_status", ""),
        "attachment": (
            attachment_display(
                attachment_hint,
                values.get("attachment_count"),
            )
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
            values.get("download_info") or "0 / —" if is_detail else values.get("download_info", "")
        ),
    }
    return {field: aliases.get(field, "") for field in COST_CODE_DISPLAY_FIELDS}


def fee_category_display_aliases(values: Mapping[str, Any]) -> dict[str, Any]:
    if values.get("_exact_p1_display") is True:
        return {field: values.get(field, "") for field in FEE_CATEGORY_DISPLAY_FIELDS}

    code = _text(values.get("scope_cost_code"))
    description = _text(values.get("cost_code_description"))
    aliases = {
        "fee_category": values.get("fee_category", ""),
        "fee_cc_code": _text(values.get("fee_cc_code"))
        or " ".join(item for item in (code, description) if item),
        "fee_cc_desc_zh": values.get("fee_cc_desc_zh")
        or values.get("cost_code_description_zh", ""),
        "fee_budget_amount": values.get("fee_budget_amount", ""),
        "fee_incurred_dynamic_cost": values.get("fee_incurred_dynamic_cost", ""),
        "fee_unincurred_dynamic_cost": values.get("fee_unincurred_dynamic_cost", ""),
        "fee_dynamic_cost": values.get("fee_dynamic_cost", ""),
        "fee_budget_overrun": values.get("fee_budget_overrun", ""),
        "fee_budget_surplus": values.get("fee_budget_surplus", ""),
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


def _text(value: Any) -> str:
    return str(value or "").strip()


__all__ = [
    "COST_CODE_BUDGET_SPAN_FIELDS",
    "COST_CODE_DISPLAY_FIELDS",
    "COST_CODE_FOOTER_FIELDS",
    "COST_CODE_SHARED_COLUMNS",
    "COST_CODE_SOURCE_SHARED_COLUMNS",
    "FEE_CATEGORY_DISPLAY_FIELDS",
    "PRESENTATION_STRUCTURE_FIELDS",
    "RUNTIME_PRESENTATION_SCHEMA",
    "RuntimePresentationError",
    "cost_code_display_aliases",
    "fee_category_display_aliases",
    "normalize_runtime_presentation_row",
    "validate_runtime_presentation_rows",
]

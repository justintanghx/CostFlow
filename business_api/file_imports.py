"""Server-side file import helpers for CostFlow business_api.

The desktop is only allowed to upload files. Parsing, validation, table writes,
audit rows and compute-job enqueueing live on the cloud side.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
import zipfile
from collections import defaultdict
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from typing import Any, BinaryIO

from costflow.services.supplier_import_mapping import (
    SUPPLIER_IMPORT_ALIASES as VENDOR_MASTER_ALIASES,
)

from .currency import validate_explicit_currency_mapping
from .models import ImpactRule, QueuedJob, UserContext
from .source_identity import (
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
    validate_source_import_contract,
)

MAX_IMPORT_FILE_BYTES = 50 * 1024 * 1024
PARSER_VERSION = "2026-09-07.1"
ORG_ID = "local"

_PRODUCTION_SOURCE_IMPORT_TYPES = {
    "source_speed_lark": SOURCE_SPEED_LARK,
    "source_payment_lark": SOURCE_PAYMENT_LARK,
    "source_ramp": SOURCE_RAMP,
}
_PHASE9_FIXTURE_SOURCE_IMPORT_TYPES = {
    "phase9_fixture_source_ramp": "phase9.fixture.golden.ramp",
    "phase9_fixture_source_payment_lark": "phase9.fixture.golden.payment_lark",
}
_PHASE9_FIXTURE_PARSER_SOURCE_KEYS = {
    "phase9_fixture_source_ramp": SOURCE_RAMP,
    "phase9_fixture_source_payment_lark": SOURCE_PAYMENT_LARK,
}


def configured_source_import_types() -> dict[str, str]:
    """Return fixed import identities; Phase 9 fixtures require an explicit staging flag."""

    configured = dict(_PRODUCTION_SOURCE_IMPORT_TYPES)
    if os.environ.get("COSTFLOW_PHASE9_FIXTURE_IMPORTS", "").strip() == "1":
        configured.update(_PHASE9_FIXTURE_SOURCE_IMPORT_TYPES)
    return configured


SOURCE_IMPORT_TYPES = configured_source_import_types()

BUSINESS_IMPORT_ENTITY_TYPES = {
    "contract_ledger": "contract_ledger",
    "cost_code_dict": "cost_code_dict",
    "off_process_cost": "off_process_cost",
    "project_area": "project_profile",
    "project_budget": "project_budget_version",
    "project_master": "project_master",
    "vendor_master": "vendor_master",
}


@dataclass(frozen=True)
class ParsedImportFile:
    import_type: str
    entity_type: str
    source_kind: str = ""
    source_key: str = ""
    source_detail: str = ""
    source_columns: list[str] = dataclass_field(default_factory=list)
    matched_columns: dict[str, str] = dataclass_field(default_factory=dict)
    rows: list[dict[str, Any]] = dataclass_field(default_factory=list)
    rows_skipped: int = 0
    warnings: list[str] = dataclass_field(default_factory=list)
    form_key: str = ""
    snapshot_mode: str = ""
    identity_version: str = ""
    source_metadata: dict[str, Any] = dataclass_field(default_factory=dict)


def parse_import_file(
    *,
    import_type: str,
    filename: str,
    stream: BinaryIO,
    max_bytes: int = MAX_IMPORT_FILE_BYTES,
    form_key: str = "",
    snapshot_mode: str = "",
    identity_version: str = "",
    import_mode: str = "incremental",
    column_mapping: dict | None = None,
) -> ParsedImportFile:
    clean_type = str(import_type or "").strip()
    safe_name = os.path.basename(str(filename or "upload.bin").strip()) or "upload.bin"
    suffix = os.path.splitext(safe_name)[1]
    with tempfile.TemporaryDirectory(prefix="costflow_import_") as tmp_dir:
        upload_path = os.path.join(tmp_dir, f"upload{suffix}")
        _write_upload(stream, upload_path, max_bytes=max_bytes)
        return parse_import_path(
            import_type=clean_type,
            filename=safe_name,
            upload_path=upload_path,
            form_key=form_key,
            snapshot_mode=snapshot_mode,
            identity_version=identity_version,
            import_mode=import_mode,
            column_mapping=column_mapping,
        )


def parse_import_path(
    *,
    import_type: str,
    filename: str,
    upload_path: str,
    form_key: str = "",
    snapshot_mode: str = "",
    identity_version: str = "",
    import_mode: str = "incremental",
    column_mapping: dict | None = None,
    registered_vendor_sheet: str | None = None,
) -> ParsedImportFile:
    """Parse an already-authorized, staged upload without rereading its source stream."""
    clean_type = str(import_type or "").strip()
    safe_name = os.path.basename(str(filename or "upload.bin").strip()) or "upload.bin"
    if clean_type in configured_source_import_types():
        return _parse_source_import(
            clean_type,
            safe_name,
            upload_path,
            form_key=form_key,
            snapshot_mode=snapshot_mode,
            identity_version=identity_version,
            import_mode=import_mode,
        )
    validate_source_import_contract(
        import_type=clean_type,
        import_mode=import_mode,
        form_key=form_key,
        snapshot_mode=snapshot_mode,
        identity_version=identity_version,
    )
    if clean_type not in BUSINESS_IMPORT_ENTITY_TYPES:
        raise ValueError(f"unsupported import_type for server-side file import: {clean_type}")
    if column_mapping is not None and clean_type not in {"vendor_master", "project_budget"}:
        raise ValueError("column_mapping_only_supported_for_suppliers")
    return _parse_business_import(clean_type, safe_name, upload_path, column_mapping=column_mapping,
                                  registered_vendor_sheet=registered_vendor_sheet)


def _write_upload(stream: BinaryIO, upload_path: str, *, max_bytes: int) -> None:
    total = 0
    with open(upload_path, "wb") as target:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("uploaded import file exceeds 50 MB")
            target.write(chunk)


def _parse_source_import(
    import_type: str,
    safe_name: str,
    upload_path: str,
    *,
    form_key: str,
    snapshot_mode: str,
    identity_version: str,
    import_mode: str,
) -> ParsedImportFile:
    source_key = configured_source_import_types()[import_type]
    from costflow.integrations.source_ingestion import (
        find_suspicious_amounts,
        transform_artifact_to_flow_rows,
        transform_ramp_artifact_to_flow_rows,
    )

    parser_source_key = _PHASE9_FIXTURE_PARSER_SOURCE_KEYS.get(import_type, source_key)
    (
        _normalized_import_mode,
        normalized_form_key,
        normalized_snapshot_mode,
        normalized_identity_version,
    ) = validate_source_import_contract(
        import_type=import_type,
        import_mode=import_mode,
        form_key=form_key,
        snapshot_mode=snapshot_mode,
        identity_version=identity_version,
        ramp_parser=parser_source_key == SOURCE_RAMP,
    )
    source_columns: list[str] = []
    matched_columns: dict[str, str] = {}
    warnings: list[str] = []
    source_metadata: dict[str, Any] = {}
    if parser_source_key == SOURCE_RAMP:
        parsed_rows, ramp_report = transform_ramp_artifact_to_flow_rows(
            upload_path,
            form_key=normalized_form_key,
        )
        source_columns = list(ramp_report.source_columns)
        matched_columns = dict(ramp_report.matched_columns)
        if ramp_report.unknown_columns:
            warnings.append("unknown_columns=" + ",".join(ramp_report.unknown_columns))
        warnings.append("input_tables=" + ",".join(ramp_report.input_tables))
    else:
        parsed_rows = transform_artifact_to_flow_rows(parser_source_key, upload_path)
    rows = [
        _with_source_identity(
            dict(row),
            source_key=source_key,
            parser_source_key=parser_source_key,
        )
        for row in parsed_rows
    ]
    for row in rows:
        validate_explicit_currency_mapping(row)
    suspicious = find_suspicious_amounts(rows)
    if suspicious:
        warnings.append(f"suspicious_amounts={len(suspicious)}")
    return ParsedImportFile(
        import_type=import_type,
        entity_type="source_rows",
        source_kind="source_rows",
        source_key=source_key,
        source_detail=safe_name,
        source_columns=source_columns,
        matched_columns=matched_columns,
        rows=rows,
        warnings=warnings,
        form_key=normalized_form_key,
        snapshot_mode=normalized_snapshot_mode,
        identity_version=normalized_identity_version,
        source_metadata=source_metadata,
    )


def _with_source_identity(
    row: dict[str, Any], *, source_key: str, parser_source_key: str
) -> dict[str, Any]:
    if source_key == parser_source_key:
        return row
    record_key = str(row.get("record_key") or "")
    prefix = parser_source_key + ":"
    if not record_key.startswith(prefix):
        raise ValueError("fixture import parser returned an unexpected record identity")
    row["source_key"] = source_key
    row["record_key"] = source_key + record_key[len(parser_source_key) :]
    return row


def _parse_business_import(import_type: str, safe_name: str, upload_path: str, *, column_mapping=None,
                           registered_vendor_sheet=None) -> ParsedImportFile:
    if import_type == "contract_ledger" and safe_name.lower().endswith(".json"):
        from .source_contract_import import SOURCE_KIND, parse_capture_manifest
        with open(upload_path, encoding="utf-8-sig") as source:
            rows, metadata = parse_capture_manifest(json.load(source))
        return ParsedImportFile(import_type=import_type, entity_type="contract_ledger",
            source_kind=SOURCE_KIND, source_key="sfh_contracts", source_detail=safe_name,
            source_columns=[field["field_name"] for field in metadata["schema"]],
            rows=rows, source_metadata=metadata,
            warnings=(["Full recoverable ledger replacement: old ledger edits are replaced; "
                       "manual flow choices are preserved or retained as pending."]
                      if metadata.get("mode") == "replace_all_recoverable" else []))
    if import_type == "cost_code_dict":
        return _parsed(import_type, safe_name, _parse_cost_code_dict(upload_path))
    if import_type == "project_budget":
        return _parsed(import_type, safe_name, _parse_project_budget(upload_path, safe_name, column_mapping))
    sheets = _workbook_values(upload_path)
    if import_type == "project_master":
        return _parsed(import_type, safe_name, _parse_table_rows(sheets, PROJECT_MASTER_ALIASES))
    if import_type == "vendor_master":
        from costflow.services.supplier_import_mapping import mapped_supplier_rows

        # Lark exports the whole workbook, including unrelated customer tabs.
        # Select the registered tab before detecting headers or validating rows.
        if registered_vendor_sheet is not None:
            sheets = [sheet for sheet in sheets if sheet[0] == registered_vendor_sheet]
            if len(sheets) != 1:
                raise ValueError("api_original_file_target_sheet_changed")
        rows = (mapped_supplier_rows(sheets, column_mapping) if column_mapping is not None else
                _parse_table_rows(sheets, VENDOR_MASTER_ALIASES))
        parsed = _parsed(import_type, safe_name, rows)
        if column_mapping is not None:
            values = next(values for name, values in sheets if name == column_mapping["sheet"])
            headers = values[column_mapping["header_row"] - 1]
            parsed = replace(parsed,
                source_columns=[str(value or "") for value in headers],
                matched_columns={key: f"{col + 1}: {headers[col] or ''}" for key, col in column_mapping["columns"].items()})
        return parsed
    if import_type == "off_process_cost":
        return _parsed(import_type, safe_name, _parse_table_rows(sheets, OFF_PROCESS_ALIASES))
    if import_type == "project_area":
        return _parsed(import_type, safe_name, _parse_project_area(sheets))
    if import_type == "contract_ledger":
        return _parsed(import_type, safe_name, _parse_contract_ledger(sheets))
    raise ValueError(f"unsupported import_type for server-side file import: {import_type}")


def _parsed(import_type: str, safe_name: str, rows: list[dict[str, Any]]) -> ParsedImportFile:
    if not rows:
        raise ValueError(f"{import_type} import parsed 0 rows")
    for row in rows:
        validate_explicit_currency_mapping(row)
    return ParsedImportFile(
        import_type=import_type,
        entity_type=BUSINESS_IMPORT_ENTITY_TYPES[import_type],
        source_detail=safe_name,
        rows=rows,
    )


def _workbook_values(path: str) -> list[tuple[str, list[list[Any]]]]:
    from costflow.services.excel_safe_read import safe_load_workbook

    wb = safe_load_workbook(path, data_only=True)
    sheets: list[tuple[str, list[list[Any]]]] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        values = [[cell.value for cell in row] for row in ws.iter_rows()]
        if any(any(str(cell or "").strip() for cell in row) for row in values):
            sheets.append((sheet_name, values))
    if not sheets:
        raise ValueError("uploaded workbook has no data rows")
    return sheets


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").strip().casefold())


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("$", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _normalized_id(value: Any, *, prefix: str = "") -> str:
    text = _text(value)
    if not text:
        return ""
    try:
        from costflow.db import _normalize_master_name

        out = _normalize_master_name(text)
    except Exception:
        out = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
    return f"{prefix}{out}" if prefix and out and not out.startswith(prefix) else out


def _find_header(
    values: list[list[Any]], aliases: dict[str, tuple[str, ...]]
) -> tuple[int, dict[str, int]]:
    best_idx = -1
    best_map: dict[str, int] = {}
    normalized_aliases = {
        field: tuple(_norm(alias) for alias in field_aliases)
        for field, field_aliases in aliases.items()
    }
    for idx, row in enumerate(values[:20]):
        mapping: dict[str, int] = {}
        cells = [_norm(cell) for cell in row]
        for field, field_aliases in normalized_aliases.items():
            exact_col = next(
                (
                    col
                    for col, cell in enumerate(cells)
                    if cell and cell in field_aliases
                ),
                None,
            )
            if exact_col is not None:
                mapping[field] = exact_col
                continue
            for col, cell in enumerate(cells):
                if not cell:
                    continue
                if any(alias and alias in cell for alias in field_aliases):
                    mapping[field] = col
                    break
        if len(mapping) > len(best_map):
            best_idx = idx
            best_map = mapping
    return best_idx, best_map


def _parse_table_rows(
    sheets: list[tuple[str, list[list[Any]]]],
    aliases: dict[str, tuple[str, ...]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sheet_name, values in sheets:
        header_idx, mapping = _find_header(values, aliases)
        if header_idx < 0 or not mapping:
            continue
        for row_no, row in enumerate(values[header_idx + 1 :], start=header_idx + 2):
            item: dict[str, Any] = {"source_sheet": sheet_name, "source_row": row_no}
            for field, col in mapping.items():
                item[field] = row[col] if 0 <= col < len(row) else ""
            if any(_text(v) for k, v in item.items() if k not in {"source_sheet", "source_row"}):
                out.append(item)
    return out


PROJECT_MASTER_ALIASES = {
    "project_id": ("project uid", "project_uid", "项目uid"),
    "project_number": (
        "project number",
        "project_number",
        "project id",
        "project_id",
        "项目编号",
        "项目id",
        "编号",
    ),
    "project_name": ("project name", "project", "项目名称", "项目"),
}



OFF_PROCESS_ALIASES = {
    "project_id": ("project id", "project_id", "项目编号"),
    "project_name": ("project name", "project", "项目名称", "项目"),
    "cost_code": ("cost code", "cost_code", "科目", "科目代码"),
    "amount": ("amount", "金额", "成本金额"),
    "cost_item": ("item", "cost item", "费用项"),
    "cost_desc": ("description", "desc", "说明", "描述"),
    "vendor_id": ("vendor id", "vendor_id", "供应商编号"),
    "payee": ("payee", "vendor", "supplier", "收款方", "供应商"),
    "pay_date": ("date", "pay date", "付款日期", "日期"),
    "include_in_dynamic": ("include", "include in dynamic", "计入动态成本", "是否计入"),
}


def _parse_cost_code_dict(path: str) -> list[dict[str, Any]]:
    from costflow.cost_code import load_cost_codes

    index = load_cost_codes(path)
    return [
        {
            "code": entry.code,
            "description": entry.description,
            "desc_zh": entry.desc_zh,
            "scope_en": entry.scope_en,
            "scope_zh": entry.scope_zh,
            "level": entry.level,
            "sort_index": entry.sort_index,
        }
        for entry in index.ordered
        if entry.code
    ]




def _parse_project_area(sheets: list[tuple[str, list[list[Any]]]]) -> list[dict[str, Any]]:
    from costflow.services.project_area_import import detect_area_columns, parse_area_rows

    out: list[dict[str, Any]] = []
    for sheet_name, values in sheets:
        best_idx = -1
        best_cols: dict[str, int] = {}
        for idx, row in enumerate(values[:20]):
            cols = detect_area_columns(row)
            if len(cols) > len(best_cols):
                best_idx = idx
                best_cols = cols
        if not {"name", "value", "project"}.issubset(best_cols):
            continue
        parsed = parse_area_rows(
            values[best_idx + 1 :], best_cols["name"], best_cols["value"], best_cols["project"]
        )
        for project_name, fields in parsed.items():
            out.append({"source_sheet": sheet_name, "project_name": project_name, **fields})
    return out


def _parse_contract_ledger(sheets: list[tuple[str, list[list[Any]]]]) -> list[dict[str, Any]]:
    from costflow.services.contract_award_status import file_award_category
    from costflow.services.contract_ledger_import import (
        detect_contract_columns,
        detect_header_row,
        detect_parent_items_columns,
        parse_contract_rows,
        resolve_amount,
        resolve_vendor,
    )

    out: list[dict[str, Any]] = []
    owners = {}
    line_fields = ("cost_code", "detail_amount", "detail_description", "detail_project")
    for sheet_name, values in sheets:
        header_idx = detect_header_row(values)
        colmap = detect_contract_columns(values[header_idx] if values else [])
        if not {"scope", "vendor"}.intersection(colmap):
            continue
        parent_cols = detect_parent_items_columns(values[header_idx])
        rows = parse_contract_rows(values, header_idx, colmap, parent_cols)
        requires_bidder = {"awarded_flag", "awarded_bidder"}.issubset(colmap)
        detail_columns = any(key in colmap for key in line_fields)
        previous = None
        previous_row = None
        for row in rows:
            source_row = row.pop("_detail_source_row", None)
            has_detail = any(row.get(key) for key in line_fields)
            if has_detail and not any(row.get(key) for key in (
                    "project", "scope", "vendor", "_parents", "awarded_bidder",
                    "amount", "final_price", "proposal_amount")):
                if (previous is None or previous_row is None or source_row != previous_row + 1
                        or row.get("award_status") or row.get("awarded_flag")):
                    raise ValueError("contract_file_detail_owner_ambiguous")
                previous.setdefault("details", []).append({key: row.get(key, "") for key in line_fields})
                previous_row = source_row
                continue
            category = file_award_category(row, requires_bidder=requires_bidder)
            contract = {
                "source_sheet": sheet_name,
                "project_name": row.get("project") or "",
                "contract_name": row.get("scope") or "",
                "vendor_name": resolve_vendor(row),
                "contract_amount": resolve_amount(row),
                "signed_date": row.get("signed_date") or "",
                "contracting_method": row.get("method") or "",
                "award_status": category,
                "preview_url": row.get("preview_link") or "",
                "download_url": row.get("download_link") or "",
                "remark": row.get("remark") or "",
                "raw": row,
            }
            if not detail_columns:
                out.append(contract)
                continue
            key = tuple(contract[k] for k in ("project_name", "contract_name", "vendor_name", "contract_amount"))
            previous = owners.get(key)
            if previous is None:
                owners[key] = previous = contract
                out.append(contract)
            elif any(previous[k] != contract[k] for k in ("source_sheet", "signed_date", "award_status")):
                raise ValueError("contract_file_detail_owner_ambiguous")
            if has_detail:
                previous.setdefault("details", []).append({key: row.get(key, "") for key in line_fields})
            previous_row = source_row
    return out


def _parse_project_budget(path: str, safe_name: str, selection=None) -> list[dict[str, Any]]:
    if os.path.splitext(path)[1].casefold() in {".xlsx", ".xlsm"}:
        from costflow.services.budget_workbook_reader import parse_budget_workbook

        try:
            return parse_budget_workbook(path, safe_name, selection)
        except (zipfile.BadZipFile, KeyError, IndexError, TypeError, OverflowError) as exc:
            raise ValueError("budget_invalid_workbook_metadata") from exc
    if selection is not None:
        raise ValueError("budget_selection_requires_xlsx")
    import pandas as pd

    from costflow.services.project_budget_import import detect_budget_header
    from costflow.services.project_budget_workbook import read_styled_sheets

    sheets, errors = read_styled_sheets(path, with_styles=True)
    if errors:
        raise ValueError("; ".join(errors))
    out: list[dict[str, Any]] = []
    file_stem = os.path.splitext(safe_name)[0]
    for sheet_name, grid in sheets:
        values = grid.get("values") or []
        if not values:
            continue
        frame = pd.DataFrame(values)
        header_row, matches = detect_budget_header(frame)
        if "cost_code" not in matches:
            continue
        header_idx = max(0, int(header_row or 1) - 1)
        out.append(
            {
                "file_name": safe_name,
                "sheet_name": sheet_name,
                "project_hint": sheet_name if str(sheet_name).strip() else file_stem,
                "grid": grid,
                "header_row_number": int(header_row or 1),
                "original_columns": list(values[header_idx]) if header_idx < len(values) else [],
                "column_label_map": {
                    str(match.source_index): field for field, match in matches.items()
                },
            }
        )
    return out


async def apply_business_file_import(
    repository: Any,
    parsed: ParsedImportFile,
    *,
    user: UserContext,
    impact: ImpactRule,
    operation_id: str,
    diagnostics_id: str,
    idempotency_key: str = "",
    actor_session_id: str = "",
    base_revision: int = 0,
    finalize_in_transaction=None,
    source_binding=None,
    validate_in_transaction=None,
    project_directory=None,
    import_run_id=None,
    scheduled_contract_import=None,
) -> dict[str, Any]:
    if parsed.import_type == "contract_ledger" and parsed.source_kind == "reviewed_lark_contracts":
        raise ValueError("reviewed_contract_native_sync_unavailable")
    native_contract = (parsed.import_type == "contract_ledger"
                       and parsed.source_kind == "verified_lark_contract_capture")
    source_contract_preparation = None
    if native_contract:
        from .source_contract_import import validate_replacement_operation
        validate_replacement_operation(parsed.source_metadata)
    if scheduled_contract_import is not None:
        from .source_contract_authorization import ScheduledSourceContractImport
        if (not native_contract or type(scheduled_contract_import) is not ScheduledSourceContractImport
                or actor_session_id):
            raise ValueError("source_contract_scheduled_authorization_denied")
        request = scheduled_contract_import.request
        if (getattr(request, "operation_id", None) != operation_id
                or getattr(request, "diagnostics_id", None) != diagnostics_id
                or getattr(request, "idempotency_key", None) != idempotency_key
                or getattr(request, "base_revision", None) != base_revision):
            raise ValueError("source_contract_scheduled_authorization_denied")
        await scheduled_contract_import.require_authorized(repository, user=user, parsed=parsed)
    if native_contract:
        from .permissions import check_business_permission
        from .source_contract_import import prepare_source_contract_import, verify_current_capture
        if (type(user) is not UserContext or user.role not in {"admin", "super_admin"}
                or user.org_id != "local" or user.force_password_change
                or not user.user_id or user.user_id == "local"
                or (not actor_session_id and scheduled_contract_import is None)):
            raise ValueError("source_contract_authenticated_global_actor_required")
        decision = await check_business_permission(repository, user, action="import_contract_ledger")
        if not decision.allowed:
            raise ValueError("source_contract_import_permission_denied")
        if not getattr(repository, "_dsn", None):
            raise ValueError("source_contract_import_transaction_required")
        source_contract_preparation = await prepare_source_contract_import(repository, parsed)
        # Verify the official capture after CPU preparation, immediately before
        # the locked OCC check. Concurrent master changes reject preparation.
        await verify_current_capture(parsed)
    native_project = parsed.import_type == "project_master" and parsed.source_kind == "project_directory_json"
    if native_project:
        from .api_project_directory_publication import ApiProjectDirectoryPublication
        if (not isinstance(project_directory, ApiProjectDirectoryPublication)
                or project_directory.repo is not repository or not source_binding
                or source_binding.get("source_id") != "project_master"
                or not isinstance(import_run_id,str) or str(uuid.UUID(import_run_id)) != import_run_id):
            raise ValueError("file_import_project_directory_unwired")
    elif project_directory is not None or import_run_id is not None:
        raise ValueError("file_import_project_directory_unexpected")
    if source_binding is not None and parsed.import_type not in {"vendor_master","project_master"}:
        raise ValueError("file_import_source_binding_type_invalid")
    if source_binding is not None and parsed.import_type == "project_master" and not native_project:
        raise ValueError("file_import_project_directory_unwired")
    dsn = str(getattr(repository, "_dsn", "") or "").strip()
    if not dsn:
        if finalize_in_transaction is not None or validate_in_transaction is not None or source_binding is not None:
            raise ValueError("file_import_transaction_required")
        return _memory_file_import_response(
            repository,
            parsed,
            impact,
            operation_id,
            diagnostics_id,
            idempotency_key=idempotency_key,
        )

    from psycopg.types.json import Jsonb

    from .postgres_pool import AsyncPostgresPool

    entity_key = f"file_import:{parsed.import_type}"
    changed_master_rows: list[str] | None = (
        [] if native_contract or parsed.import_type in {"project_master", "vendor_master", "cost_code_dict"} else None
    )
    changed_contract_owners = {} if native_contract and parsed.source_metadata.get("mode") == "upsert" else None
    audit_id = uuid.uuid4().hex
    pool = getattr(repository, "_pool", None)
    if pool is None:
        pool = AsyncPostgresPool(dsn)
        repository._pool = pool
    conn = await pool.acquire()
    async with conn:
        async with conn.cursor() as cur:
            from .dependency_scopes import (
                DependencyScope,
                lock_global_scope,
                lock_source_import_inputs,
            )
            from .recovery_inputs import advance_input_revision

            changed_budget_projects: list[str] | None = None
            if parsed.import_type == "project_budget":
                # Keep the import/history fence without invalidating every
                # project's publication just to append one budget version.
                await lock_source_import_inputs(cur, org_id=user.org_id)
                if await _budget_import_supports_project_scope(cur, org_id=user.org_id):
                    changed_budget_projects = []
                else:
                    await lock_global_scope(cur, org_id=user.org_id)
            elif changed_master_rows is None or (native_contract and changed_contract_owners is None):
                await lock_global_scope(cur, org_id=user.org_id)
            else:
                # Serialize comparison with all business writers without making
                # an equal import invalidate otherwise-current publications.
                await lock_source_import_inputs(cur, org_id=user.org_id)
            await cur.execute(
                """
                insert into business_revisions(entity_key, revision)
                values (%s, 0)
                on conflict(entity_key) do nothing
                """,
                (entity_key,),
            )
            await cur.execute(
                """
                select revision from business_revisions
                where entity_key = %s
                for update
                """,
                (entity_key,),
            )
            row = await cur.fetchone()
            current_revision = int(row["revision"]) if row else 0
            if changed_master_rows is not None and current_revision != base_revision:
                from .secure_file_imports import ImportRevisionConflictError

                raise ImportRevisionConflictError(
                    f"base_revision {base_revision} is stale; current revision is {current_revision}"
                )
            if parsed.import_type in {"cost_code_dict", "project_master"}:
                from .cost_code_projection_jobs import lock_cost_code_dictionary

                await lock_cost_code_dictionary(cur)
            if scheduled_contract_import is not None:
                await scheduled_contract_import.require_authorized(repository, user=user, parsed=parsed, cursor=cur)
            if validate_in_transaction is not None:
                await validate_in_transaction(cur)
            project_ids: list[str] = []
            request_scope: dict[str, Any] = {}
            directory_result = {}
            if native_project:
                rows_imported,directory_result = await project_directory.apply_native(
                    cur,user=user,parsed=parsed,changed_rows=changed_master_rows,run_id=import_run_id)
            else:
                rows_imported = await _apply_rows(
                    cur, parsed, user=user, changed_master_rows=changed_master_rows,
                    trusted_master_source=source_binding is not None and parsed.import_type == "vendor_master",
                    changed_budget_projects=changed_budget_projects,
                    source_contract_preparation=source_contract_preparation, changed_contract_owners=changed_contract_owners,
                )
            business_changed = (changed_master_rows is None or bool(changed_master_rows)
                                or directory_result.get("source_owner_changed",False))
            if changed_budget_projects is not None:
                project_ids = sorted(set(changed_budget_projects))
                business_changed = bool(project_ids)
                request_scope = {"scope_version": 2, "scope_kind": "projects",
                                 "write_project_ids": project_ids, "comparison_project_ids": project_ids}
            contract_scope = None
            if changed_contract_owners is not None and business_changed:
                from .dependency_scopes import acquire_scope
                from .source_contract_changes import incremental_contract_scope
                contract_projects, contract_records = await incremental_contract_scope(cur, changed_contract_owners)
                contract_scope = DependencyScope(org_id=user.org_id, project_ids=contract_projects, source_records=contract_records)
                await acquire_scope(cur, contract_scope)
            elif changed_master_rows is not None and business_changed:
                await lock_global_scope(cur, org_id=user.org_id)
            if business_changed:
                input_scope = (DependencyScope(org_id=user.org_id, project_ids=tuple(project_ids))
                               if changed_budget_projects is not None
                               else DependencyScope(org_id=user.org_id, global_write=True))
                await advance_input_revision(cur, contract_scope or input_scope)
            revision = current_revision + int(business_changed)
            change_summary = (
                {}
                if changed_master_rows is None
                else {
                    "rows_changed": len(changed_master_rows),
                    "business_changed": business_changed,
                    "receipt_status": "applied" if business_changed else "audit_only",
                }
            )
            if native_contract and parsed.source_metadata.get("mode") == "replace_all_recoverable":
                from .source_contract_rebuild import read_replacement_result
                change_summary["contract_rebuild"] = await read_replacement_result(
                    cur, parsed.source_metadata, org_id=user.org_id
                )
            if native_project and business_changed:
                # New or renamed entries can recognize short/compound source
                # names that have no project UID yet. Refresh recognition via
                # the existing tree builder, preserving its manual overlays.
                project_ids, request_scope = [], {"dependency_global": True}
            elif parsed.import_type == "project_master" and business_changed:
                project_ids, request_scope = await _project_master_import_job_scope(
                    cur, parsed.rows, changed_project_ids=changed_master_rows)
            if parsed.import_type == "project_master" and business_changed:
                from .flow_contract_scope import with_project_contract_refresh

                impact = await with_project_contract_refresh(cur, impact)
            if business_changed:
                await cur.execute(
                    """
                    update business_revisions
                    set revision = %s, updated_at = now()
                    where entity_key = %s
                    """,
                    (revision, entity_key),
                )
            payload = {
                "import_type": parsed.import_type,
                "source_detail": parsed.source_detail,
                "rows_imported": rows_imported,
                "rows_skipped": parsed.rows_skipped,
                "warnings": parsed.warnings,
                **change_summary,
                **({"changed_types": ["project_master"]} if native_project else {}),
            }
            await cur.execute(
                """
                insert into business_mutations(
                    audit_id, operation_id, diagnostics_id, user_id, entity_key,
                    client_mutation_id, actor_session_id, idempotency_key, operation,
                    entity_type, entity_id, base_revision, revision, guard_revisions,
                    payload, impact
                )
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    audit_id,
                    operation_id,
                    diagnostics_id,
                    user.user_id,
                    entity_key,
                    idempotency_key or f"{parsed.import_type}-{uuid.uuid4().hex}",
                    actor_session_id,
                    idempotency_key or f"{parsed.import_type}-{uuid.uuid4().hex}",
                    "import",
                    parsed.entity_type,
                    parsed.import_type,
                    base_revision,
                    revision,
                    Jsonb({}),
                    Jsonb(payload),
                    Jsonb(impact.model_dump()),
                ),
            )
            if parsed.import_type == "cost_code_dict" and business_changed:
                from .cost_code_projection_jobs import (
                    cost_code_dictionary_snapshot,
                    flow_projection_authority_snapshot,
                )

                request_scope = {
                    "cost_code_dictionary": await cost_code_dictionary_snapshot(cur),
                    "flow_projection_authority": await flow_projection_authority_snapshot(cur),
                }
            queue_jobs = _queue_jobs
            queue_scope = {"project_ids": project_ids, "request_scope": request_scope}
            if native_contract:
                from .source_contract_rebuild import queue_source_contract_projection_jobs
                queue_jobs = queue_source_contract_projection_jobs
                queue_scope = {"historical_reset_rebuild_id": parsed.source_metadata.get("historical_reset_rebuild_id")}
                if contract_scope is not None:
                    queue_scope.update(incremental_scope=contract_scope, changed_contract_ids=sorted(changed_contract_owners))
                if scheduled_contract_import is not None:
                    # A restriction, not an authorization grant: ordinary queue consumers
                    # must leave these jobs to the same-run current-actor consumer.
                    queue_scope["source_schedule_import"] = {
                        "source_id": "sfh_contracts",
                        "run_id": scheduled_contract_import.claim.run_id,
                        "import_run_id": scheduled_contract_import.run_id,
                    }
            queued_jobs = (
                await queue_jobs(
                    cur,
                    impact,
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    source_detail=parsed.source_detail,
                    rows_imported=rows_imported,
                    rows_skipped=parsed.rows_skipped,
                    **queue_scope,
                )
                if business_changed
                else []
            )
            result = {
                "ok": True,
                "audit_id": audit_id,
                "import_type": parsed.import_type,
                "entity_type": parsed.entity_type,
                "revision": revision,
                "rows_imported": rows_imported,
                "rows_skipped": parsed.rows_skipped,
                "operation_id": operation_id,
                "diagnostics_id": diagnostics_id,
                "impacted": impact.model_dump(),
                "queued_jobs": [job.model_dump() for job in queued_jobs],
                "warnings": parsed.warnings,
                **change_summary,
            }

            if native_project:
                result.update(directory_result)
                from .models import MutationDryRunRequest
                from .postgres_repository import _append_change_event
                body=MutationDryRunRequest(operation="import",entity_type="project_master",
                    entity_id=project_directory.scope_key,revision_scope="collection",
                    base_revision=base_revision,client_mutation_id=str(import_run_id),
                    idempotency_key=idempotency_key,actor_session_id=actor_session_id)
                await _append_change_event(cur,body=body,user=user,audit_id=audit_id,
                    operation_id=operation_id,diagnostics_id=diagnostics_id,revision=revision,
                    authoritative={"source_id":"project_master","source_version":directory_result["source_version"],
                        "source_batch_id":str(import_run_id),"revision":revision,
                        "invalidation":{"global":True,"project_ids":[]}},content_hash="",scope_key="__org__")
            if finalize_in_transaction is not None:
                await finalize_in_transaction(cur, result)
    return result


def _memory_file_import_response(
    repository: Any,
    parsed: ParsedImportFile,
    impact: ImpactRule,
    operation_id: str,
    diagnostics_id: str,
    *,
    idempotency_key: str = "",
) -> dict[str, Any]:
    entity_key = f"file_import:{parsed.import_type}"
    revisions = getattr(repository, "file_import_revisions", None)
    if revisions is None:
        revisions = {}
        repository.file_import_revisions = revisions
    responses = getattr(repository, "file_import_responses_by_idempotency_key", None)
    if responses is None:
        responses = {}
        repository.file_import_responses_by_idempotency_key = responses
    response_key = (entity_key, str(idempotency_key or "").strip())
    if response_key[1] and response_key in responses:
        return dict(responses[response_key])
    revision = int(revisions.get(entity_key, 0)) + 1
    revisions[entity_key] = revision
    records = getattr(repository, "file_import_records", None)
    if records is None:
        records = {}
        repository.file_import_records = records
    records[entity_key] = [dict(row) for row in parsed.rows]
    audit_id = uuid.uuid4().hex
    audits = getattr(repository, "file_import_audits", None)
    if audits is None:
        audits = []
        repository.file_import_audits = audits
    audits.append(
        {
            "audit_id": audit_id,
            "entity_key": entity_key,
            "operation_id": operation_id,
            "diagnostics_id": diagnostics_id,
            "rows_imported": len(parsed.rows),
        }
    )
    response = {
        "ok": True,
        "import_type": parsed.import_type,
        "entity_type": parsed.entity_type,
        "revision": revision,
        "audit_id": audit_id,
        "rows_imported": len(parsed.rows),
        "rows_skipped": parsed.rows_skipped,
        "operation_id": operation_id,
        "diagnostics_id": diagnostics_id,
        "impacted": impact.model_dump(),
        "queued_jobs": [],
        "warnings": list(parsed.warnings),
    }
    if response_key[1]:
        responses[response_key] = dict(response)
    return response


async def _queue_jobs(
    cur: Any,
    impact: ImpactRule,
    *,
    audit_id: str,
    operation_id: str,
    diagnostics_id: str,
    source_detail: str,
    rows_imported: int,
    rows_skipped: int,
    project_ids: list[str] | None = None,
    request_scope: dict[str, Any] | None = None,
    source_key: str = "",
    source_batch_id: str = "",
) -> list[QueuedJob]:
    from psycopg.types.json import Jsonb

    from .deferred_project_publication import publication_request_scope

    queued: list[QueuedJob] = []
    for job_type in impact.compute_jobs:
        job = QueuedJob(
            job_id=uuid.uuid4().hex,
            job_type=job_type,
            cache_scopes=list(impact.cache_scopes),
            project_ids=list(project_ids or ()),
            request_scope=publication_request_scope(job_type, request_scope),
        )
        queued.append(job)
        await cur.execute(
            """
            insert into business_compute_jobs(
                job_id, audit_id, operation_id, diagnostics_id, job_type,
                cache_scopes, project_ids, source_key, source_batch_id, request_scope, source_detail,
                rows_imported, rows_skipped, status
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                job.job_id,
                audit_id,
                operation_id,
                diagnostics_id,
                job.job_type,
                Jsonb(job.cache_scopes),
                Jsonb(job.project_ids),
                source_key,
                source_batch_id,
                Jsonb(job.request_scope),
                source_detail,
                rows_imported,
                rows_skipped,
                job.status,
            ),
        )
    return queued


async def _project_master_import_job_scope(
    cur: Any,
    rows: list[dict[str, Any]],
    *,
    changed_project_ids: list[str] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Freeze affected records after names have resolved to authoritative UIDs."""

    names = {
        " ".join(_text(row.get("project_name")).casefold().split())
        for row in rows
        if _text(row.get("project_name"))
    }
    if not names:
        return [], {"source_records": []}

    await cur.execute(
        """select project_id,project_name
        from cloud_project_master
        where org_id=%s and coalesce(is_deleted,0)=0
        order by project_id""",
        (ORG_ID,),
    )
    master_rows = [dict(row) for row in await cur.fetchall()]
    matched_rows = [
        row
        for row in master_rows
        if " ".join(_text(row.get("project_name")).casefold().split()) in names
    ]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in matched_rows:
        key = " ".join(_text(row.get("project_name")).casefold().split())
        by_name.setdefault(key, []).append(row)
    if any(len(matches) > 1 for matches in by_name.values()):
        raise ValueError("project_name_ambiguous")
    if changed_project_ids is not None:
        changed = set(changed_project_ids)
        matched_rows = [row for row in matched_rows if _text(row.get("project_id")) in changed]
        if {_text(row.get("project_id")) for row in matched_rows} != changed:
            raise ValueError("project_import_changed_identity_missing")
        names = {" ".join(_text(row.get("project_name")).casefold().split()) for row in matched_rows}
    project_ids = sorted(
        _text(row.get("project_id")) for row in matched_rows if _text(row.get("project_id"))
    )
    tokens = sorted(names)
    await cur.execute(
        """select distinct affected.source_key,affected.record_key
        from (
          select leaf.source_key,leaf.record_key
          from business_flow_projection_leaf_rows leaf
          where leaf.org_id=%s and leaf.recognized_project_id=any(%s::text[])
          union
          select source.source_key,source.record_key
          from source_transactions source
          cross join lateral unnest(array[
            coalesce(source.desc_project,''),
            coalesce(source.desc_project_addr,''),
            coalesce(source.sw_project_addr,''),
            coalesce(source.raw_json->>'source_project_token',''),
            coalesce(source.raw_json->>'source_project_text','')
          ]) candidate(value)
          cross join lateral regexp_split_to_table(candidate.value, '\\|') token(value)
          where source.org_id=%s and coalesce(source.is_deleted,0)=0
            and lower(regexp_replace(trim(token.value), '\\s+', ' ', 'g'))=any(%s::text[])
        ) affected
        order by affected.source_key,affected.record_key""",
        (ORG_ID, project_ids, ORG_ID, tokens),
    )
    records = [dict(row) for row in await cur.fetchall()]
    from .source_import_changes import address_evidence_peers

    peers = await address_evidence_peers(cur, names, directory_change=True)
    existing = {(r["source_key"], r["record_key"]) for r in records}
    records.extend({"source_key": sk, "record_key": key} for sk, key in sorted(peers - existing))
    if records:
        source_keys = [str(row["source_key"]) for row in records]
        record_keys = [str(row["record_key"]) for row in records]
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            select distinct leaf.recognized_project_id as project_id
            from business_flow_projection_leaf_rows leaf
            join scoped on scoped.source_key=leaf.source_key
             and scoped.record_key=leaf.record_key
            where leaf.org_id=%s and leaf.recognized_project_id<>''
            order by leaf.recognized_project_id""",
            (source_keys, record_keys, ORG_ID),
        )
        project_ids = sorted(
            {
                *project_ids,
                *(
                    str(row.get("project_id") or "").strip()
                    for row in await cur.fetchall()
                    if str(row.get("project_id") or "").strip()
                ),
            }
        )
    return project_ids, {
        "source_records": [
            {
                "source_key": str(row["source_key"]),
                "record_key": str(row["record_key"]),
            }
            for row in records
        ]
    }


async def _apply_rows(
    cur: Any,
    parsed: ParsedImportFile,
    *,
    user: UserContext,
    changed_master_rows: list[str] | None = None,
    trusted_master_source: bool = False,
    changed_budget_projects: list[str] | None = None,
    source_contract_preparation=None,
    changed_contract_owners=None,
) -> int:
    if parsed.import_type == "contract_ledger" and parsed.source_kind == "reviewed_lark_contracts":
        raise ValueError("reviewed_contract_native_sync_unavailable")
    if parsed.import_type == "contract_ledger" and parsed.source_kind == "verified_lark_contract_capture":
        from .source_contract_import import apply_source_contract_rows
        if changed_master_rows is None:
            raise ValueError("source_contract_change_tracking_required")
        return await apply_source_contract_rows(cur, parsed, user=user, changed_rows=changed_master_rows,
                                               prepared=source_contract_preparation, changed_owners=changed_contract_owners)
    if parsed.import_type == "project_master":
        return await _apply_project_master(cur, parsed.rows, changed_rows=changed_master_rows)
    if parsed.import_type == "vendor_master":
        return await _apply_vendor_master(cur, parsed.rows, changed_rows=changed_master_rows,
                                          trusted_master_source=trusted_master_source)
    if parsed.import_type == "cost_code_dict":
        return await _apply_cost_code_dict(cur, parsed.rows, changed_rows=changed_master_rows)
    if parsed.import_type == "project_area":
        return await _apply_project_area(cur, parsed.rows)
    if parsed.import_type == "off_process_cost":
        return await _apply_off_process_cost(cur, parsed.rows)
    if parsed.import_type == "contract_ledger":
        return await _apply_contract_ledger(cur, parsed.rows, user=user)
    if parsed.import_type == "project_budget":
        return await _apply_project_budget(cur, parsed.rows, user=user,
                                           changed_project_ids=changed_budget_projects)
    raise ValueError(f"unsupported business file import apply: {parsed.import_type}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


async def _resolve_project_id(cur: Any, value: Any) -> str:
    raw = _text(value)
    if not raw:
        raise ValueError("project_name_required")
    await cur.execute(
        """
        select project_id from cloud_project_master
        where org_id = %s and coalesce(is_deleted, 0) = 0
          and lower(trim(project_name)) = lower(trim(%s))
        order by project_id
        limit 2
        """,
        (ORG_ID, raw),
    )
    rows = list(await cur.fetchall())
    if not rows:
        raise ValueError("project_name_not_found")
    if len(rows) != 1:
        raise ValueError("project_name_ambiguous")
    return str(rows[0]["project_id"] or "").strip()


async def _apply_project_master(
    cur: Any, rows: list[dict[str, Any]], *, changed_rows: list[str] | None = None,
    bound_ids: tuple[str, ...] | None = None,
    allow_bound_manual: bool = False,
) -> int:
    if allow_bound_manual and bound_ids is None:
        raise ValueError("project_manual_binding_required")
    if bound_ids is not None and (
        len(bound_ids) != len(rows)
        or any(not isinstance(value, str) or not value.strip() for value in bound_ids)
        or len(set(bound_ids)) != len(bound_ids)
    ):
        raise ValueError("project_binding_set_invalid")
    if any(not _text(row.get("project_name")) for row in rows):
        raise ValueError("project_name_required")
    normalized_names = [
        " ".join(_text(row.get("project_name")).casefold().split()) for row in rows
    ]
    if len(normalized_names) != len(set(normalized_names)):
        raise ValueError("project_name_duplicate_in_import")

    await cur.execute(
        """select project_id,project_number,project_name,raw_json,source,revision,is_deleted
        from cloud_project_master
        where org_id=%s
        order by project_id collate "C" for update""",
        (ORG_ID,),
    )
    existing_by_name: dict[str, list[dict[str, Any]]] = {}
    existing_by_id: dict[str, dict[str, Any]] = {}
    for existing_row in await cur.fetchall():
        existing = dict(existing_row)
        existing_by_id[existing["project_id"]] = existing
        key = " ".join(_text(existing.get("project_name")).casefold().split())
        if key:
            existing_by_name.setdefault(key, []).append(existing)
    if bound_ids is None and any(len(existing_by_name.get(key, [])) > 1 for key in normalized_names):
        raise ValueError("project_name_ambiguous")
    resolved_ids = bound_ids if bound_ids is not None else tuple(
        _text((existing_by_name.get(key) or [{}])[0].get("project_id"))
        or f"project-{uuid.uuid4().hex}" for key in normalized_names)

    count = 0
    now = _now()
    for position, (row, name_key) in enumerate(zip(rows, normalized_names, strict=True)):
        name = _text(row.get("project_name"))
        matches = existing_by_name.get(name_key, [])
        existing = matches[0] if matches else {}
        if bound_ids is not None:
            bound_id = bound_ids[position]
            if matches and bound_id not in {item["project_id"] for item in matches}:
                raise ValueError("project_name_belongs_to_another_identity")
            existing = existing_by_id.get(bound_id, {})
        if _text(existing.get("source")) == "manual":
            if int(existing.get("is_deleted") or 0) != 0:
                raise ValueError("project_name_manual_deleted_requires_restore")
            # Active manual master data remains authoritative.  Its UID can be
            # used by the rest of this import, but the file must not overwrite
            # the user's number, spelling or metadata.
            if not allow_bound_manual:
                continue
        project_id = resolved_ids[position]
        retained_source = "manual" if allow_bound_manual and _text(existing.get("source"))=="manual" else "file_import"
        number = (_text(row.get("project_number")) or _text(existing.get("project_number"))) if bound_ids is not None else (
            _text(row.get("project_number") or row.get("project_id"))
            or _text(existing.get("project_number"))
        )
        raw = existing.get("raw_json") or {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "{}")
            except (TypeError, ValueError):
                raw = {}
        raw = dict(raw) if isinstance(raw, dict) else {}
        raw.update(
            {
                key: value
                for key, value in row.items()
                if key not in {"project_id", "project_number", "project_name"}
            }
        )
        raw.update(
            project_id=project_id,
            project_number=number,
            project_name=name,
        )
        await cur.execute(
            """
            insert into cloud_project_master(
                org_id, project_id, project_number, project_name, raw_json,
                source, created_at, updated_at, revision, is_deleted, deleted_at
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, 1, 0, null)
            on conflict(org_id, project_id) do update set
                project_number = excluded.project_number,
                project_name = excluded.project_name,
                raw_json = excluded.raw_json,
                source = excluded.source,
                updated_at = excluded.updated_at,
                revision = cloud_project_master.revision + 1,
                is_deleted = 0,
                deleted_at = null
            where (cloud_project_master.project_number,cloud_project_master.project_name,
                   cloud_project_master.raw_json,cloud_project_master.source,
                   cloud_project_master.is_deleted,cloud_project_master.deleted_at)
              is distinct from (excluded.project_number,excluded.project_name,
                   excluded.raw_json,excluded.source,excluded.is_deleted,excluded.deleted_at)
            returning revision
            """,
            (ORG_ID, project_id, number, name, _json(raw), retained_source, now, now),
        )
        revision_row = await cur.fetchone()
        count += 1
        if revision_row is None:
            continue
        if changed_rows is not None:
            changed_rows.append(project_id)
        revision = int(revision_row["revision"])
        await cur.execute(
            """
            insert into business_revisions(
                entity_key, revision, entity_type, entity_id, revision_scope,
                updated_at
            )
            values (%s, %s, 'project_master', %s, 'row', now())
            on conflict(entity_key) do update set
                revision = excluded.revision,
                entity_type = excluded.entity_type,
                entity_id = excluded.entity_id,
                revision_scope = excluded.revision_scope,
                updated_at = excluded.updated_at
            """,
            (f"project_master:{project_id}", revision, project_id),
        )
        existing_by_name[name_key] = [
            {
                "project_id": project_id,
                "project_number": number,
                "project_name": name,
                "raw_json": raw,
                "revision": revision,
            }
        ]
    return count


async def _apply_vendor_master(
    cur: Any, rows: list[dict[str, Any]], *, changed_rows: list[str] | None = None,
    trusted_master_source: bool = False,
) -> int:
    # Supplier numbers are identifiers, never display-name fallbacks.  Validate
    # the complete batch before the first write so a missing direct name cannot
    # partially import and later leak e.g. ``VEN-0681`` into recognition cells.
    if any(not _text(row.get("vendor_name")) for row in rows):
        raise ValueError("vendor_name_required")
    from .supplier_master import lock_supplier_master, supplier_import_identities
    from .supplier_scope_codes import supplier_import_defaults

    await lock_supplier_master(cur)
    defaults = await supplier_import_defaults(cur, rows)
    identities = await supplier_import_identities(cur, rows, trusted_master_source=trusted_master_source)
    count = 0
    now = _now()
    for row, (codes, manual), (vendor_id, number, name) in zip(rows, defaults, identities, strict=True):
        await cur.execute(
            """
            insert into cloud_vendor_master(
                org_id, vendor_id, vendor_number, vendor_name, normalized_vendor_name,
                scope_of_work, scope_cost_codes, scope_codes_manual,
                raw_json, source, created_at, updated_at, revision, is_deleted, deleted_at
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'file_import', %s, %s, 1, 0, null)
            on conflict(org_id, vendor_id) do update set
                vendor_number = excluded.vendor_number,
                recognition_aliases = case when cloud_vendor_master.vendor_name<>excluded.vendor_name
                    and cloud_vendor_master.vendor_name<>''
                    and not cloud_vendor_master.recognition_aliases ? cloud_vendor_master.vendor_name
                    then cloud_vendor_master.recognition_aliases || jsonb_build_array(cloud_vendor_master.vendor_name)
                    else cloud_vendor_master.recognition_aliases end,
                is_supplemental = false,
                vendor_name = excluded.vendor_name,
                normalized_vendor_name = excluded.normalized_vendor_name,
                scope_of_work = coalesce(nullif(excluded.scope_of_work, ''), cloud_vendor_master.scope_of_work),
                scope_cost_codes = case when excluded.scope_codes_manual then excluded.scope_cost_codes
                    when cloud_vendor_master.scope_codes_manual or excluded.scope_of_work='' then cloud_vendor_master.scope_cost_codes
                    else excluded.scope_cost_codes end,
                scope_codes_manual = excluded.scope_codes_manual or cloud_vendor_master.scope_codes_manual,
                raw_json = excluded.raw_json,
                source = case when %s and cloud_vendor_master.source='manual'
                    then cloud_vendor_master.source else excluded.source end,
                updated_at = excluded.updated_at,
                revision = cloud_vendor_master.revision + 1,
                is_deleted = 0,
                deleted_at = null
            where (cloud_vendor_master.vendor_number,cloud_vendor_master.vendor_name,
                   cloud_vendor_master.normalized_vendor_name,cloud_vendor_master.scope_of_work,
                   cloud_vendor_master.scope_cost_codes,cloud_vendor_master.scope_codes_manual,
                   cloud_vendor_master.is_supplemental,cloud_vendor_master.raw_json,
                   cloud_vendor_master.source,cloud_vendor_master.is_deleted,cloud_vendor_master.deleted_at)
              is distinct from (excluded.vendor_number,excluded.vendor_name,excluded.normalized_vendor_name,
                   coalesce(nullif(excluded.scope_of_work,''),cloud_vendor_master.scope_of_work),
                   case when excluded.scope_codes_manual then excluded.scope_cost_codes
                     when cloud_vendor_master.scope_codes_manual or excluded.scope_of_work='' then cloud_vendor_master.scope_cost_codes
                     else excluded.scope_cost_codes end,
                   excluded.scope_codes_manual or cloud_vendor_master.scope_codes_manual,
                   false,excluded.raw_json,case when %s and cloud_vendor_master.source='manual'
                       then cloud_vendor_master.source else excluded.source end,
                   excluded.is_deleted,excluded.deleted_at)
            returning revision
            """,
            (
                ORG_ID,
                vendor_id,
                number,
                name,
                _normalized_id(name),
                _text(row.get("scope_of_work")),
                codes,
                manual,
                _json(row),
                now,
                now,
                trusted_master_source,
                trusted_master_source,
            ),
        )
        revision_row = await cur.fetchone()
        count += 1
        if revision_row is None:
            continue
        if changed_rows is not None:
            changed_rows.append(vendor_id)
        await cur.execute(
            """insert into business_revisions(entity_key,revision,entity_type,entity_id,revision_scope,updated_at)
            values(%s,%s,'vendor_master',%s,'row',now()) on conflict(entity_key) do update set
            revision=excluded.revision,entity_type=excluded.entity_type,entity_id=excluded.entity_id,
            revision_scope=excluded.revision_scope,updated_at=excluded.updated_at""",
            (f"vendor_master:{vendor_id}", int(revision_row["revision"]), vendor_id),
        )
    return count


async def _apply_cost_code_dict(
    cur: Any, rows: list[dict[str, Any]], *, changed_rows: list[str] | None = None,
) -> int:
    count = 0
    now = _now()
    for row in rows:
        code = _text(row.get("code"))
        if not code:
            continue
        await cur.execute(
            """
            insert into cloud_cost_code_dict(
                org_id, code, description, desc_zh, scope_en, scope_zh, level,
                sort_index, source, created_at, updated_at, revision, is_deleted, deleted_at, raw_json
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, 'file_import', %s, %s, 1, 0, null, %s)
            on conflict(org_id, code) do update set
                description = excluded.description,
                desc_zh = excluded.desc_zh,
                scope_en = excluded.scope_en,
                scope_zh = excluded.scope_zh,
                level = excluded.level,
                sort_index = excluded.sort_index,
                source = excluded.source,
                updated_at = excluded.updated_at,
                revision = cloud_cost_code_dict.revision + 1,
                is_deleted = 0,
                deleted_at = null,
                raw_json = excluded.raw_json
            where (cloud_cost_code_dict.description,cloud_cost_code_dict.desc_zh,
                   cloud_cost_code_dict.scope_en,cloud_cost_code_dict.scope_zh,cloud_cost_code_dict.level,
                   cloud_cost_code_dict.sort_index,cloud_cost_code_dict.source,cloud_cost_code_dict.is_deleted,
                   cloud_cost_code_dict.deleted_at,cloud_cost_code_dict.raw_json)
              is distinct from (excluded.description,excluded.desc_zh,excluded.scope_en,excluded.scope_zh,
                   excluded.level,excluded.sort_index,excluded.source,excluded.is_deleted,
                   excluded.deleted_at,excluded.raw_json)
            returning code
            """,
            (
                ORG_ID,
                code,
                _text(row.get("description")),
                _text(row.get("desc_zh")),
                _text(row.get("scope_en")),
                _text(row.get("scope_zh")),
                int(row.get("level") or 3),
                int(row.get("sort_index") or count),
                now,
                now,
                _json(row),
            ),
        )
        if await cur.fetchone() is not None and changed_rows is not None:
            changed_rows.append(code)
        count += 1
    return count


async def _apply_project_area(cur: Any, rows: list[dict[str, Any]]) -> int:
    count = 0
    now = _now()
    allowed = {
        "project_type",
        "construction_type",
        "zone",
        "occupancy_group",
        "floor_count",
        "plot_area",
        "main_living_area",
        "main_floor_1_area",
        "main_floor_2_area",
        "main_floor_3_area",
        "main_garage_area",
        "main_porch_area",
        "adu_living_area",
    }
    for row in rows:
        project_id = await _resolve_project_id(cur, row.get("project_name"))
        if not project_id:
            continue
        fields = {
            key: row.get(key) for key in allowed if key in row and row.get(key) not in (None, "")
        }
        if not fields:
            continue
        columns = [
            "org_id",
            "project_id",
            *fields.keys(),
            "created_at",
            "updated_at",
            "revision",
            "is_deleted",
            "deleted_at",
        ]
        values = [ORG_ID, project_id, *fields.values(), now, now, 1, 0, None]
        update = ", ".join(f"{key}=excluded.{key}" for key in fields)
        sql = f"""
            insert into cloud_project_profile({", ".join(columns)})
            values ({", ".join("%s" for _ in values)})
            on conflict(org_id, project_id) do update set
                {update},
                updated_at = excluded.updated_at,
                revision = cloud_project_profile.revision + 1,
                is_deleted = 0,
                deleted_at = null
        """
        await cur.execute(sql, tuple(values))
        count += 1
    return count




async def _apply_off_process_cost(cur: Any, rows: list[dict[str, Any]]) -> int:
    count = 0
    now = _now()
    for row in rows:
        project_id = await _resolve_project_id(cur, row.get("project_name"))
        if not project_id:
            continue
        payload = _json(row)
        row_id = "off-" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]
        await cur.execute(
            """
            insert into cloud_off_process_cost(
                id, org_id, project_name, cost_code, amount, cost_item, cost_desc,
                vendor_id, payee, pay_date, include_in_dynamic, project_id,
                created_at, updated_at, revision, is_deleted, deleted_at, raw_json
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 0, null, %s)
            on conflict(id) do update set
                project_name = excluded.project_name,
                cost_code = excluded.cost_code,
                amount = excluded.amount,
                cost_item = excluded.cost_item,
                cost_desc = excluded.cost_desc,
                vendor_id = excluded.vendor_id,
                payee = excluded.payee,
                pay_date = excluded.pay_date,
                include_in_dynamic = excluded.include_in_dynamic,
                project_id = excluded.project_id,
                updated_at = excluded.updated_at,
                revision = cloud_off_process_cost.revision + 1,
                is_deleted = 0,
                deleted_at = null,
                raw_json = (coalesce(nullif(cloud_off_process_cost.raw_json,''),'{}')::jsonb
                            || excluded.raw_json::jsonb)::text
            """,
            (
                row_id,
                ORG_ID,
                _text(row.get("project_name")),
                _text(row.get("cost_code")),
                _text(row.get("amount")),
                _text(row.get("cost_item")),
                _text(row.get("cost_desc")),
                _text(row.get("vendor_id")),
                _text(row.get("payee")),
                _text(row.get("pay_date")),
                _text(row.get("include_in_dynamic") or "yes"),
                project_id,
                now,
                now,
                payload,
            ),
        )
        count += 1
    return count


async def _apply_contract_ledger(cur: Any, rows: list[dict[str, Any]], *, user: UserContext) -> int:
    from costflow.services.contract_award_status import award_category
    from costflow.services.contract_ledger_import import file_contract_line
    from costflow.services.supplier_directory import resolve_ordinary_contract_supplier

    from .contract_edit_history import publish_cascade_line_revisions
    from .financial_ledger_accounting import lock_accounting_mutation_scopes
    from .flow_leaf_projection import (
        _cost_code_index,
        _vendor_authority_rows,
        _vendor_resolver_from_rows,
    )
    from .models import MutationDryRunRequest
    from .repository import MutationRejected

    def contract_identity(row, project_id, supplier_key):
        basis = _json({"project_id": project_id, "vendor_id": supplier_key,
                       "contract_name": row.get("contract_name"), "amount": row.get("contract_amount")})
        return "contract-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    now = _now()
    resolver = _vendor_resolver_from_rows(await _vendor_authority_rows(cur))
    dictionary = await _cost_code_index(cur) if any(row.get("details") for row in rows) else None
    retained_ids = await _ordinary_contract_source_ids(cur, rows)
    prepared = []
    for row in rows:
        project_id = await _resolve_project_id(cur, row.get("project_name"))
        raw_vendor = _text(row.get("vendor_name"))
        _, vendor_id, supplier_state = resolve_ordinary_contract_supplier(raw_vendor, resolver)
        vendor_ambiguous = supplier_state == "ambiguous"
        # A legacy fallback is an identity lookup key only. It is not a vendor ID.
        legacy = contract_identity(row, project_id, _normalized_id(raw_vendor))
        preferred = contract_identity(row, project_id, vendor_id) if vendor_id else legacy
        identities = sorted({preferred, legacy, *retained_ids.get(_ordinary_contract_source_key(row), ())})
        prepared.append(({**row, "_ordinary_vendor_ambiguous": vendor_ambiguous},
                         project_id, vendor_id, preferred, identities))
    await lock_accounting_mutation_scopes(cur, [MutationDryRunRequest(
        operation="upsert", entity_type="contract_ledger", entity_id=identity, client_mutation_id=f"import-lock:{identity}",
        payload={"project_id": project_id, "project_name": row.get("project_name")})
        for row, project_id, _vendor, _preferred, identities in prepared
        for identity in identities], user)
    for row, project_id, _vendor, _preferred, _identities in prepared:
        if await _resolve_project_id(cur, row.get("project_name")) != project_id:
            raise MutationRejected(409, "project_scope_changed", "project changed; refresh the import preview")
    seen: dict[str, dict[str, Any]] = {}
    written = 0
    for row, project_id, vendor_id, preferred, identities in prepared:
        await cur.execute(
            """select * from cloud_contract_ledger
            where org_id=%s and id=any(%s::text[]) order by id for update""",
            (ORG_ID, identities),
        )
        candidates = await cur.fetchall()
        if len(candidates) > 1:
            raise MutationRejected(409, "contract_file_identity_ambiguous", "contract identity requires review")
        existing = dict(candidates[0]) if candidates else {}
        contract_id = existing.get("id") or preferred
        details = row.get("details") or []
        previous = seen.get(contract_id)
        if previous is not None:
            if details or previous.get("details"):
                raise MutationRejected(409, "contract_file_identity_ambiguous", "contract detail ownership requires review")
            if award_category(previous.get("award_status")) != award_category(row.get("award_status")):
                raise MutationRejected(409, "contract_file_identity_ambiguous", "contract award status requires review")
            if previous == row:
                continue
        seen[contract_id] = row
        if existing.get("is_deleted"):
            raise MutationRejected(409, "contract_file_identity_ambiguous", "deleted contract requires explicit restore")
        old_import = json.loads(existing.get("raw_json") or "{}")
        if not isinstance(old_import, dict) or "_source_contract" in old_import:
            raise MutationRejected(409, "contract_file_identity_ambiguous", "contract identity requires review")
        header, evidence = _ordinary_contract_header(row, existing, old_import, project_id, vendor_id)
        manual_fields = evidence.get("_manual_contract_fields") or ()
        if "vendor_name" in manual_fields and "vendor_id" not in manual_fields:
            _, header["vendor_id"], supplier_state = resolve_ordinary_contract_supplier(header["vendor_name"], resolver)
            evidence["_ordinary_vendor_ambiguous"] = supplier_state == "ambiguous"
        if details:
            if (header["project_id"] != project_id or any(
                    _text(detail.get("detail_project")).casefold() not in {"", _text(row.get("project_name")).casefold()}
                    for detail in details)):
                evidence["_contract_file_details_pending"] = "project"
            elif await _ordinary_contract_lines_protected(cur, contract_id):
                evidence["_contract_file_details_pending"] = "existing_lines"
        evidence["_contract_file_details_active"] = (
            bool(details) and not evidence.get("_contract_file_details_pending")
        ) or bool(old_import.get("_contract_file_details_active"))
        await cur.execute(
            """
            insert into cloud_contract_ledger(
                id, org_id, contract_name, vendor_id, vendor_name, contract_amount,
                signed_date, remark, project_id, contracting_method, award_status,
                preview_url, download_url, created_at, updated_at, revision, is_deleted, deleted_at, raw_json
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 0, null, %s)
            on conflict(id) do update set
                contract_name = excluded.contract_name,
                vendor_id = excluded.vendor_id,
                vendor_name = excluded.vendor_name,
                contract_amount = excluded.contract_amount,
                signed_date = excluded.signed_date,
                remark = excluded.remark,
                project_id = excluded.project_id,
                contracting_method = excluded.contracting_method,
                award_status = excluded.award_status,
                preview_url = excluded.preview_url,
                download_url = excluded.download_url,
                updated_at = excluded.updated_at,
                revision = cloud_contract_ledger.revision + 1,
                is_deleted = 0,
                deleted_at = null,
                raw_json = excluded.raw_json
            returning id,revision
            """,
            (
                contract_id,
                ORG_ID,
                header["contract_name"],
                header["vendor_id"],
                header["vendor_name"],
                header["contract_amount"],
                header["signed_date"],
                header["remark"],
                header["project_id"],
                header["contracting_method"],
                header["award_status"],
                header["preview_url"],
                header["download_url"],
                now,
                now,
                _json(evidence),
            ),
        )
        await publish_cascade_line_revisions(cur, await cur.fetchall(), entity_type="contract_ledger")
        if details and not evidence.get("_contract_file_details_pending"):
            lines = [file_contract_line(detail, _text(row.get("contract_name")), dictionary)
                     for detail in details]
            await _apply_ordinary_contract_lines(cur, contract_id, project_id, lines, now)
        written += 1
    return written


def _ordinary_contract_source_key(row):
    return (
        *(" ".join(_text(row.get(key)).casefold().split())
          for key in ("project_name", "contract_name", "vendor_name")),
        _number(row.get("contract_amount")),
    )


async def _ordinary_contract_source_ids(cur, rows):
    requested = {_ordinary_contract_source_key(row) for row in rows}
    await cur.execute(
        """select id,raw_json from cloud_contract_ledger
        where org_id=%s and left(id,9)='contract-'""", (ORG_ID,),
    )
    retained = defaultdict(set)
    for row in await cur.fetchall():
        try:
            evidence = json.loads(row["raw_json"] or "{}")
        except ValueError:
            continue
        if isinstance(evidence, dict) and "source_sheet" in evidence and "raw" in evidence:
            key = _ordinary_contract_source_key(evidence)
            if key in requested:
                retained[key].add(row["id"])
    return retained


def _ordinary_contract_header(row, existing, old_import, project_id, vendor_id):
    from .contract_edit_history import ORDINARY_IMPORT_HEADER_FIELDS

    header = {key: _text(row.get(key)) for key in ORDINARY_IMPORT_HEADER_FIELDS}
    header.update(project_id=project_id, vendor_id=vendor_id, contract_amount=_number(row.get("contract_amount")))
    manual = set(old_import.get("_manual_contract_fields") or ())
    if existing:
        manual.update(key for key in ORDINARY_IMPORT_HEADER_FIELDS & old_import.keys()
                      if key not in {"project_id", "vendor_id"}
                      and existing.get(key) != old_import[key])
        if existing.get("project_id") != project_id:
            manual.add("project_id")
        header.update({key: existing.get(key) for key in manual & ORDINARY_IMPORT_HEADER_FIELDS})
    evidence = {**row, "_ordinary_contract_file": True}
    if manual:
        evidence["_manual_contract_fields"] = sorted(manual & ORDINARY_IMPORT_HEADER_FIELDS)
    if "award_status" in manual or "_manual_award_status" in old_import:
        evidence["_manual_award_status"] = " ".join(_text(header["award_status"]).casefold().split())
    return header, evidence


async def _ordinary_contract_lines_protected(cur, contract_id):
    await cur.execute(
        """select id,is_deleted,raw_json from cloud_contract_ledger_lines
        where org_id=%s and contract_id=%s order by id for update""", (ORG_ID, contract_id),
    )
    existing = await cur.fetchall()
    for row in existing:
        try:
            raw = json.loads(row["raw_json"] or "{}")
        except ValueError:
            return True
        if not isinstance(raw, dict):
            return True
        if raw.get("user_edited") or (not row["is_deleted"] and "_contract_file_line" not in raw):
            return True
    return False


async def _apply_ordinary_contract_lines(cur, contract_id, project_id, lines, now):
    from .contract_edit_history import publish_cascade_line_revisions

    kept_ids = []
    occurrences: dict[str, int] = {}
    for line in lines:
        source = line["evidence"]["_contract_file_line"]
        basis = _json([line["scope_cost_code"] or source["cost_code"], source["detail_description"]])
        digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:20]
        ordinal = occurrences.get(digest, 0) + 1
        occurrences[digest] = ordinal
        line_id = f"{contract_id}:file-line:{digest}:{ordinal}"
        kept_ids.append(line_id)
        await cur.execute(
            """insert into cloud_contract_ledger_lines(
                id,org_id,contract_id,project_id,scope_cost_code,split_amount,raw_json,
                created_at,updated_at,revision,is_deleted,deleted_at
            ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,1,0,null)
            on conflict(id) do update set project_id=excluded.project_id,
                scope_cost_code=excluded.scope_cost_code,split_amount=excluded.split_amount,
                raw_json=excluded.raw_json,updated_at=excluded.updated_at,
                revision=cloud_contract_ledger_lines.revision+1,is_deleted=0,deleted_at=null
            where cloud_contract_ledger_lines.org_id=excluded.org_id
              and cloud_contract_ledger_lines.contract_id=excluded.contract_id
            returning id,revision""",
            (line_id, ORG_ID, contract_id, project_id, line["scope_cost_code"], line["split_amount"],
             _json(line["evidence"]), now, now),
        )
        changed = await cur.fetchall()
        if not changed:
            raise ValueError("contract_file_line_identity_collision")
        await publish_cascade_line_revisions(cur, changed)
    await cur.execute(
        """update cloud_contract_ledger_lines set is_deleted=1,deleted_at=%s,updated_at=%s,revision=revision+1
        where org_id=%s and contract_id=%s and coalesce(is_deleted,0)=0 and not(id=any(%s::text[]))
        returning id,revision""", (now, now, ORG_ID, contract_id, kept_ids),
    )
    await publish_cascade_line_revisions(cur, await cur.fetchall())


async def _budget_import_supports_project_scope(cur: Any, *, org_id: str) -> bool:
    """Retain the global initialization/legacy-seal path until it can be copied."""
    from .deferred_project_publication import deferred_publication_enabled
    from .project_publication_inputs import _FINANCIAL_SCOPE_RULES, _global_repair_required

    deferred = deferred_publication_enabled()
    if deferred and await _global_repair_required(cur, org_id):
        return False
    # Eager uses project heads, not financial seals. Deferred's older full-scope
    # seals can depend on another project's budget key; reseal those normally
    # before starting precise producers, as the source-import path also does.
    await cur.execute("""with latest as (
        select max(output_revision) as revision from business_project_rollup_outputs
      ) select (select revision is not null from latest)
        and not exists(select 1 from cloud_project_master project cross join latest
          left join business_project_financial_snapshot_read snapshot
            on snapshot.org_id=project.org_id and snapshot.project_id=project.project_id
              and snapshot.output_revision=latest.revision
          where project.org_id=%s and coalesce(project.is_deleted,0)=0
            and (snapshot.project_id is null or (%s and snapshot.input_proof#>>'{inputs,rules}'
              is distinct from %s))) as supported""", (org_id, deferred, _FINANCIAL_SCOPE_RULES))
    return (await cur.fetchone())["supported"] is True


async def _apply_project_budget(cur: Any, rows: list[dict[str, Any]], *, user: UserContext,
                                changed_project_ids: list[str] | None = None) -> int:
    from psycopg.types.json import Jsonb

    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.services.project_budget_workbook import build_version_payload

    # File imports are a separate write entry from typed edits. Resolve every
    # sheet before writing, lock projects in the same order as edit/history,
    # then reject a renamed/deleted/rebound hint instead of writing stale scope.
    async def resolve_budget_project(row: dict[str, Any]) -> str:
        if "validated_summary_row" not in row:
            return await _resolve_project_id(cur, row.get("project_hint"))
        selected_id = row.get("project_hint")
        if not isinstance(selected_id, str) or not selected_id or selected_id != selected_id.strip():
            raise ValueError("budget_selected_project_identity_changed")
        await cur.execute(
            "select project_id from cloud_project_master "
            "where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0",
            (ORG_ID, selected_id),
        )
        matches = list(await cur.fetchall())
        if len(matches) != 1 or matches[0]["project_id"] != selected_id:
            raise ValueError("budget_selected_project_identity_changed")
        return selected_id

    project_ids = [await resolve_budget_project(row) for row in rows]
    if len(project_ids) != len(set(project_ids)):
        raise ValueError("budget_duplicate_project_versions")
    if changed_project_ids is not None:
        from .dependency_scopes import DependencyScope, acquire_scope

        projects = tuple(sorted(set(project_ids)))
        # Acquire before master row locks; the caller already holds the same
        # organization's exclusive input gate, including shared cost-code reads.
        await acquire_scope(cur, DependencyScope(org_id=user.org_id, project_ids=projects,
                                                write_project_ids=projects, comparison_project_ids=()))
    await cur.execute('select project_id from cloud_project_master where org_id=%s '
                      'and project_id=any(%s::text[]) order by project_id collate "C" for update',
                      (ORG_ID, sorted(set(project_ids))))
    await cur.fetchall()
    for row, project_id in zip(rows, project_ids, strict=True):
        if await resolve_budget_project(row) != project_id:
            raise ValueError("project_scope_changed")

    await cur.execute(
        """
        select code, description, desc_zh, scope_en, scope_zh, level, sort_index
        from cloud_cost_code_dict
        where org_id = %s and coalesce(is_deleted, 0) = 0
        order by sort_index, code
        """,
        (ORG_ID,),
    )
    entries = [
        CostCodeEntry(
            code=_text(row["code"]),
            description=_text(row["description"]),
            desc_zh=_text(row["desc_zh"]),
            scope_en=_text(row["scope_en"]),
            scope_zh=_text(row["scope_zh"]),
            level=int(row["level"] or 3),
            sort_index=int(row["sort_index"] or 0),
        )
        for row in await cur.fetchall()
    ]
    index = CostCodeIndex(entries)
    count = 0
    now = _now()
    for row, project_id in zip(rows, project_ids, strict=True):
        if not project_id:
            continue
        version = build_version_payload(
            row,
            project_id,
            _text(row.get("project_hint")),
            index,
            imported_by=user.user_id,
            **({"validated_summary_row": row["validated_summary_row"]}
               if "validated_summary_row" in row else {}),
        )
        version_id = uuid.uuid4().hex
        version["version_id"] = version_id
        version["tab_alias"] = _text(row.get("project_hint")) or project_id
        await cur.execute(
            """
            update cloud_project_budget_versions
            set is_current = 0, updated_at = %s, revision = revision + 1
            where org_id = %s and project_id = %s and is_current = 1
            """,
            (now, ORG_ID, project_id),
        )
        await cur.execute(
            """
            insert into cloud_project_budget_versions(
                org_id, project_id, version_id, imported_at, imported_by, budget_amount,
                source_file_name, source_sheet_name, header_row_number, summary_row_index,
                summary_row_manual, original_columns_json, snapshot_json, column_label_map_json,
                recognized_json, is_current, created_at, updated_at, revision, is_deleted, deleted_at, raw_json
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s, 1, 0, null, %s)
            """,
            (
                ORG_ID,
                project_id,
                version_id,
                now,
                user.user_id,
                version.get("budget_amount"),
                _text(version.get("source_file_name")),
                _text(version.get("source_sheet_name")),
                int(version.get("header_row_number") or 1),
                int(
                    version.get("summary_row_index")
                    if version.get("summary_row_index") is not None
                    else -1
                ),
                int(bool(version.get("summary_row_manual", 0))),
                Jsonb(version.get("original_columns") or []),
                Jsonb(version.get("snapshot") or {}),
                Jsonb(version.get("column_label_map") or {}),
                Jsonb(version.get("recognized") or {}),
                now,
                now,
                Jsonb({"source": "file_import"}),
            ),
        )
        await cur.execute(
            """
            insert into cloud_project_budget_tabs(
                org_id, project_id, tab_alias, tab_order, is_deleted, deleted_at,
                created_at, updated_at, revision
            )
            values (%s, %s, %s, 0, 0, null, %s, %s, 1)
            on conflict(org_id, project_id) do update set
                tab_alias = excluded.tab_alias,
                is_deleted = 0,
                deleted_at = null,
                updated_at = excluded.updated_at,
                revision = cloud_project_budget_tabs.revision + 1
            """,
            (ORG_ID, project_id, _text(version.get("tab_alias")), now, now),
        )
        if changed_project_ids is not None:
            changed_project_ids.append(project_id)
        count += 1
    return count

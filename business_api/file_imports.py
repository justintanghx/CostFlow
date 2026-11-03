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
    source_delta: dict[str, Any] | None = None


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
    if column_mapping is not None and clean_type != "vendor_master":
        raise ValueError("column_mapping_only_supported_for_suppliers")
    return _parse_business_import(clean_type, safe_name, upload_path, column_mapping=column_mapping)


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


def _parse_business_import(import_type: str, safe_name: str, upload_path: str, *, column_mapping=None) -> ParsedImportFile:
    if import_type == "cost_code_dict":
        return _parsed(import_type, safe_name, _parse_cost_code_dict(upload_path))
    sheets = _workbook_values(upload_path)
    if import_type == "project_master":
        return _parsed(import_type, safe_name, _parse_table_rows(sheets, PROJECT_MASTER_ALIASES))
    if import_type == "vendor_master":
        from costflow.services.supplier_import_mapping import mapped_supplier_rows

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
    if import_type == "project_budget":
        return _parsed(import_type, safe_name, _parse_project_budget(upload_path, safe_name))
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
    from costflow.services.contract_ledger_import import (
        detect_contract_columns,
        detect_header_row,
        detect_parent_items_columns,
        parse_contract_rows,
        resolve_amount,
        resolve_award_category,
        resolve_vendor,
    )

    out: list[dict[str, Any]] = []
    for sheet_name, values in sheets:
        header_idx = detect_header_row(values)
        colmap = detect_contract_columns(values[header_idx] if values else [])
        if not {"scope", "vendor"}.intersection(colmap):
            continue
        parent_cols = detect_parent_items_columns(values[header_idx])
        rows = parse_contract_rows(values, header_idx, colmap, parent_cols)
        fmt = "apex_home" if {"awarded_flag", "awarded_bidder"}.issubset(colmap) else "al_homes"
        for row in rows:
            category = resolve_award_category(row, fmt)
            if category == "lost":
                continue
            out.append(
                {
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
            )
    return out


def _parse_project_budget(path: str, safe_name: str) -> list[dict[str, Any]]:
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
) -> dict[str, Any]:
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
        [] if parsed.import_type in {"project_master", "vendor_master", "cost_code_dict"} else None
    )
    audit_id = uuid.uuid4().hex
    pool = getattr(repository, "_pool", None)
    if pool is None:
        pool = AsyncPostgresPool(dsn)
        repository._pool = pool
    conn = await pool.acquire()
    async with conn:
        async with conn.cursor() as cur:
            from .dependency_scopes import lock_global_scope, lock_source_import_inputs

            if changed_master_rows is None:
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
                from .secure_file_imports import ImportConflictError

                raise ImportConflictError(
                    f"base_revision {base_revision} is stale; current revision is {current_revision}"
                )
            if parsed.import_type in {"cost_code_dict", "project_master"}:
                from .cost_code_projection_jobs import lock_cost_code_dictionary

                await lock_cost_code_dictionary(cur)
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
                    preserve_manual_source=source_binding is not None,
                    trusted_master_source=source_binding is not None,
                )
            business_changed = (changed_master_rows is None or bool(changed_master_rows)
                                or directory_result.get("source_owner_changed",False))
            if changed_master_rows is not None and business_changed:
                await lock_global_scope(cur, org_id=user.org_id)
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
            if native_project and business_changed:
                project_ids,request_scope = [],{"project_name_refresh":True}
            elif parsed.import_type == "project_master" and business_changed:
                project_ids, request_scope = await _project_master_import_job_scope(
                    cur, parsed.rows, changed_project_ids=changed_master_rows)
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
                **({"changed_types":["project_master"],"project_name_refresh":True} if native_project else {}),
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
            queued_jobs = (
                await _queue_jobs(
                    cur,
                    impact,
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    source_detail=parsed.source_detail,
                    rows_imported=rows_imported,
                    rows_skipped=parsed.rows_skipped,
                    project_ids=project_ids,
                    request_scope=request_scope,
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
                "",
                "",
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
    preserve_manual_source: bool = False,
    trusted_master_source: bool = False,
) -> int:
    if parsed.import_type == "project_master":
        return await _apply_project_master(cur, parsed.rows, changed_rows=changed_master_rows)
    if parsed.import_type == "vendor_master":
        return await _apply_vendor_master(cur, parsed.rows, changed_rows=changed_master_rows,
                                         preserve_manual_source=preserve_manual_source,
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
        return await _apply_project_budget(cur, parsed.rows, user=user)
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


async def _resolve_vendor_id(cur: Any, value: Any) -> str:
    raw = _text(value)
    if not raw:
        return ""
    await cur.execute(
        """
        select vendor_id from cloud_vendor_master
        where org_id = %s and coalesce(is_deleted, 0) = 0
          and (vendor_id = %s or vendor_number = %s or vendor_name = %s)
        limit 1
        """,
        (ORG_ID, raw, raw, raw),
    )
    row = await cur.fetchone()
    return str(row["vendor_id"] or "") if row else _normalized_id(raw)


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
        number = (existing.get("project_number") if existing else "") if bound_ids is not None else (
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
    preserve_manual_source: bool = False,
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
                preserve_manual_source,
                preserve_manual_source,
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
    from .contract_edit_history import publish_cascade_line_revisions
    from .financial_ledger_accounting import lock_accounting_mutation_scopes
    from .models import MutationDryRunRequest
    from .repository import MutationRejected

    count = 0
    now = _now()
    prepared = []
    for row in rows:
        project_id = await _resolve_project_id(cur, row.get("project_name"))
        vendor_id = await _resolve_vendor_id(cur, row.get("vendor_name"))
        basis = _json(
            {
                "project_id": project_id,
                "vendor_id": vendor_id,
                "contract_name": row.get("contract_name"),
                "amount": row.get("contract_amount"),
            }
        )
        contract_id = "contract-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]
        prepared.append((row, project_id, vendor_id, contract_id))
    await lock_accounting_mutation_scopes(cur, [MutationDryRunRequest(
        operation="upsert", entity_type="contract_ledger", entity_id=identity, client_mutation_id=f"import-lock:{identity}",
        payload={"project_id": project_id, "project_name": row.get("project_name")})
        for row, project_id, _vendor, identity in prepared], user)
    for row, project_id, _vendor, _identity in prepared:
        if await _resolve_project_id(cur, row.get("project_name")) != project_id:
            raise MutationRejected(409, "project_scope_changed", "project changed; refresh the import preview")
    for row, project_id, vendor_id, contract_id in prepared:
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
                _text(row.get("contract_name")),
                vendor_id,
                _text(row.get("vendor_name")),
                _number(row.get("contract_amount")),
                _text(row.get("signed_date")),
                _text(row.get("remark")),
                project_id,
                _text(row.get("contracting_method")),
                _text(row.get("award_status")),
                _text(row.get("preview_url")),
                _text(row.get("download_url")),
                now,
                now,
                _json(row),
            ),
        )
        await publish_cascade_line_revisions(cur, await cur.fetchall(), entity_type="contract_ledger")
        count += 1
    return count


async def _apply_project_budget(cur: Any, rows: list[dict[str, Any]], *, user: UserContext) -> int:
    from psycopg.types.json import Jsonb

    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.services.project_budget_workbook import build_version_payload

    # File imports are a separate write entry from typed edits. Resolve every
    # sheet before writing, lock projects in the same order as edit/history,
    # then reject a renamed/deleted/rebound hint instead of writing stale scope.
    project_ids = [await _resolve_project_id(cur, row.get("project_hint")) for row in rows]
    await cur.execute('select project_id from cloud_project_master where org_id=%s '
                      'and project_id=any(%s::text[]) order by project_id collate "C" for update',
                      (ORG_ID, sorted(set(project_ids))))
    await cur.fetchall()
    for row, project_id in zip(rows, project_ids, strict=True):
        if await _resolve_project_id(cur, row.get("project_hint")) != project_id:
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
        count += 1
    return count


def parse_flow_source_json(payload: bytes, *, source_binding: dict) -> ParsedImportFile:
    """Verify a complete registered API artifact before the original durable import."""
    from dataclasses import asdict

    from costflow.integrations.lark_api_capture import CaptureLimits, _TableTraversal
    from costflow.integrations.lark_api_registry import registered_sources
    from costflow.integrations.lark_candidate_projection import bind_candidate_fields
    from costflow.services.source_delta import build_source_inventory, source_content_hash

    from .api_payment_source_nightly_binding import coalesced_flow_rows, mapped_flow_artifact_rows
    from .api_source_staging import digest, encoded
    from .models import SourceDeltaCommitRequest, SourceInventoryRequest

    def reject():
        raise ValueError("api_flow_file_binding_invalid")

    if (not isinstance(payload, bytes) or not payload or len(payload) > MAX_IMPORT_FILE_BYTES
            or not isinstance(source_binding, dict)
            or set(source_binding) != {"source_id", "registration_hash", "file_hash", "capture_session_id", "capture"}
            or hashlib.sha256(payload).hexdigest() != source_binding["file_hash"]):
        reject()
    try:
        packet = json.loads(payload)
    except (ValueError, TypeError, UnicodeError):
        reject()
    if isinstance(packet, dict) and packet.get("encoding") == "source.delta.gzip.v1":
        from costflow.services.source_delta_wire import decode_source_delta
        if set(packet) != {"encoding", "payload"} or type(packet["payload"]) is not str:
            reject()
        packet = json.loads(decode_source_delta(packet["payload"]))
    if not isinstance(packet, dict) or set(packet) != {"source_id", "core", "delta"}:
        reject()
    source_id = packet["source_id"]
    source_key = {"payment": "payment_lark", "speed_lark": "speed_lark"}.get(source_id)
    core = packet["core"]
    if (source_key is None or source_binding["source_id"] != source_id or not isinstance(core, dict)
            or set(core) != {"source_id", "source_key", "mapper_version", "tables", "mapped_rows"}
            or core["source_id"] != source_id or core["source_key"] != source_key
            or type(core["tables"]) is not list or type(core["mapped_rows"]) is not list):
        reject()
    if source_id == "payment":
        from .lark_payment_mapper import MAPPER_VERSION as expected_mapper
    else:
        from .lark_speed_mapper import MAPPER_VERSION as expected_mapper
    if core["mapper_version"] != expected_mapper:
        reject()
    ids = ("payment",) if source_id == "payment" else ("speed_1", "speed_2", "speed_3")
    registrations = {row.source_id: row for row in registered_sources() if row.source_id in ids}
    binding = [{"source_id": key, "registered_sheet_id": registrations[key].sheet_id,
                "registration_hash": registrations[key].registration_hash} for key in sorted(registrations)]
    if (set(registrations) != set(ids) or source_binding["registration_hash"] != digest(binding)
            or len(core["tables"]) != len(ids)
            or [table.get("source_id") for table in core["tables"]] != list(ids)):
        reject()
    for table in core["tables"]:
        registration = registrations[table["source_id"]]
        target = registration.bitable_target()
        if (table.get("registration_hash") != registration.registration_hash
                or table.get("resolved_registration_hash") != registration.registration_hash
                or table.get("target") != asdict(target)
                or type(table.get("schema_hash")) is not str
                or len(table["schema_hash"]) != 64
                or any(char not in "0123456789abcdef" for char in table["schema_hash"])
                or table.get("field_bindings") != {
                    key: list(value) for key, value in bind_candidate_fields(
                        table["source_id"], table["selected_schema"]).items()}):
            reject()
        traversal = _TableTraversal(target, CaptureLimits(max_bytes=MAX_IMPORT_FILE_BYTES), lambda: False)
        for page in table.get("pages", ()):
            params = traversal.request()
            if page.get("request_cursor") != params.get("page_token"):
                reject()
            traversal.accept(page["envelope"], lambda record: None)
            if asdict(traversal.pages[-1]) != page["receipt"]:
                reject()
        complete = traversal.result()
        if any(getattr(complete, key) != table.get(key) for key in (
                "unique_count", "duplicate_count", "provider_total", "semantic_hash")):
            reject()
    if mapped_flow_artifact_rows(source_id, core["tables"]) != core["mapped_rows"]:
        reject()
    delta = SourceDeltaCommitRequest.model_validate(packet["delta"])
    artifact = encoded(core)
    if (len(artifact) > MAX_IMPORT_FILE_BYTES or delta.source_key != source_key
            or delta.capture is None or delta.lark_import_intent is not None
            or delta.preview_only or not delta.preview_hash or delta.import_mode != "incremental"
            or delta.removed_record_keys or delta.capture.model_dump(mode="json") != source_binding["capture"]
            or delta.capture.artifact_sha256 != hashlib.sha256(artifact).hexdigest()
            or delta.capture.artifact_bytes != len(artifact)
            or delta.actor_session_id != source_binding["capture_session_id"]):
        reject()
    complete_rows = coalesced_flow_rows(source_id, core["mapped_rows"])
    inventory = build_source_inventory(complete_rows, source_key=source_key,
                                      base_revision=delta.base_revision, import_mode="incremental")
    inventory["capture"] = delta.capture.model_dump(mode="json")
    if SourceInventoryRequest.model_validate(inventory) != delta.inventory:
        reject()
    by_key = {row["record_key"]: row for row in complete_rows}
    if len({row.get("record_key") for row in delta.rows}) != len(delta.rows):
        reject()
    for row in delta.rows:
        original = by_key.get(row.get("record_key"))
        if original is None or source_content_hash(row, source_key) != source_content_hash(original, source_key):
            reject()
    metadata = delta.model_dump(mode="json", exclude={"rows"})
    parsed = ParsedImportFile(import_type="source_" + source_key, entity_type="source_rows",
        source_kind="source_rows", source_key=source_key, source_detail=delta.source_detail,
        rows=delta.rows, source_delta=metadata)
    if len(encoded(asdict(parsed))) > MAX_IMPORT_FILE_BYTES:
        raise ValueError("api_flow_parsed_input_byte_bound")
    return parsed

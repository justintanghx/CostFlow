"""Prepare source artifacts for cloud import.

``legacy_lark_ramp_transformer`` owns only source workbook analysis. This module
owns artifact normalization and row mapping. Desktop imports must upload the raw
artifact to business_api; this module no longer replaces local source rows.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import posixpath
import re
import shutil
import tempfile
import time
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import zip_longest
from typing import Any
from xml.etree import ElementTree

from openpyxl import Workbook, load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK
from costflow.db import Database, open_db
from costflow.paths import db_path
from costflow.services.currency import (
    CurrencyAuthorityError,
    lark_flow_currency_evidence,
)
from costflow.text_utils import parse_int

from . import legacy_lark_ramp_transformer
from .payment_details import select_payment_details
from .ramp_canonical import (
    RAMP_IDENTITY_VERSION,
    RAMP_TRANSFORMER_HEADERS,
    RampParseReport,
    parse_ramp_artifact,
)

# R1 重导取数正确性·缺口A: 无单号流程改金额/详情致指纹身份变时, 重导自动迁移用户手改(默认开, 可整体关)。
_IDENTITY_MIGRATE = os.environ.get("COSTFLOW_REIMPORT_IDENTITY_MIGRATE", "1") != "0"
# R2 重导取数正确性·缺口B: 身份不变的流程源改 ∩ 用户改过 → 写 conflict_log 待复核(默认开, 可整体关)。
_CONFLICT_DIAGNOSE = os.environ.get("COSTFLOW_REIMPORT_CONFLICT_DIAGNOSE", "1") != "0"

TOTAL_SHEET_NAME = "Lark&Ramp_total"
LEGACY_TOTAL_HEADERS = [
    "流程编号/时间",
    "流程状态",
    "流程描述PROJECT",
    "流程是否有附件",
    "流程附件URL",
    "流程附件数量",
    "流程描述Reason for payment",
    "流程描述Details",
    "流程描述COST CODE",
    "流程付款人",
    "流程收款人",
    "流程金额",
    "流程拆分金额",
    "VBA代码识别D门牌号",
    "VBA代码识别FG门牌号",
    "流程VBA分析项目地址",
]

LEGACY_TOTAL_TO_FLOW = {
    "流程编号/时间": "request_no",
    "流程状态": "status",
    "流程描述PROJECT": "desc_project",
    "流程是否有附件": "has_attachment",
    "流程附件URL": "url",
    "流程附件数量": "attachment_count",
    "流程描述Reason for payment": "desc_reason",
    "流程描述Details": "desc_details",
    "流程描述COST CODE": "desc_cost_code",
    "流程付款人": "payer",
    "流程收款人": "payee",
    "流程金额": "amount",
    "流程拆分金额": "flow_split_amount",
    "VBA代码识别D门牌号": "d_door_numbers",
    "VBA代码识别FG门牌号": "fg_door_numbers",
    "流程VBA分析项目地址": "desc_project_addr",
}

FLOW_TRANSACTION_COLUMNS = (
    "record_key",
    "source_key",
    "flow_type",
    "request_no",
    "status",
    "desc_project",
    "has_attachment",
    "url",
    "attachment_count",
    "desc_reason",
    "desc_details",
    "desc_cost_code",
    "sw_cost_code",
    "payer",
    "payee",
    "amount",
    "flow_split_amount",
    "sw_split_amount",
    "d_door_numbers",
    "fg_door_numbers",
    "desc_project_addr",
    "sw_project_addr",
    "split_row_type",
    "split_basis",
    "remark",
    "source_artifact_path",
    "source_sheet",
    "source_row",
    "source_record_id",
    "imported_at",
    "updated_at",
    "raw_json",
)

SOURCE_TO_EXPECTED_SHEETS = {
    SOURCE_SPEED_LARK: (
        "Construction Cost Request",
        "Construction Cost Request（1）",
        "Construction Cost Request（1）（2）",
    ),
    SOURCE_PAYMENT_LARK: ("Payment Request 2026",),
    SOURCE_RAMP: ("Ramp",),
}


# owner 2026-06-08: 单笔流程金额超此阈值视为"疑似异常"(如门牌号/邮编被误拼进金额, 例
# 23169402526500 = 2316+94025+26500)。冻结转换器不能改 → 在此非冻结适配层只**告警复核**,
# 绝不自动改值。真实库 29386 行里仅 2 行超 1000 万, 故阈值取得很保守也无误报。
SUSPICIOUS_AMOUNT_THRESHOLD = 50_000_000.0


def find_suspicious_amounts(rows) -> list[dict]:
    """扫描转换后的流程行, 找出「流程金额」异常巨大(疑似拼接)的行。只标记复核, 不改值。
    返回 ``[{request_no, amount, reason}]``。"""
    out: list[dict] = []
    for row in rows or []:
        raw = str(row.get("amount") or "").strip()
        if not raw:
            continue
        try:
            val = float(raw.replace(",", ""))
        except (TypeError, ValueError):
            continue
        if abs(val) > SUSPICIOUS_AMOUNT_THRESHOLD:
            out.append(
                {
                    "request_no": str(row.get("request_no") or ""),
                    "amount": raw,
                    "reason": str(row.get("desc_reason") or "").strip()[:60],
                }
            )
    return out


@dataclass
class SourceIngestionReport:
    source_key: str
    artifact_path: str
    rows_imported: int = 0
    new_count: int = 0  # R13: 相比导入前该源新增的条数(record_key 差集)
    affected_projects: list = field(default_factory=list)  # R13: 新增条目涉及的项目(大概内容)
    errors: list[str] = field(default_factory=list)
    suspicious_amounts: list = field(default_factory=list)
    identity_migrated: int = 0  # R1: 自动迁移手改的"消失旧流程→新出现同一笔"对数
    identity_reviews: int = 0  # R1: 中等把握、转人工复核的对数
    conflicts_logged: int = 0  # R2: 源改∩手改 写入 conflict_log 的待复核流程数
    source_rows_queued: int = 0
    warnings: list[str] = field(default_factory=list)  # 非致命提示(不影响 ok)

    @property
    def ok(self) -> bool:
        return not self.errors


def ingest_source_artifact(
    source_key: str,
    artifact_path: str,
    db: Database,
    *,
    import_adapter: Any | None = None,
    source_detail: str = "",
) -> SourceIngestionReport:
    report = SourceIngestionReport(source_key=source_key, artifact_path=artifact_path)
    try:
        if import_adapter is None:
            raise RuntimeError("source artifact import requires business_api file upload")
        if not hasattr(import_adapter, "import_file"):
            raise RuntimeError("source import adapter must upload the raw file to business_api")
        response = import_adapter.import_file(
            source_key=source_key,
            file_path=artifact_path,
            source_detail=str(source_detail or artifact_path),
        )
        try:
            from costflow.services.split_cache import invalidate_source_split_cache

            invalidate_source_split_cache(db)
        except Exception:
            pass
        report.rows_imported = int(response.get("rows_imported") or 0)
    except Exception as e:
        report.errors.append(str(e))
    return report


def ingest_source_artifact_for_root(
    source_key: str,
    artifact_path: str,
    root: str,
    *,
    import_adapter: Any | None = None,
    source_detail: str = "",
) -> SourceIngestionReport:
    return ingest_source_artifact(
        source_key,
        artifact_path,
        open_db(db_path(root)),
        import_adapter=import_adapter,
        source_detail=source_detail,
    )


def transform_artifact_to_flow_rows(
    source_key: str,
    artifact_path: str,
    *,
    form_key: str = "",
) -> list[dict[str, object]]:
    if source_key == SOURCE_RAMP:
        rows, _report = transform_ramp_artifact_to_flow_rows(
            artifact_path,
            form_key=form_key,
        )
        return rows
    with tempfile.TemporaryDirectory(prefix="costflow_ingest_") as tmp:
        if source_key == SOURCE_SPEED_LARK and os.path.splitext(artifact_path)[
            1
        ].lower() in {".xlsx", ".xlsm"}:
            compatible_extra_sheets = validate_speed_lark_workbook(artifact_path)
            raw_rows, attachment_map = analyze_speed_lark_workbook_streaming(
                artifact_path,
                compatible_extra_sheets=compatible_extra_sheets,
            )
            return flow_rows_from_legacy_analysis(
                raw_rows,
                source_key,
                artifact_path,
                attachment_map_override=attachment_map,
            )
        analysis_path = prepare_analysis_input_path(source_key, artifact_path, tmp)
        recovered_payment_rows: dict[str, tuple[int, str]] = {}
        if source_key == SOURCE_PAYMENT_LARK:
            analysis_path, recovered_payment_rows = _payment_analysis_with_blank_requests(
                analysis_path,
                tmp,
            )
        raw_rows = legacy_lark_ramp_transformer.analyze_workbook(analysis_path)
        if source_key == SOURCE_PAYMENT_LARK:
            _attach_payment_source_times(raw_rows, analysis_path)
        for raw in raw_rows:
            recovered = recovered_payment_rows.get(clean_cell(raw.get("流程编号/时间")))
            if recovered is None:
                continue
            source_row, flow_type = recovered
            raw["流程编号/时间"] = ""
            raw["__payment_flow_type"] = flow_type
            raw["__source_row"] = source_row
            raw["__source_sheet"] = SOURCE_TO_EXPECTED_SHEETS[SOURCE_PAYMENT_LARK][0]
        return flow_rows_from_legacy_analysis(raw_rows, source_key, artifact_path,
            attachment_map_override={} if source_key == SOURCE_PAYMENT_LARK else None)


def transform_ramp_artifact_to_flow_rows(
    artifact_path: str,
    *,
    form_key: str,
) -> tuple[list[dict[str, object]], RampParseReport]:
    """Normalize every Ramp table independently, then run frozen recognition."""

    with tempfile.TemporaryDirectory(prefix="costflow_ramp_ingest_") as tmp:
        canonical_rows, report = parse_ramp_artifact(
            artifact_path,
            extract_dir=tmp,
            form_key=form_key,
        )
        provisional_counts: dict[tuple[str, str], int] = {}
        for canonical_row in canonical_rows:
            identity_group = (
                canonical_row.transaction_parent_hash,
                canonical_row.canonical_fingerprint,
            )
            provisional_counts[identity_group] = (
                provisional_counts.get(identity_group, 0) + 1
            )
            canonical_row.provisional_occurrence_ordinal = provisional_counts[
                identity_group
            ]
        analysis_path = os.path.join(tmp, "canonical_ramp.xlsx")
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Ramp"
        worksheet.append(list(RAMP_TRANSFORMER_HEADERS))
        for canonical_row in canonical_rows:
            worksheet.append(canonical_row.transformer_values())
        workbook.save(analysis_path)
        workbook.close()

        raw_rows = legacy_lark_ramp_transformer.analyze_workbook(analysis_path)
        if len(raw_rows) != len(canonical_rows):
            raise RuntimeError(
                "Ramp canonical rows and frozen transformer output differ: "
                f"canonical={len(canonical_rows)} transformed={len(raw_rows)}"
            )
        rows = flow_rows_from_legacy_analysis(raw_rows, SOURCE_RAMP, artifact_path)
        if len(rows) != len(canonical_rows):
            raise RuntimeError(
                "Ramp canonical rows and mapped flow rows differ: "
                f"canonical={len(canonical_rows)} mapped={len(rows)}"
            )
        for row, canonical_row in zip(rows, canonical_rows, strict=True):
            row["record_key"] = canonical_row.provisional_record_key
            row["record_key_provisional"] = True
            row["identity_authority"] = "parser_provisional"
            row["source_record_id"] = canonical_row.transaction_id
            row["source_sheet"] = canonical_row.sheet_name
            row["source_row"] = canonical_row.logical_row + 1
            row["source_content_hash"] = canonical_row.canonical_content_hash
            row["canonical_content_hash"] = canonical_row.canonical_content_hash
            row["raw_row_hash"] = canonical_row.raw_row_hash
            row["transaction_parent_hash"] = canonical_row.transaction_parent_hash
            row["canonical_fingerprint"] = canonical_row.canonical_fingerprint
            row["line_fingerprint"] = canonical_row.canonical_fingerprint
            row["identity_version"] = RAMP_IDENTITY_VERSION
            row["form_key"] = canonical_row.form_key
            row["canonical_fields"] = dict(canonical_row.canonical)
            row["occurrence_ordinal"] = 0
            row["provisional_occurrence_ordinal"] = (
                canonical_row.provisional_occurrence_ordinal
            )
            row["raw_json"] = json.dumps(
                canonical_row.provenance_payload(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        return rows, report


def prepare_analysis_input_path(
    source_key: str,
    artifact_path: str,
    temp_dir: str,
) -> str:
    ext = os.path.splitext(artifact_path)[1].lower()

    if source_key == SOURCE_SPEED_LARK:
        validate_speed_lark_workbook(artifact_path)

    if source_key == SOURCE_RAMP:
        ramp_path = normalize_ramp_artifact(artifact_path, temp_dir)
        if is_direct_excel_source(ramp_path, SOURCE_TO_EXPECTED_SHEETS[source_key]):
            return ramp_path
        staging_path = os.path.join(temp_dir, "normalized_source.xlsx")
        write_single_sheet_workbook(ramp_path, staging_path, "Ramp")
        return staging_path

    if ext in {".xlsx", ".xlsm"} and is_direct_excel_source(
        artifact_path, SOURCE_TO_EXPECTED_SHEETS.get(source_key, ())
    ):
        return artifact_path

    staging_path = os.path.join(temp_dir, "normalized_source.xlsx")
    if ext == ".csv":
        sheet_name = SOURCE_TO_EXPECTED_SHEETS[source_key][0]
        write_single_sheet_workbook(artifact_path, staging_path, sheet_name)
        return staging_path

    copy_selected_sheets(
        artifact_path,
        staging_path,
        SOURCE_TO_EXPECTED_SHEETS.get(source_key, ()),
    )
    return staging_path


def is_direct_excel_source(path: str, expected_sheets: Iterable[str]) -> bool:
    if os.path.splitext(path)[1].lower() not in {".xlsx", ".xlsm"}:
        return False
    try:
        wb = load_workbook(path, read_only=True, data_only=False)
        try:
            return any(sheet_name in wb.sheetnames for sheet_name in expected_sheets)
        finally:
            wb.close()
    except Exception:
        return False


def validate_speed_lark_workbook(path: str) -> dict[str, str]:
    if os.path.splitext(path)[1].lower() not in {".xlsx", ".xlsm"}:
        return {}
    expected = SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]
    try:
        wb = load_workbook(path, read_only=True, data_only=False)
        try:
            missing = [sheet_name for sheet_name in expected if sheet_name not in wb.sheetnames]
            if missing:
                raise RuntimeError(
                    "Speed Lark 导出工作簿缺少预期工作表: "
                    f"{', '.join(missing)}。请在飞书下载设置的“下载的数据范围”下拉框中"
                    "选择“全部数据表”后重新下载。"
                    f" 实际工作表: {', '.join(wb.sheetnames)}"
                )

            manifests = {
                sheet_name: speed_lark_sheet_manifest(wb[sheet_name])
                for sheet_name in wb.sheetnames
            }
            nonempty_fingerprints: dict[str, str] = {}
            for sheet_name, manifest in manifests.items():
                fingerprint = manifest["data_fingerprint"]
                if not fingerprint:
                    continue
                duplicate_of = nonempty_fingerprints.get(fingerprint)
                if duplicate_of is not None:
                    raise RuntimeError(
                        "Speed Lark 导出工作簿包含内容完全重复的工作表: "
                        f"{duplicate_of}, {sheet_name}。请确认下载范围为“全部数据表”，"
                        "且不是把同一张表重复导出。"
                    )
                nonempty_fingerprints[fingerprint] = sheet_name

            header_to_canonical: dict[tuple[str, ...], list[str]] = {}
            for sheet_name in expected:
                header_to_canonical.setdefault(manifests[sheet_name]["headers"], []).append(
                    sheet_name
                )

            compatible_extra_sheets: dict[str, str] = {}
            for sheet_name in wb.sheetnames:
                if sheet_name in expected:
                    continue
                candidates = header_to_canonical.get(manifests[sheet_name]["headers"], [])
                if len(candidates) != 1:
                    raise RuntimeError(
                        "Speed Lark 导出工作簿包含无法安全识别的新工作表: "
                        f"{sheet_name}。原始文件已保留，但该表结构不能映射到现有三类"
                        " Construction Cost Request，已停止导入以避免静默丢数。"
                    )
                compatible_extra_sheets[sheet_name] = candidates[0]
            return compatible_extra_sheets
        finally:
            wb.close()
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"无法校验 Speed Lark 工作簿: {e}") from e


def speed_lark_sheet_manifest(worksheet) -> dict[str, object]:
    try:
        worksheet.reset_dimensions()
    except AttributeError:
        pass
    rows = worksheet.iter_rows(values_only=True)
    header_values = next(rows, ())
    headers = tuple(clean_cell(value).casefold() for value in header_values)
    while headers and not headers[-1]:
        headers = headers[:-1]

    row_hashes: list[str] = []
    for values in rows:
        cleaned = tuple(clean_cell(value) for value in values)
        while cleaned and not cleaned[-1]:
            cleaned = cleaned[:-1]
        if not any(cleaned):
            continue
        payload = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
        row_hashes.append(hashlib.sha256(payload.encode("utf-8")).hexdigest())

    data_fingerprint = ""
    if row_hashes:
        digest = hashlib.sha256()
        for row_hash in sorted(row_hashes):
            digest.update(row_hash.encode("ascii"))
            digest.update(b"\n")
        data_fingerprint = digest.hexdigest()
    return {
        "headers": headers,
        "data_fingerprint": data_fingerprint,
        "data_row_count": len(row_hashes),
    }


def analyze_speed_lark_workbook_streaming(
    path: str,
    *,
    compatible_extra_sheets: dict[str, str],
) -> tuple[list[dict[str, object]], dict[str, dict[str, str]]]:
    """Run the frozen Speed recognition rules without full-workbook loads.

    The frozen transformer opens a workbook twice in normal mode.  A real Lark
    "all tables" export has millions of cells, although recognition reads only
    a small fixed set of columns.  This adapter applies the same frozen helpers
    to read-only row streams and collects attachment evidence in the same pass.
    """

    analysis_sheets = [
        (sheet_name, sheet_name)
        for sheet_name in SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]
    ]
    analysis_sheets.extend(compatible_extra_sheets.items())
    hyperlink_targets = _xlsx_hyperlink_targets(path)
    wb_values = load_workbook(path, read_only=True, data_only=True)
    wb_formulas = load_workbook(path, read_only=True, data_only=False)
    raw_rows: list[dict[str, object]] = []
    attachments: dict[str, dict[str, str]] = {}
    pending_references: list[tuple[str, object, dict]] = []
    try:
        for source_sheet_name, canonical_sheet_name in analysis_sheets:
            ws_values = wb_values[source_sheet_name]
            ws_formulas = wb_formulas[source_sheet_name]
            for worksheet in (ws_values, ws_formulas):
                try:
                    worksheet.reset_dimensions()
                except AttributeError:
                    pass
            value_rows = ws_values.iter_rows(values_only=True)
            formula_rows = ws_formulas.iter_rows(values_only=True)
            headers = tuple(next(value_rows, ()))
            next(formula_rows, ())
            columns = _speed_header_columns(headers)
            time_columns = _lark_time_columns(headers)
            attachment_columns = _attachment_candidate_indexes(
                [clean_cell(value).casefold() for value in headers],
                len(headers),
            )
            for row_number, (values, formulas) in enumerate(
                zip_longest(value_rows, formula_rows, fillvalue=()),
                start=2,
            ):
                if not any(clean_cell(value) for value in values) and not any(
                    clean_cell(value) for value in formulas
                ):
                    continue
                raw_rows.append(
                    _speed_transform_stream_row(
                        values,
                        formulas,
                        canonical_sheet_name=canonical_sheet_name,
                        source_sheet_name=source_sheet_name,
                        row_number=row_number,
                        columns=columns,
                        hyperlink_targets=hyperlink_targets,
                    )
                )
                if time_columns:
                    raw_rows[-1]["__lark_source_times"] = _lark_source_times(values, time_columns)
                request_no = clean_cell(_stream_value(values, 1))
                raw_rows[-1]["__lark_row_attachment"] = {}
                for zero_based_column in attachment_columns:
                    column = zero_based_column + 1
                    formula_value = _stream_value(formulas, column)
                    data_value = _stream_value(values, column)
                    coordinate = f"{get_column_letter(column)}{row_number}"
                    found = _attachment_from_stream_values(
                        formula_value,
                        data_value,
                        hyperlink_targets.get((source_sheet_name, coordinate), ""),
                    )
                    _merge_attachment(attachments, request_no, found)
                    _merge_attachment(raw_rows[-1], "__lark_row_attachment", found)
                    if _CELL_REF_RE.search(clean_cell(formula_value)):
                        pending_references.append((request_no, formula_value, raw_rows[-1]))
    finally:
        wb_values.close()
        wb_formulas.close()

    # Validate after closing read-only workbook iterators. A rejection raised
    # while an iterator is live leaves the uploaded XLSX locked on Windows.
    for raw in raw_rows:
        if not lark_flow_currency_evidence(raw.get("currency"))["financial_supported"]:
            raise CurrencyAuthorityError("unsupported_lark_flow_currency_shape")

    if pending_references:
        referenced_cells = _load_referenced_attachment_cells(
            path,
            formulas=(formula for _request_no, formula, _raw in pending_references),
            hyperlink_targets=hyperlink_targets,
        )
        for request_no, formula_value, raw in pending_references:
            resolved = _resolve_referenced_attachment(
                formula_value,
                referenced_cells=referenced_cells,
                hyperlink_targets=hyperlink_targets,
            )
            _merge_attachment(attachments, request_no, resolved)
            _merge_attachment(raw, "__lark_row_attachment", resolved)
    # Unique requests retain the frozen streaming representation. Repeated
    # versions must not backfill one another's absent attachment fields.
    counts = {}
    for raw in raw_rows:
        number = clean_cell(raw.get("流程编号/时间"))
        counts[number] = counts.get(number, 0) + 1
    for raw in raw_rows:
        if counts[clean_cell(raw.get("流程编号/时间"))] == 1:
            raw.pop("__lark_row_attachment", None)
    return raw_rows, attachments


def _lark_time_columns(headers):
    aliases = {
        "submitted_at": {"submitted at", "提交时间", "发起时间"},
        "completed_at": {"completed at", "完成时间"},
        "updated_at": {"updated at", "last updated at", "last modified at", "更新时间", "最后更新时间"},
    }
    result = {}
    for time_field, names in aliases.items():
        indexes = [i + 1 for i, value in enumerate(headers) if clean_cell(value).casefold() in names]
        if len(indexes) > 1:
            raise ValueError(f"Lark source has ambiguous {time_field} columns")
        if indexes:
            result[time_field] = indexes[0]
    return result


def _lark_source_times(values, columns):
    return {field: value.isoformat() if isinstance(value, datetime) else clean_cell(value)
            for field, column in columns.items() if (value := _stream_value(values, column)) is not None}


def _attach_payment_source_times(raw_rows, path):
    """Bind metadata to the exact frozen transformer's input sequence, with identity checks."""
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = wb[SOURCE_TO_EXPECTED_SHEETS[SOURCE_PAYMENT_LARK][0]]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(values_only=True)
        headers = next(rows, ())
        columns = _lark_time_columns(headers)
        level_column = next((i + 1 for i, value in enumerate(headers) if clean_cell(value).casefold() == "level"), None)
        attachments = load_lark_attachment_map(SOURCE_PAYMENT_LARK, path, by_source_row=True)
        originals = [(position, values) for position, values in enumerate(rows, 2)
                     if clean_cell(_stream_value(values, 1))]
        if len(originals) != len(raw_rows):
            raise ValueError("Payment source metadata does not match transformed rows")
        for raw, (position, values) in zip(raw_rows, originals, strict=True):
            if clean_cell(raw.get("流程编号/时间")) != clean_cell(_stream_value(values, 1)):
                raise ValueError("Payment source metadata identity mismatch")
            raw["__lark_source_times"] = _lark_source_times(values, columns)
            raw["__source_row"], raw["__source_sheet"] = position, sheet.title
            raw["__lark_row_attachment"] = attachments.get((sheet.title, position), {})
            source_fields = {}
            for index, header in enumerate(headers, 1):
                value = _stream_value(values, index)
                name = clean_cell(header)
                if name in source_fields and name.casefold().startswith("payment details"):
                    raise ValueError("payment_detail_header_ambiguous")
                source_fields[name] = value
            if "Payee Name" in source_fields:
                payee_header = next(
                    key for key, field in LEGACY_TOTAL_TO_FLOW.items() if field == "payee"
                )
                raw[payee_header] = clean_cell(source_fields["Payee Name"])
            level = clean_cell(_stream_value(values, level_column))
            selection = select_payment_details(level, source_fields)
            if selection.observed_groups:
                selected = selection.fields
                raw["流程描述PROJECT"] = selected.get("project", "")
                raw["流程描述Reason for payment"] = selected.get("reason for payment", "")
                raw["流程拆分金额"] = selected.get("amount", "")
                raw["流程描述COST CODE"] = selection.cost_code
                project = clean_cell(raw["流程描述PROJECT"])
                door = legacy_lark_ramp_transformer.get_door_address(project)
                fallback = legacy_lark_ramp_transformer.get_door(raw["流程描述Reason for payment"]) if not door else ""
                raw["VBA代码识别D门牌号"] = door
                raw["VBA代码识别FG门牌号"] = fallback
                raw["流程VBA分析项目地址"] = door or fallback
                raw["__payment_detail_selection"] = {
                    "group": selection.group, "observed_groups": selection.observed_groups
                }
            if level_column is not None:
                raw["__lark_source_level"] = level
                raw["__payment_flow_type"] = PAYMENT_LEVEL_TO_FLOW_TYPE.get(level.casefold(), "Payment Lark")
    finally:
        wb.close()


def _payment_analysis_with_blank_requests(
    path: str,
    temp_dir: str,
) -> tuple[str, dict[str, tuple[int, str]]]:
    """Give nonblank blank-request Payment rows temporary identities for analysis."""

    sheet_name = SOURCE_TO_EXPECTED_SHEETS[SOURCE_PAYMENT_LARK][0]
    wb_values = load_workbook(path, read_only=True, data_only=True)
    wb_recovery = load_workbook(path, data_only=False)
    recovered: dict[str, tuple[int, str]] = {}
    try:
        if sheet_name not in wb_values.sheetnames or sheet_name not in wb_recovery.sheetnames:
            return path, recovered
        ws_values = wb_values[sheet_name]
        ws_recovery = wb_recovery[sheet_name]
        try:
            ws_values.reset_dimensions()
        except AttributeError:
            pass
        value_rows = ws_values.iter_rows(values_only=True)
        formula_rows = ws_recovery.iter_rows(values_only=False)
        next(value_rows, ())
        header_cells = tuple(next(formula_rows, ()))
        level_column = next(
            (
                index
                for index, cell in enumerate(header_cells, start=1)
                if clean_cell(cell.value).casefold() == "level"
            ),
            None,
        )
        recovery_token = hashlib.sha1(f"{path}|{time.time_ns()}".encode()).hexdigest()[:16]
        for row_number, (values, cells) in enumerate(
            zip_longest(value_rows, formula_rows, fillvalue=()),
            start=2,
        ):
            formulas = tuple(cell.value for cell in cells)
            if not any(clean_cell(value) for value in values) and not any(
                clean_cell(value) for value in formulas
            ):
                continue
            if clean_cell(_stream_value(values, 1)):
                continue
            sentinel = f"__costflow_blank_request_{recovery_token}_{row_number}__"
            level = clean_cell(
                _stream_value(values, level_column)
                or _stream_value(formulas, level_column)
            )
            recovered[sentinel] = (
                row_number,
                PAYMENT_LEVEL_TO_FLOW_TYPE.get(level.casefold(), ""),
            )
            ws_recovery.cell(row=row_number, column=1).value = sentinel
        if recovered:
            recovery_path = os.path.join(temp_dir, "payment_blank_request_recovery.xlsx")
            wb_recovery.save(recovery_path)
            return recovery_path, recovered
        return path, recovered
    finally:
        wb_values.close()
        wb_recovery.close()


def _speed_header_columns(headers: tuple[object, ...]) -> dict[str, int | None]:
    normalized = [clean_cell(value) for value in headers]

    def exact(name: str) -> int | None:
        for index, value in enumerate(normalized, start=1):
            if value == name:
                return index
        return None

    return {
        "payment_company": exact("Payment Company"),
        "cost_code_detail": exact("Cost Code Detail"),
        "cost_code_level_3": exact("Cost Code Level 3"),
        "cost_code_level_2": exact("Cost Code Level 2"),
        "cost_code_level_1": exact("Cost Code Level 1"),
        "hard_cost_code": exact("Payment Details-Hard Cost Cost Code"),
        "payment_cost_code_level_3": exact("Payment Details-Cost Code Level 3"),
        "payment_cost_code_level_2": exact("Payment Details-Cost Code Level 2"),
        "payment_cost_code_level_1": exact("Payment Details-Cost Code Level 1"),
        "payment_amount": exact("Payment Details-Amount"),
        "currency": exact("Currency"),
        "payee_full": exact("Payee's full name (who will receive the payment)"),
        "payee_short": exact("Payee's full name"),
    }


def _stream_value(row: tuple[object, ...], column: int | None) -> object:
    if column is None or column < 1 or column > len(row):
        return ""
    value = row[column - 1]
    return "" if value is None else value


def _first_nonempty(row: tuple[object, ...], *columns: int | None) -> object:
    for column in columns:
        value = _stream_value(row, column)
        if value not in ("", 0):
            return value
    return ""


def _first_money(row: tuple[object, ...], *columns: int | None) -> object:
    """Prefer a nonzero alias, but retain an explicitly entered zero."""
    saw_zero = False
    for column in columns:
        if column is None:
            continue
        value = _stream_value(row, column)
        if value == 0 and not isinstance(value, bool):
            saw_zero = True
        elif value != "":
            return value
    return 0 if saw_zero else ""


def _first_valid_code(row: tuple[object, ...], *columns: int | None) -> object:
    for column in columns:
        value = _stream_value(row, column)
        if str(value).strip().upper() not in ("", "N/A", "NA"):
            return value
    return ""


def _speed_transform_stream_row(
    values: tuple[object, ...],
    formulas: tuple[object, ...],
    *,
    canonical_sheet_name: str,
    source_sheet_name: str,
    row_number: int,
    columns: dict[str, int | None],
    hyperlink_targets: dict[tuple[str, str], str],
) -> dict[str, object]:
    def url(column: int) -> str:
        coordinate = f"{get_column_letter(column)}{row_number}"
        target = hyperlink_targets.get((source_sheet_name, coordinate), "")
        return _clean_external_hyperlink(target) or _extract_attachment_url_from_formula(
            _stream_value(formulas, column)
        )

    request_no = _stream_value(values, 1)
    status = _stream_value(values, 2)
    payment_company = _stream_value(values, columns["payment_company"])
    currency = _stream_value(values, columns["currency"])
    if canonical_sheet_name == "Construction Cost Request":
        project = _first_nonempty(values, 12, 52)  # L, AZ
        primary_attachment_url = url(27)  # AA
        fallback_attachment_url = url(26)  # Z
        attachment_url = primary_attachment_url or fallback_attachment_url
        attachment_count = _stream_value(
            values,
            27 if primary_attachment_url or not fallback_attachment_url else 26,
        )
        reason = _stream_value(values, 11)  # K
        details = str(_stream_value(values, 23)).strip()  # W
        if details.casefold() in ("", "n/a", "na"):
            details = _stream_value(values, 49)  # AW
        details = "" if details == 0 else details
        cost_code = ""
        amount = _first_money(values, 50, 20)  # AX, T
        split_amount = _first_money(values, 14, 51)  # N, AY
        split_basis = ""
    elif canonical_sheet_name == "Construction Cost Request（1）":
        project = _first_nonempty(values, 12, 39)  # L, AM
        primary_attachment_url = url(38)  # AL
        fallback_attachment_url = url(37)  # AK
        attachment_url = primary_attachment_url or fallback_attachment_url
        attachment_count = _stream_value(
            values,
            38 if primary_attachment_url or not fallback_attachment_url else 37,
        )
        reason = _stream_value(values, 11)  # K
        details = str(_stream_value(values, 34)).strip()  # AH
        if details.casefold() in ("", "n/a", "na"):
            details = _stream_value(values, 48)  # AV
        details = "" if details == 0 else details
        cost_code = _first_valid_code(
            values,
            columns["cost_code_detail"],
            columns["cost_code_level_3"],
            columns["cost_code_level_2"],
            columns["cost_code_level_1"],
        )
        amount = _first_money(values, 23, 120)  # W, DP
        split_amount = _first_money(values, 16, 40)  # P, AN
        split_basis = ""
    else:
        project = _first_nonempty(values, 60, 63, 12, 48)  # BH, BK, L, AV
        primary_attachment_url = url(42)  # AP
        fallback_attachment_url = url(41)  # AO
        attachment_url = primary_attachment_url or fallback_attachment_url
        attachment_count = _stream_value(
            values,
            42 if primary_attachment_url or not fallback_attachment_url else 41,
        )
        reason = _first_nonempty(values, 11, 65)  # K, BM
        details = _stream_value(values, 37)  # AK
        details = "" if details == 0 else details
        cost_code = _first_valid_code(
            values,
            columns["hard_cost_code"],
            columns["cost_code_level_3"],
            columns["cost_code_level_2"],
            columns["cost_code_level_1"],
            columns["payment_cost_code_level_3"],
            columns["payment_cost_code_level_2"],
            columns["payment_cost_code_level_1"],
        )
        amount = _first_money(values, 26, 94, 78)  # Z, CP, BZ
        split_amount = _first_money(values, 19, 49, 71)  # S, AW, BS
        split_basis = _stream_value(values, columns["payment_amount"])

    has_attachment = "有" if attachment_url else "无"
    recognized_address = legacy_lark_ramp_transformer.get_door_address(project)
    fallback_address = (
        legacy_lark_ramp_transformer.get_door(f"{reason} | {details}")
        if recognized_address == ""
        else ""
    )
    project_address = ""
    if recognized_address or fallback_address:
        project_address = (
            fallback_address
            if not recognized_address
            else recognized_address
            if not fallback_address
            else f"{recognized_address} | {fallback_address}"
        )
    row_data = [
        request_no,
        status,
        project,
        has_attachment,
        attachment_url,
        attachment_count,
        reason,
        details,
        cost_code,
        payment_company,
        amount,
        split_amount,
        split_basis,
        recognized_address,
        fallback_address,
        project_address,
    ]
    result = dict(zip(LEGACY_TOTAL_HEADERS, row_data, strict=True))
    if canonical_sheet_name == SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK][1]:
        # Historical Speed 2 exports use the fixed payee position above. Two
        # live rows only populate the short named field. Preserve a nonblank
        # fixed-column value, then apply the same aliases as the API mapper.
        payee_header = next(header for header, field in LEGACY_TOTAL_TO_FLOW.items()
                            if field == "payee")
        if not clean_cell(result[payee_header]):
            result[payee_header] = _first_nonempty(
                values, columns["payee_full"], columns["payee_short"])
    # Lark's API text adapter treats case-insensitive N/A as an absent value.
    # Only these two text roles are normalized here; the source money and
    # split-money cells, including zero, retain their original values.
    for text_header in ("流程描述Details", "流程收款人"):
        value = result[text_header]
        if isinstance(value, str) and value.strip().casefold() in {"n/a", "na"}:
            result[text_header] = ""
    result["currency"] = currency
    return result


def _xlsx_hyperlink_targets(path: str) -> dict[tuple[str, str], str]:
    workbook_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    document_rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    targets: dict[tuple[str, str], str] = {}
    with zipfile.ZipFile(path) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        relationships = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        workbook_targets = {
            rel.get("Id", ""): rel.get("Target", "")
            for rel in relationships.findall(f"{{{package_rel_ns}}}Relationship")
        }
        for sheet in workbook.findall(f".//{{{workbook_ns}}}sheet"):
            sheet_name = sheet.get("name", "")
            relationship_id = sheet.get(f"{{{document_rel_ns}}}id", "")
            relative_target = workbook_targets.get(relationship_id, "")
            if not relative_target:
                continue
            sheet_member = (
                posixpath.normpath(relative_target.lstrip("/"))
                if relative_target.startswith("/")
                else posixpath.normpath(posixpath.join("xl", relative_target))
            )
            rels_member = posixpath.join(
                posixpath.dirname(sheet_member),
                "_rels",
                posixpath.basename(sheet_member) + ".rels",
            )
            if rels_member not in archive.namelist():
                continue
            sheet_relationships = ElementTree.fromstring(archive.read(rels_member))
            sheet_targets = {
                rel.get("Id", ""): rel.get("Target", "")
                for rel in sheet_relationships.findall(
                    f"{{{package_rel_ns}}}Relationship"
                )
                if rel.get("TargetMode") == "External"
            }
            if not sheet_targets:
                continue
            with archive.open(sheet_member) as sheet_stream:
                for _event, element in ElementTree.iterparse(sheet_stream, events=("end",)):
                    if element.tag == f"{{{workbook_ns}}}hyperlink":
                        target = sheet_targets.get(
                            element.get(f"{{{document_rel_ns}}}id", ""),
                            "",
                        )
                        if target:
                            targets[(sheet_name, element.get("ref", ""))] = target
                    element.clear()
    return targets


def _attachment_from_stream_values(
    formula_value: object,
    data_value: object,
    hyperlink_target: object,
) -> dict[str, str]:
    url = _clean_external_hyperlink(hyperlink_target)
    if not url:
        url = _extract_attachment_url_from_formula(formula_value)
    count = _extract_attachment_count(data_value) or _extract_attachment_count(
        formula_value
    )
    if url or count:
        return {"url": url, "attachment_count": count}
    return {}


def _merge_attachment(
    target: dict[str, dict[str, str]],
    request_no: str,
    found: dict[str, str],
) -> None:
    if not request_no or not found:
        return
    current = target.setdefault(request_no, {})
    if found.get("url") and not current.get("url"):
        current["url"] = found["url"]
    if found.get("attachment_count") and not current.get("attachment_count"):
        current["attachment_count"] = found["attachment_count"]


def _formula_cell_references(formula: object) -> set[tuple[str, str]]:
    references: set[tuple[str, str]] = set()
    for match in _CELL_REF_RE.finditer(clean_cell(formula)):
        sheet_name = clean_cell(match.group(1) or match.group(2))
        coordinate = f"{match.group(3)}{match.group(4)}"
        if sheet_name:
            references.add((sheet_name, coordinate))
    return references


def _read_referenced_cells(
    path: str,
    references: set[tuple[str, str]],
) -> dict[tuple[str, str], tuple[object, object]]:
    if not references:
        return {}
    by_sheet: dict[str, dict[int, list[tuple[int, str]]]] = {}
    for sheet_name, coordinate in references:
        row, column = coordinate_to_tuple(coordinate)
        by_sheet.setdefault(sheet_name, {}).setdefault(row, []).append(
            (column, coordinate)
        )
    formulas = load_workbook(path, read_only=True, data_only=False)
    values = load_workbook(path, read_only=True, data_only=True)
    found: dict[tuple[str, str], tuple[object, object]] = {}
    try:
        for sheet_name, rows_to_columns in by_sheet.items():
            if sheet_name not in formulas.sheetnames:
                continue
            ws_formulas = formulas[sheet_name]
            ws_values = values[sheet_name] if sheet_name in values.sheetnames else None
            for worksheet in (ws_formulas, ws_values):
                if worksheet is None:
                    continue
                try:
                    worksheet.reset_dimensions()
                except AttributeError:
                    pass
            formula_rows = ws_formulas.iter_rows(values_only=True)
            value_rows = ws_values.iter_rows(values_only=True) if ws_values else ()
            for row_number, (formula_row, value_row) in enumerate(
                zip_longest(formula_rows, value_rows, fillvalue=()),
                start=1,
            ):
                for column, coordinate in rows_to_columns.get(row_number, ()):
                    found[(sheet_name, coordinate)] = (
                        _stream_value(formula_row, column),
                        _stream_value(value_row, column),
                    )
    finally:
        formulas.close()
        values.close()
    return found


def _load_referenced_attachment_cells(
    path: str,
    *,
    formulas: Iterable[object],
    hyperlink_targets: dict[tuple[str, str], str],
) -> dict[tuple[str, str], tuple[object, object]]:
    del hyperlink_targets  # included in the resolver; no workbook load is needed here
    references: set[tuple[str, str]] = set()
    for formula in formulas:
        references.update(_formula_cell_references(formula))
    cells = _read_referenced_cells(path, references)
    second_level: set[tuple[str, str]] = set()
    for formula_value, _data_value in cells.values():
        second_level.update(_formula_cell_references(formula_value))
    missing = second_level.difference(cells)
    if missing:
        cells.update(_read_referenced_cells(path, missing))
    return cells


def _resolve_referenced_attachment(
    formula: object,
    *,
    referenced_cells: dict[tuple[str, str], tuple[object, object]],
    hyperlink_targets: dict[tuple[str, str], str],
    depth: int = 0,
) -> dict[str, str]:
    merged: dict[str, str] = {}
    if depth >= 2:
        return merged
    for reference in _formula_cell_references(formula):
        formula_value, data_value = referenced_cells.get(reference, ("", ""))
        direct = _attachment_from_stream_values(
            formula_value,
            data_value,
            hyperlink_targets.get(reference, ""),
        )
        if direct.get("url") and not merged.get("url"):
            merged["url"] = direct["url"]
        if direct.get("attachment_count") and not merged.get("attachment_count"):
            merged["attachment_count"] = direct["attachment_count"]
        nested = _resolve_referenced_attachment(
            formula_value,
            referenced_cells=referenced_cells,
            hyperlink_targets=hyperlink_targets,
            depth=depth + 1,
        )
        if nested.get("url") and not merged.get("url"):
            merged["url"] = nested["url"]
        if nested.get("attachment_count") and not merged.get("attachment_count"):
            merged["attachment_count"] = nested["attachment_count"]
        if merged.get("url") and merged.get("attachment_count"):
            break
    return merged


def normalize_ramp_artifact(path: str, temp_dir: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".zip":
        return extract_ramp_table_from_zip(path, temp_dir)
    if ext in {".csv", ".xlsx", ".xlsm"}:
        return path
    if looks_like_csv_file(path):
        csv_path = os.path.join(temp_dir, "ramp_export.csv")
        shutil.copy2(path, csv_path)
        return csv_path
    raise RuntimeError(f"不支持的 Ramp 文件格式: {ext}")


def extract_ramp_table_from_zip(path: str, temp_dir: str) -> str:
    if not zipfile.is_zipfile(path):
        raise RuntimeError("Ramp ZIP 文件无效。")
    with zipfile.ZipFile(path) as archive:
        candidates = []
        for info in archive.infolist():
            normalized = info.filename.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/"):
                raise RuntimeError(f"Ramp ZIP 包含不安全路径: {info.filename}")
            if info.is_dir():
                continue
            if normalized.lower().endswith((".csv", ".xlsx", ".xlsm")):
                candidates.append(info)
        if not candidates:
            raise RuntimeError("Ramp ZIP 中未找到 CSV/XLSX 明细文件。")
        candidates.sort(key=lambda item: (item.file_size, item.date_time), reverse=True)
        selected = candidates[0]
        target_path = os.path.join(temp_dir, os.path.basename(selected.filename))
        with archive.open(selected) as src, open(target_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
    return target_path


def copy_selected_sheets(source_path: str, target_path: str, sheet_names: Iterable[str]) -> None:
    source_wb = load_workbook(source_path, data_only=False)
    target_wb = Workbook()
    target_wb.remove(target_wb.active)
    try:
        copied = 0
        for sheet_name in sheet_names:
            if sheet_name not in source_wb.sheetnames:
                continue
            copy_sheet_values(source_wb[sheet_name], target_wb.create_sheet(sheet_name))
            copied += 1
        if copied == 0:
            raise RuntimeError(
                f"源文件缺少预期工作表: {', '.join(sheet_names)}。实际工作表: {', '.join(source_wb.sheetnames)}"
            )
        target_wb.save(target_path)
    finally:
        source_wb.close()
        target_wb.close()


def copy_sheet_as(
    source_path: str,
    target_path: str,
    *,
    source_sheet_name: str,
    target_sheet_name: str,
) -> None:
    source_wb = load_workbook(source_path, data_only=False)
    target_wb = Workbook()
    target_ws = target_wb.active
    target_ws.title = target_sheet_name
    try:
        copy_sheet_values(source_wb[source_sheet_name], target_ws)
        target_wb.save(target_path)
    finally:
        source_wb.close()
        target_wb.close()


def write_single_sheet_workbook(source_path: str, target_path: str, sheet_name: str) -> None:
    ext = os.path.splitext(source_path)[1].lower()
    target_wb = Workbook()
    target_ws = target_wb.active
    target_ws.title = sheet_name
    try:
        if ext == ".csv":
            for row in read_csv_rows(source_path):
                target_ws.append(row)
        else:
            source_wb = load_workbook(source_path, data_only=False)
            try:
                source_ws = (
                    source_wb[sheet_name]
                    if sheet_name in source_wb.sheetnames
                    else source_wb[source_wb.sheetnames[0]]
                )
                copy_sheet_values(source_ws, target_ws)
            finally:
                source_wb.close()
        target_wb.save(target_path)
    finally:
        target_wb.close()


def copy_sheet_values(source_ws, target_ws) -> None:
    for row in source_ws.iter_rows(values_only=False):
        values = []
        for cell in row:
            value = cell.value
            if cell.hyperlink and cell.hyperlink.target and value:
                value = f'=HYPERLINK("{cell.hyperlink.target}","{str(value).replace(chr(34), chr(34) + chr(34))}")'
            values.append(value)
        target_ws.append(values)


def read_legacy_total_output(
    output_path: str,
    source_key: str,
    artifact_path: str,
) -> list[dict[str, object]]:
    wb = load_workbook(output_path, read_only=True, data_only=True)
    try:
        if TOTAL_SHEET_NAME not in wb.sheetnames:
            raise RuntimeError(f"legacy transformer 未输出 {TOTAL_SHEET_NAME} 工作表。")
        ws = wb[TOTAL_SHEET_NAME]
        headers = [
            clean_cell(cell) for cell in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
        ]
        rows = []
        imported_at = time.time()
        for source_row, values in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            raw = {
                headers[idx]: clean_cell(value)
                for idx, value in enumerate(values)
                if idx < len(headers)
            }
            if not any(raw.values()):
                continue
            row = flow_row_from_legacy_total(
                raw, source_key, artifact_path, source_row, imported_at
            )
            if clean_cell(row.get("request_no")):
                rows.append(row)
        return rows
    finally:
        wb.close()


def flow_rows_from_legacy_analysis(
    raw_rows: Iterable[dict[str, object]],
    source_key: str,
    artifact_path: str,
    *,
    attachment_map_override: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, object]]:
    rows = []
    imported_at = time.time()
    # ⑤ Payment 细分：冻结的 transformer 丢掉了源表 Level 列，这里按 Request No.
    # 把 4 个 Payment 细分类型补回去（仅 payment 源）。
    level_map = load_payment_level_map(artifact_path) if source_key == SOURCE_PAYMENT_LARK else {}
    attachment_map = attachment_map_override
    if attachment_map is None:
        attachment_map = (
            load_lark_attachment_map(source_key, artifact_path)
            if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}
            else {}
        )
    for source_row, raw in enumerate(raw_rows, start=2):
        cleaned = {header: clean_cell(raw.get(header)) for header in LEGACY_TOTAL_HEADERS}
        if not any(cleaned.values()):
            continue
        # The frozen legacy headers have no Currency column. Carry the source
        # cell into the shared FLOW rule before normalizing the financial USD.
        if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK} and "currency" in raw:
            cleaned["currency"] = raw["currency"]
        actual_source_row = parse_int(raw.get("__source_row")) or source_row
        row = flow_row_from_legacy_total(
            cleaned, source_key, artifact_path, actual_source_row, imported_at
        )
        metadata = {key: raw[key] for key in ("__lark_source_level", "__payment_detail_selection") if key in raw}
        if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK} and raw.get("__lark_source_times"):
            metadata["__lark_source_times"] = raw["__lark_source_times"]
        if metadata:
            original = json.loads(str(row["raw_json"]))
            original.update(metadata)
            row["raw_json"] = json.dumps(original, ensure_ascii=False)
        inline_payment_flow_type = clean_cell(raw.get("__payment_flow_type"))
        if source_key == SOURCE_PAYMENT_LARK and inline_payment_flow_type:
            row["flow_type"] = inline_payment_flow_type
            row["record_key"] = build_record_key(row)
        inline_source_sheet = clean_cell(raw.get("__source_sheet"))
        if inline_source_sheet:
            row["source_sheet"] = inline_source_sheet
        request_no = clean_cell(row.get("request_no"))
        if request_no:
            detailed = level_map.get(request_no)
            if detailed and not inline_payment_flow_type:
                row["flow_type"] = detailed
        attachment = raw.get("__lark_row_attachment", attachment_map.get(request_no) or {})
        if attachment:
            url = clean_cell(attachment.get("url"))
            count = clean_cell(attachment.get("attachment_count"))
            if url and not clean_cell(row.get("url")):
                row["url"] = url
            if count and not clean_cell(row.get("attachment_count")):
                row["attachment_count"] = count
            if url or count:
                row["has_attachment"] = "Yes"
        # A request number is one possible identity input, never a row-validity
        # predicate.  Any non-empty transformed Speed/Payment/Ramp row reaches
        # the total-flow authority and receives a fingerprint identity when
        # the source request number is absent.
        normalize_attachment_fields(row)
        rows.append(row)
    ensure_unique_record_keys(rows)
    return rows


# Source-table「Level」原值 → 6 类显示用的 Payment 细分 flow_type（值必须落在
# schema.DISPLAY_FLOW_TYPES 里，由 tests/test_payment_level.py 守护）。
PAYMENT_LEVEL_TO_FLOW_TYPE = {
    "entity expense": "Payment - Entity Expense",
    "project expense": "Payment - Project Expense",
    "project expense (hard cost)": "Payment - Project Expense (Hard Cost)",
    "project expense (soft cost)": "Payment - Project Expense (Soft Cost)",
}

_URL_RE = re.compile(r"https?://[^\"')\s,]+")
_ATTACHMENT_COUNT_RE = re.compile(r"(\d+(?:\.0+)?)\s*attachment(?:\(s\)|s)?", re.IGNORECASE)
_CELL_REF_RE = re.compile(r"(?:'([^']+)'|([A-Za-z0-9_ \-（）()&]+))!\$?([A-Z]{1,3})\$?(\d+)")
_ATTACHMENT_HEADER_TERMS = (
    "attachment",
    "attachments",
    "invoice/receipt",
    "receipt",
    "invoice",
    "附件",
)


def load_payment_level_map(artifact_path: str) -> dict[str, str]:
    """读 payment 源表的「Request No.」+「Level」两列，返回 {request_no: 细分flow_type}。

    冻结的 transformer 只输出 16 个固定列、丢掉了源表的 Level 列，所以 4 个 Payment
    细分（Entity Expense / Project Expense / Hard Cost / Soft Cost）在这里按 Request
    No. 还原（非冻结）。未知/空 Level 跳过（调用方回退 "Payment Lark"）。
    列按表头名定位（不写死列号），并对导出文件常见的错误 <dimension>（A1:A1）做兜底。
    """
    ext = os.path.splitext(artifact_path)[1].lower()
    if ext not in {".xlsx", ".xlsm"}:
        return {}
    try:
        wb = load_workbook(artifact_path, read_only=True, data_only=True)
    except Exception:
        return {}
    try:
        ws = None
        for name in SOURCE_TO_EXPECTED_SHEETS.get(SOURCE_PAYMENT_LARK, ()):
            if name in wb.sheetnames:
                ws = wb[name]
                break
        if ws is None:
            ws = wb.active
        try:
            ws.reset_dimensions()  # 导出文件的 <dimension> 常被写成 A1:A1，强制重算
        except AttributeError:
            pass
        result: dict[str, str] = {}
        req_idx = level_idx = None
        row_iter = ws.iter_rows(values_only=True)
        for header in row_iter:
            for i, cell in enumerate(header):
                text = clean_cell(cell).casefold()
                if req_idx is None and text in {"request no.", "request no", "request number"}:
                    req_idx = i
                elif level_idx is None and text == "level":
                    level_idx = i
            break  # 仅表头行
        if req_idx is None or level_idx is None:
            return {}
        for data in row_iter:
            if req_idx >= len(data) or level_idx >= len(data):
                continue
            request_no = clean_cell(data[req_idx])
            if not request_no:
                continue
            flow_type = PAYMENT_LEVEL_TO_FLOW_TYPE.get(clean_cell(data[level_idx]).casefold())
            if flow_type:
                result[request_no] = flow_type
        return result
    finally:
        wb.close()


def _extract_attachment_url_from_formula(value: object) -> str:
    text = clean_cell(value)
    if not text:
        return ""
    if text.startswith("="):
        match = re.search(r'HYPERLINK\(\s*"([^"]+)"', text, flags=re.IGNORECASE)
        if match:
            target = clean_cell(match.group(1))
            return target if _URL_RE.search(target) else ""
    match = _URL_RE.search(text)
    return clean_cell(match.group(0)) if match else ""


def _extract_attachment_count(value: object) -> str:
    text = clean_cell(value)
    if not text:
        return ""
    match = _ATTACHMENT_COUNT_RE.search(text)
    if not match:
        return ""
    try:
        return str(int(float(match.group(1))))
    except ValueError:
        return clean_cell(match.group(1))


def normalize_attachment_count(value: object) -> str:
    count = parse_int(value)
    return str(count) if count > 0 else ""


def normalize_attachment_fields(row: dict[str, object]) -> None:
    count = normalize_attachment_count(row.get("attachment_count"))
    if count:
        row["attachment_count"] = count
        row["has_attachment"] = "Yes"


def _clean_external_hyperlink(target: object) -> str:
    text = clean_cell(target)
    if not text or text.startswith("#"):
        return ""
    return text if _URL_RE.search(text) else ""


def _referenced_cells(formula_text: object, wb_formula, wb_values) -> list[tuple[object, object]]:
    text = clean_cell(formula_text)
    if not text:
        return []
    refs: list[tuple[object, object]] = []
    seen: set[tuple[str, str]] = set()
    for match in _CELL_REF_RE.finditer(text):
        sheet_name = clean_cell(match.group(1) or match.group(2))
        coord = f"{match.group(3)}{match.group(4)}"
        if not sheet_name or (sheet_name, coord) in seen:
            continue
        seen.add((sheet_name, coord))
        if sheet_name not in wb_formula.sheetnames:
            continue
        try:
            f_cell = wb_formula[sheet_name][coord]
            v_cell = wb_values[sheet_name][coord] if sheet_name in wb_values.sheetnames else None
            refs.append((f_cell, v_cell))
        except Exception:
            continue
    return refs


def _attachment_from_cell(
    cell, value_cell, wb_formula, wb_values, *, depth: int = 0
) -> dict[str, str]:
    if cell is None and value_cell is None:
        return {}
    url = ""
    count = ""
    for cur in (cell, value_cell):
        if cur is None:
            continue
        if not url and getattr(cur, "hyperlink", None) is not None:
            url = _clean_external_hyperlink(getattr(cur.hyperlink, "target", ""))
        if not url:
            url = _extract_attachment_url_from_formula(getattr(cur, "value", ""))
        if not count:
            count = _extract_attachment_count(getattr(cur, "value", ""))
    if depth < 2:
        for ref_cell, ref_value_cell in _referenced_cells(
            getattr(cell, "value", ""), wb_formula, wb_values
        ):
            child = _attachment_from_cell(
                ref_cell, ref_value_cell, wb_formula, wb_values, depth=depth + 1
            )
            if not url:
                url = child.get("url", "")
            if not count:
                count = child.get("attachment_count", "")
            if url and count:
                break
    if url or count:
        return {"url": url, "attachment_count": count}
    return {}


def _attachment_candidate_indexes(headers: list[str], row_len: int) -> list[int]:
    candidates = [
        i
        for i, header in enumerate(headers)
        if header and any(term in header for term in _ATTACHMENT_HEADER_TERMS)
    ]
    if candidates:
        return candidates
    return list(range(row_len))


def _request_no_index(headers: list[str]) -> int | None:
    aliases = {"request no.", "request no", "request number", "流程编号/时间", "流程编号"}
    for i, header in enumerate(headers):
        if header in aliases:
            return i
    return None


def load_lark_attachment_map(source_key: str, artifact_path: str, *, by_source_row: bool = False) -> dict:
    """Backfill Speed/Payment attachment URLs and counts from source cells."""
    ext = os.path.splitext(artifact_path)[1].lower()
    if ext not in {".xlsx", ".xlsm"}:
        return {}
    try:
        wb_formula = load_workbook(artifact_path, read_only=False, data_only=False)
        wb_values = load_workbook(artifact_path, read_only=False, data_only=True)
    except Exception:
        return {}
    try:
        result: dict = {}
        expected = SOURCE_TO_EXPECTED_SHEETS.get(source_key, ())
        if source_key == SOURCE_SPEED_LARK:
            sheet_names = list(wb_formula.sheetnames)
        else:
            sheet_names = [name for name in expected if name in wb_formula.sheetnames]
        if not sheet_names:
            sheet_names = list(wb_formula.sheetnames)
        for sheet_name in sheet_names:
            ws_formula = wb_formula[sheet_name]
            ws_values = wb_values[sheet_name] if sheet_name in wb_values.sheetnames else None
            try:
                ws_formula.reset_dimensions()
                if ws_values is not None:
                    ws_values.reset_dimensions()
            except AttributeError:
                pass
            header_cells = next(ws_formula.iter_rows(min_row=1, max_row=1), ())
            headers = [clean_cell(c.value).casefold() for c in header_cells]
            req_idx = _request_no_index(headers)
            if req_idx is None:
                continue
            candidates = _attachment_candidate_indexes(headers, len(header_cells))
            for row_idx, row in enumerate(ws_formula.iter_rows(min_row=2), start=2):
                if req_idx >= len(row):
                    continue
                request_no = clean_cell(row[req_idx].value)
                if not request_no:
                    continue
                merged: dict[str, str] = {}
                for idx in candidates:
                    if idx >= len(row):
                        continue
                    value_cell = (
                        ws_values.cell(row=row_idx, column=idx + 1)
                        if ws_values is not None
                        else None
                    )
                    attachment = _attachment_from_cell(row[idx], value_cell, wb_formula, wb_values)
                    if attachment:
                        if not merged.get("url"):
                            merged["url"] = attachment.get("url", "")
                        if not merged.get("attachment_count"):
                            merged["attachment_count"] = attachment.get("attachment_count", "")
                    if merged.get("url") and merged.get("attachment_count"):
                        break
                if merged.get("url") or merged.get("attachment_count"):
                    result[(sheet_name, row_idx) if by_source_row else request_no] = merged
        return result
    finally:
        wb_formula.close()
        wb_values.close()


def load_payment_attachment_map(artifact_path: str) -> dict[str, dict[str, str]]:
    """Backward-compatible wrapper for older tests/import paths."""
    return load_lark_attachment_map(SOURCE_PAYMENT_LARK, artifact_path)


def resolve_lark_attachment_for_request(
    source_key: str, artifact_path: str, request_no: object
) -> dict[str, str]:
    """Resolve one Speed/Payment attachment from the original source workbook."""
    request_text = clean_cell(request_no)
    if source_key not in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK} or not request_text:
        return {}
    return load_lark_attachment_map(source_key, artifact_path).get(request_text, {})


_DOOR_RE = re.compile(r"^(\d+)\s*(.*)$")


def drop_prefix_phantom_projects(addr: str) -> str:
    """Remove a phantom ``"D STREET"`` project token from a transformer-produced
    project address.

    Bug ②: when two ``"X days at N"`` segments collide and ``N`` is a prefix of a
    longer door ``L`` on the same street (e.g. ``1585`` ⊂ ``15851``), the frozen
    transformer's number handling leaves the trailing digits as a fake door, e.g.
    ``"1585 | 15851 Izorah way | 1 Izorah way"`` (the last token is spurious).

    This is a strict post-filter (does NOT touch the frozen transformer): it drops
    ``"D STREET"`` only when both a bare number token ``N`` and a token
    ``"L STREET"`` (same street) exist with ``str(N) + str(D) == str(L)``. That
    guard makes a false positive on a genuine project astronomically unlikely.
    """
    if not addr or "|" not in addr:
        return addr
    parsed = []  # (original, leading_door_digits, street_rest)
    for tok in (t.strip() for t in addr.split("|")):
        if not tok:
            continue
        m = _DOOR_RE.match(tok)
        parsed.append((tok, m.group(1), m.group(2).strip()) if m else (tok, "", tok))
    bare_numbers = {door for (_o, door, rest) in parsed if door and not rest}
    if not bare_numbers:
        return addr
    drop = set()
    for orig, d, rest in parsed:
        if not d or not rest:
            continue
        for _o2, left_part, rest2 in parsed:
            if left_part and left_part != d and rest2 == rest and left_part.endswith(d):
                prefix = left_part[: len(left_part) - len(d)]
                if prefix and prefix in bare_numbers:
                    drop.add(orig)
                    break
    if not drop:
        return addr
    return " | ".join(o for (o, _d, _r) in parsed if o not in drop)


def flow_row_from_legacy_total(
    raw: dict[str, str],
    source_key: str,
    artifact_path: str,
    source_row: int,
    imported_at: float,
) -> dict[str, object]:
    raw = dict(raw)
    row = {key: "" for key in FLOW_TRANSACTION_COLUMNS}
    row["source_key"] = source_key
    row["flow_type"] = classify_flow_type(source_key, raw)
    if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}:
        if "__lark_currency_raw_cell" in raw:
            evidence = lark_flow_currency_evidence(raw["__lark_currency_raw_cell"])
        elif "currency" in raw:
            evidence = lark_flow_currency_evidence(raw["currency"])
        else:
            evidence = lark_flow_currency_evidence()
        if not evidence["financial_supported"]:
            raise CurrencyAuthorityError("unsupported_lark_flow_currency_shape")
        raw["__lark_flow_currency"] = evidence
        if "currency" in raw:
            source_currency = raw["currency"]
            raw["currency"] = (
                "" if source_currency in (None, "", []) or source_currency == [""]
                else evidence["effective_currency"]
            )
    for legacy_header, key in LEGACY_TOTAL_TO_FLOW.items():
        row[key] = clean_cell(raw.get(legacy_header))
    # A verified Speed form uses N/A for requests without a project. Keep the
    # original cell in raw_json, but do not create a provisional project named
    # "N/A". This applies at the shared manual/crawler/API FLOW seam.
    if str(row["desc_project"]).strip().casefold() in {"n/a", "na"}:
        row["desc_project"] = ""
    row["sw_cost_code"] = row["desc_cost_code"]
    row["sw_split_amount"] = row["flow_split_amount"] or row["amount"]
    row["sw_project_addr"] = drop_prefix_phantom_projects(row["desc_project_addr"])
    row["source_artifact_path"] = artifact_path
    row["source_sheet"] = "legacy_analysis"
    row["source_row"] = source_row
    row["source_record_id"] = ""
    row["imported_at"] = imported_at
    row["updated_at"] = imported_at
    row["raw_json"] = json.dumps(raw, ensure_ascii=False)
    row["record_key"] = build_record_key(row)
    normalize_attachment_fields(row)
    return row


def ensure_unique_record_keys(rows: list[dict[str, object]]) -> None:
    import hashlib

    from .lark_identity import coalesce_lark_parents

    rows[:] = coalesce_lark_parents(rows)

    seen: dict[str, int] = {}
    for row in rows:
        record_key = clean_cell(row.get("record_key"))
        count = seen.get(record_key, 0)
        seen[record_key] = count + 1
        if count == 0:
            continue
        raw_json = clean_cell(row.get("raw_json"))
        source_row = clean_cell(row.get("source_row"))
        digest = hashlib.sha1(f"{record_key}|{source_row}|{raw_json}".encode()).hexdigest()[
            :12
        ]
        row["record_key"] = f"{record_key}:dup:{digest}"


def classify_flow_type(source_key: str, raw: dict[str, str]) -> str:
    if source_key == SOURCE_SPEED_LARK:
        return "Speed Lark"
    if source_key == SOURCE_RAMP:
        return "Ramp"
    blob = " ".join(raw.values()).casefold()
    if "entity expense" in blob:
        return "Payment - Entity Expense"
    if "soft cost" in blob:
        return "Payment - Project Expense (Soft Cost)"
    if "hard cost" in blob:
        return "Payment - Project Expense (Hard Cost)"
    if "project expense" in blob:
        return "Payment - Project Expense"
    return "Payment Lark"


def build_record_key(row: dict[str, object]) -> str:
    import hashlib

    source_key = clean_cell(row.get("source_key"))
    request_no = clean_cell(row.get("request_no"))
    if request_no and request_no.casefold() not in {"0", "0.0", "nan", "none", "null"}:
        return f"{source_key}:request:{request_no.casefold()}"
    parts = [
        clean_cell(row.get(key)).casefold()
        for key in (
            "flow_type",
            "amount",
            "payee",
            "payer",
            "desc_reason",
            "desc_details",
            "desc_project",
        )
    ]
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]
    return f"{source_key}:fingerprint:{digest}"


def read_csv_rows(path: str) -> list[list[str]]:
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "gbk"):
        try:
            with open(path, newline="", encoding=encoding) as f:
                return [row for row in csv.reader(f)]
        except UnicodeDecodeError as e:
            last_error = e
    raise RuntimeError(f"无法识别 CSV 编码: {last_error}")


def looks_like_csv_file(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            sample = f.read(4096)
        if sample.startswith(b"PK\x03\x04"):
            return False
        text = sample.decode("utf-8-sig", errors="ignore")
        return "," in text or "\t" in text or "\n" in text
    except Exception:
        return False


def clean_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value).strip()
    if text.casefold() in {"nan", "none", "nat"}:
        return ""
    if text.endswith(".0"):
        try:
            numeric = float(text)
            if numeric.is_integer():
                return str(int(numeric))
        except ValueError:
            pass
    return text

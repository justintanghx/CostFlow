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
import re
import shutil
import tempfile
import time
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from openpyxl import Workbook, load_workbook

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK
from costflow.db import Database, open_db
from costflow.paths import db_path
from costflow.text_utils import parse_int

from . import legacy_lark_ramp_transformer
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
            raw_rows = legacy_lark_ramp_transformer.analyze_workbook(artifact_path)
            for index, (sheet_name, canonical_sheet_name) in enumerate(
                compatible_extra_sheets.items(), start=1
            ):
                staging_path = os.path.join(tmp, f"speed_extra_{index}.xlsx")
                copy_sheet_as(
                    artifact_path,
                    staging_path,
                    source_sheet_name=sheet_name,
                    target_sheet_name=canonical_sheet_name,
                )
                raw_rows.extend(
                    legacy_lark_ramp_transformer.analyze_workbook(staging_path)
                )
            return flow_rows_from_legacy_analysis(raw_rows, source_key, artifact_path)
        analysis_path = prepare_analysis_input_path(source_key, artifact_path, tmp)
        raw_rows = legacy_lark_ramp_transformer.analyze_workbook(analysis_path)
        return flow_rows_from_legacy_analysis(raw_rows, source_key, artifact_path)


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
) -> list[dict[str, object]]:
    rows = []
    imported_at = time.time()
    # ⑤ Payment 细分：冻结的 transformer 丢掉了源表 Level 列，这里按 Request No.
    # 把 4 个 Payment 细分类型补回去（仅 payment 源）。
    level_map = load_payment_level_map(artifact_path) if source_key == SOURCE_PAYMENT_LARK else {}
    attachment_map = (
        load_lark_attachment_map(source_key, artifact_path)
        if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}
        else {}
    )
    for source_row, raw in enumerate(raw_rows, start=2):
        cleaned = {header: clean_cell(raw.get(header)) for header in LEGACY_TOTAL_HEADERS}
        if not any(cleaned.values()):
            continue
        row = flow_row_from_legacy_total(
            cleaned, source_key, artifact_path, source_row, imported_at
        )
        request_no = clean_cell(row.get("request_no"))
        if request_no:
            detailed = level_map.get(request_no)
            if detailed:
                row["flow_type"] = detailed
            attachment = attachment_map.get(request_no) or {}
            if attachment:
                url = clean_cell(attachment.get("url"))
                count = clean_cell(attachment.get("attachment_count"))
                if url and not clean_cell(row.get("url")):
                    row["url"] = url
                if count and not clean_cell(row.get("attachment_count")):
                    row["attachment_count"] = count
                if url or count:
                    row["has_attachment"] = "Yes"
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


def load_lark_attachment_map(source_key: str, artifact_path: str) -> dict[str, dict[str, str]]:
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
        result: dict[str, dict[str, str]] = {}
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
                    result[request_no] = merged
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
    row = {key: "" for key in FLOW_TRANSACTION_COLUMNS}
    row["source_key"] = source_key
    row["flow_type"] = classify_flow_type(source_key, raw)
    for legacy_header, key in LEGACY_TOTAL_TO_FLOW.items():
        row[key] = clean_cell(raw.get(legacy_header))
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

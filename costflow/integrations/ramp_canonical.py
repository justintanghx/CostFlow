"""Header-driven canonical Ramp row parsing and multiset identity.

The frozen legacy transformer still owns row-by-row recognition.  This module
only normalizes source tables before that transformer runs and assigns stable
technical identities afterwards.  Physical row positions and file metadata are
kept as provenance, never as business identity.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from costflow.constants import (
    RAMP_FORM_KEYS,
    RAMP_IDENTITY_VERSION,
)

RAMP_ALIAS_VERSION = "ramp.headers.v1"
RAMP_RAW_ROW_HASH_VERSION = "ramp.raw-row.v1"

RAMP_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "transaction_date": ("Transaction Date",),
    "project": ("Intacct Project",),
    "has_receipt": ("Has Receipt",),
    "receipts_link": ("Receipts Link",),
    "memo": ("Memo",),
    "category": ("Intacct Category",),
    "cost_code_id": ("Cost Code ID", "Sage Intacct Cost Code ID"),
    "cost_code": ("Cost Code", "Sage Intacct Cost Code"),
    "user": ("User",),
    "card_last_4": ("Card Last 4",),
    "merchant_name": ("Merchant Name",),
    "amount": ("Amount",),
    "external_id": ("External ID",),
    "transaction_link": ("Transaction Link",),
    "accounting_date": ("Accounting Date",),
    "clearing_date": ("Clearing Date",),
    "ramp_category": ("Ramp Category",),
    "ramp_department": ("Ramp Department",),
    "ramp_location": ("Ramp Location",),
    "ramp_entity": ("Ramp Entity",),
    "assignee": ("Assignee",),
    "approval_status": ("Approval Status",),
    "statement_amount": ("Statement Amount",),
    "user_email": ("User Email",),
    "user_uuid": ("User UUID",),
    "merchant_description": ("Merchant Description",),
    "line_memo": ("Line Memo",),
    "project_id": ("Intacct Project ID",),
    "category_id": ("Intacct Category ID",),
    "entity_id": ("Intacct Entity ID",),
    "department_id": ("Intacct Department ID",),
    "location_id": ("Intacct Location ID",),
}

RAMP_REQUIRED_FIELDS = (
    "transaction_date",
    "project",
    "has_receipt",
    "receipts_link",
    "memo",
    "category",
    "cost_code_id",
    "cost_code",
    "user",
    "card_last_4",
    "merchant_name",
    "amount",
)

RAMP_FORM_REQUIRED_HEADERS: dict[str, tuple[str, ...]] = {
    "other_ramp": ("Cost Code ID", "Cost Code"),
    "construction_ramp": (
        "Sage Intacct Cost Code ID",
        "Sage Intacct Cost Code",
    ),
}

RAMP_TRANSFORMER_HEADERS = (
    "Transaction Date",
    "Intacct Project",
    "Has Receipt",
    "Receipts Link",
    "Memo",
    "Intacct Category",
    "Cost Code ID",
    "Cost Code",
    "User",
    "Card Last 4",
    "Merchant Name",
    "Amount",
)

_TRANSFORMER_TO_CANONICAL = {
    "Transaction Date": "transaction_date",
    "Intacct Project": "project",
    "Has Receipt": "has_receipt",
    "Receipts Link": "receipts_link",
    "Memo": "memo",
    "Intacct Category": "category",
    "Cost Code ID": "cost_code_id",
    "Cost Code": "cost_code",
    "User": "user",
    "Card Last 4": "card_last_4",
    "Merchant Name": "merchant_name",
    "Amount": "amount",
}

_FINGERPRINT_FIELDS = (
    "transaction_date",
    "project",
    "merchant_name",
    "user",
    "card_last_4",
    "memo",
    "category",
    "cost_code_id",
    "cost_code",
)

_AUDIT_ONLY_FIELDS = frozenset({"external_id", "transaction_link"})


@dataclass
class CanonicalRampRow:
    form_key: str
    canonical: dict[str, str]
    raw_headers: list[str]
    raw_values: dict[str, str]
    raw_ordered_pairs: list[list[str]]
    source_name: str
    sheet_name: str
    logical_row: int
    transaction_id: str
    transaction_parent_hash: str
    canonical_fingerprint: str
    raw_row_hash: str
    canonical_content_hash: str
    identity_version: str = RAMP_IDENTITY_VERSION
    occurrence_ordinal: int = 0
    provisional_occurrence_ordinal: int = 0

    @property
    def line_fingerprint(self) -> str:
        """Compatibility alias; the authoritative name is canonical_fingerprint."""

        return self.canonical_fingerprint

    @property
    def content_hash(self) -> str:
        """Compatibility alias; unknown raw columns do not affect business content."""

        return self.canonical_content_hash

    @property
    def record_key(self) -> str:
        raise RuntimeError(
            "authoritative Ramp record key requires PostgreSQL reconciliation"
        )

    @property
    def provisional_record_key(self) -> str:
        if self.provisional_occurrence_ordinal <= 0:
            raise RuntimeError("provisional Ramp occurrence ordinal was not assigned")
        return (
            f"ramp:provisional:{self.transaction_parent_hash}:"
            f"{self.canonical_fingerprint}:"
            f"occ:{self.provisional_occurrence_ordinal}"
        )

    def transformer_values(self) -> list[str]:
        return [self.canonical.get(_TRANSFORMER_TO_CANONICAL[item], "") for item in RAMP_TRANSFORMER_HEADERS]

    def provenance_payload(self) -> dict[str, Any]:
        return {
            "schema_version": RAMP_ALIAS_VERSION,
            "identity_version": self.identity_version,
            "raw_row_hash_version": RAMP_RAW_ROW_HASH_VERSION,
            "form_key": self.form_key,
            "canonical": dict(self.canonical),
            "raw_headers": list(self.raw_headers),
            "raw_values": dict(self.raw_values),
            "raw_ordered_pairs": [
                list(pair) for pair in self.raw_ordered_pairs
            ],
            "provenance": {
                "source_name": self.source_name,
                "sheet_name": self.sheet_name,
                "logical_row": self.logical_row,
            },
            "transaction_id": self.transaction_id,
            "transaction_parent_hash": self.transaction_parent_hash,
            "canonical_fingerprint": self.canonical_fingerprint,
            "line_fingerprint": self.canonical_fingerprint,
            "occurrence_ordinal": self.occurrence_ordinal,
            "provisional_occurrence_ordinal": self.provisional_occurrence_ordinal,
            "record_key_provisional": True,
            "raw_row_hash": self.raw_row_hash,
            "canonical_content_hash": self.canonical_content_hash,
            "content_hash": self.canonical_content_hash,
        }


@dataclass(frozen=True)
class RampParseReport:
    form_key: str
    identity_version: str
    raw_row_hash_version: str
    source_columns: tuple[str, ...]
    matched_columns: dict[str, str]
    unknown_columns: tuple[str, ...]
    missing_columns: tuple[str, ...]
    input_tables: tuple[str, ...]


class RampFormDetectionError(ValueError):
    code = "ramp_form_undetermined"


def _check_detection_archive_size(path: str) -> None:
    """Bound local inspection by the existing server import expansion limits."""
    limit = 50 * 1024 * 1024
    if Path(path).stat().st_size > limit:
        raise RampFormDetectionError("Ramp input exceeds the import size limit")
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            expanded = sum(info.file_size for info in infos)
            compressed = sum(info.compress_size for info in infos)
            if expanded > limit or (compressed and expanded / compressed > 100):
                raise RampFormDetectionError("Ramp archive exceeds the import expansion limit")


def detect_ramp_form(path: str) -> str:
    """Identify one complete form from every input table, without guessing scope."""
    _check_detection_archive_size(path)
    with tempfile.TemporaryDirectory(prefix="costflow_ramp_headers_") as tmp:
        try:
            tables = _artifact_tables(path, extract_dir=tmp, headers_only=True)
        except (ValueError, zipfile.BadZipFile) as exc:
            raise RampFormDetectionError("Ramp input tables cannot be identified") from exc
    detected: set[str] = set()
    for _source, _sheet, headers, _values in tables:
        cleaned = [_text(header) for header in headers]
        candidates = [form for form, required in RAMP_FORM_REQUIRED_HEADERS.items()
                      if all(header in cleaned for header in required)]
        if len(candidates) != 1:
            raise RampFormDetectionError("Ramp identifying headers do not select one form")
        form = candidates[0]
        if any(header and count > 1 for header, count in Counter(cleaned).items()):
            raise RampFormDetectionError("Ramp input contains duplicate columns")
        _mapping, _unknown, missing = _header_mapping(headers, form_key=form)
        if missing:
            raise RampFormDetectionError("Ramp input is missing required columns")
        detected.add(form)
    if len(detected) != 1:
        raise RampFormDetectionError("Ramp input contains mixed or missing form tables")
    return detected.pop()


def parse_ramp_artifact(
    path: str,
    *,
    extract_dir: str,
    form_key: str,
) -> tuple[list[CanonicalRampRow], RampParseReport]:
    clean_form_key = _require_form_key(form_key)
    tables = _artifact_tables(path, extract_dir=extract_dir)
    rows: list[CanonicalRampRow] = []
    all_headers: list[str] = []
    matched: dict[str, str] = {}
    unknown: set[str] = set()
    table_names: list[str] = []
    for source_name, sheet_name, headers, values in tables:
        mapping, table_unknown, missing = _header_mapping(
            headers,
            form_key=clean_form_key,
        )
        if missing:
            raise ValueError(
                f"Ramp table {source_name}:{sheet_name} is missing required headers: "
                + ", ".join(missing)
            )
        all_headers.extend(header for header in headers if header not in all_headers)
        unknown.update(table_unknown)
        table_names.append(f"{source_name}:{sheet_name}")
        for field, positions in mapping.items():
            matched[field] = " | ".join(headers[index] for index in positions)
        for logical_row, raw_values in enumerate(values, start=1):
            if not any(_text(value) for value in raw_values):
                continue
            rows.append(
                _canonical_row(
                    headers=headers,
                    values=raw_values,
                    mapping=mapping,
                    source_name=source_name,
                    sheet_name=sheet_name,
                    logical_row=logical_row,
                    form_key=clean_form_key,
                )
            )
    if not rows:
        raise ValueError("Ramp import parsed 0 logical rows")
    return rows, RampParseReport(
        form_key=clean_form_key,
        identity_version=RAMP_IDENTITY_VERSION,
        raw_row_hash_version=RAMP_RAW_ROW_HASH_VERSION,
        source_columns=tuple(all_headers),
        matched_columns=matched,
        unknown_columns=tuple(sorted(unknown)),
        missing_columns=(),
        input_tables=tuple(table_names),
    )


def _artifact_tables(
    path: str, *, extract_dir: str, headers_only: bool = False
) -> list[tuple[str, str, list[str], list[list[Any]]]]:
    suffix = Path(path).suffix.casefold()
    if suffix == ".zip":
        if not zipfile.is_zipfile(path):
            raise ValueError("Ramp ZIP file is invalid")
        out = []
        with zipfile.ZipFile(path) as archive:
            infos = []
            for info in archive.infolist():
                normalized = info.filename.replace("\\", "/")
                if normalized.startswith("/") or ".." in normalized.split("/"):
                    raise ValueError(f"Ramp ZIP contains unsafe path: {info.filename}")
                if not info.is_dir() and Path(normalized).suffix.casefold() in {".csv", ".xlsx", ".xlsm"}:
                    infos.append(info)
            if not infos:
                raise ValueError("Ramp ZIP contains no CSV/XLSX table")
            for index, info in enumerate(sorted(infos, key=lambda item: item.filename.casefold())):
                target = os.path.join(extract_dir, f"ramp_{index}{Path(info.filename).suffix.casefold()}")
                with archive.open(info) as source, open(target, "wb") as output:
                    output.write(source.read())
                out.extend(_single_artifact_tables(target, source_name=info.filename, headers_only=headers_only))
        return out
    return _single_artifact_tables(path, source_name=os.path.basename(path), headers_only=headers_only)


def _single_artifact_tables(
    path: str, *, source_name: str, headers_only: bool = False
) -> list[tuple[str, str, list[str], list[list[Any]]]]:
    suffix = Path(path).suffix.casefold()
    if suffix == ".csv":
        values = _read_csv(path, headers_only=headers_only)
        if not values:
            raise ValueError(f"Ramp table {source_name} is empty")
        return [
            (
                source_name,
                "Ramp",
                [_raw_text(item) for item in values[0]],
                values[1:],
            )
        ]
    if suffix not in {".xlsx", ".xlsm"}:
        raise ValueError(f"unsupported Ramp file type: {suffix}")
    if headers_only:
        _check_detection_archive_size(path)
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames) if headers_only else (["Ramp"] if "Ramp" in wb.sheetnames else list(wb.sheetnames))
        out = []
        for sheet_name in sheet_names:
            sheet = wb[sheet_name]
            if headers_only:
                sheet.reset_dimensions()
                values = [list(next(sheet.iter_rows(values_only=True), ()))]
            else:
                values = [list(row) for row in sheet.iter_rows(values_only=True)]
            if not values or not any(_text(item) for item in values[0]):
                continue
            out.append(
                (
                    source_name,
                    sheet_name,
                    [_raw_text(item) for item in values[0]],
                    values[1:],
                )
            )
        if not out:
            raise ValueError(f"Ramp workbook {source_name} contains no table")
        return out
    finally:
        wb.close()


def _read_csv(path: str, *, headers_only: bool = False) -> list[list[str]]:
    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "gbk"):
        try:
            with open(path, encoding=encoding, newline="") as stream:
                if headers_only:
                    return [list(next(csv.reader(stream), ()))]
                return [list(row) for row in csv.reader(stream)]
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(f"unable to identify Ramp CSV encoding: {last_error}")


def _header_mapping(
    headers: list[str],
    *,
    form_key: str,
) -> tuple[dict[str, tuple[int, ...]], tuple[str, ...], tuple[str, ...]]:
    cleaned = [_text(header) for header in headers]
    duplicates = sorted(header for header, count in Counter(cleaned).items() if header and count > 1)
    if duplicates:
        raise ValueError("Ramp table has duplicate headers: " + ", ".join(duplicates))
    missing_profile = tuple(
        header
        for header in RAMP_FORM_REQUIRED_HEADERS[form_key]
        if header not in cleaned
    )
    if missing_profile:
        raise ValueError(
            f"Ramp form {form_key} is missing required identifying headers: "
            + ", ".join(missing_profile)
        )
    mapping: dict[str, tuple[int, ...]] = {}
    recognized: set[str] = set()
    for field, aliases in RAMP_HEADER_ALIASES.items():
        positions = tuple(index for index, header in enumerate(cleaned) if header in aliases)
        if positions:
            mapping[field] = positions
            recognized.update(cleaned[index] for index in positions)
    missing = tuple(
        RAMP_HEADER_ALIASES[field][0] for field in RAMP_REQUIRED_FIELDS if field not in mapping
    )
    unknown = tuple(sorted(header for header in cleaned if header and header not in recognized))
    return mapping, unknown, missing


def _canonical_row(
    *,
    headers: list[str],
    values: list[Any],
    mapping: dict[str, tuple[int, ...]],
    source_name: str,
    sheet_name: str,
    logical_row: int,
    form_key: str,
) -> CanonicalRampRow:
    canonical: dict[str, str] = {}
    for field, positions in mapping.items():
        candidates = {_normalize_field(field, values[index] if index < len(values) else "") for index in positions}
        candidates.discard("")
        if len(candidates) > 1:
            aliases = ", ".join(headers[index] for index in positions)
            raise ValueError(
                f"Ramp table {source_name}:{sheet_name} logical row {logical_row} "
                f"has conflicting aliases for {field}: {aliases}"
            )
        canonical[field] = next(iter(candidates), "")
    receipt_link = canonical.get("receipts_link", "")
    transaction_link = canonical.get("transaction_link", "")
    if not receipt_link:
        raise ValueError(
            f"Ramp table {source_name}:{sheet_name} logical row {logical_row} "
            "Receipts Link is required"
        )
    if transaction_link and transaction_link != receipt_link:
        raise ValueError(
            f"Ramp table {source_name}:{sheet_name} logical row {logical_row} "
            "Transaction Link must exactly match Receipts Link"
        )
    transaction_id = canonical.get("external_id", "")
    canonical = {
        field: value
        for field, value in canonical.items()
        if field not in _AUDIT_ONLY_FIELDS
    }
    raw = {
        header: _raw_text(values[index] if index < len(values) else "")
        for index, header in enumerate(headers)
        if header
    }
    raw_pairs = [
        [
            header,
            _raw_text(values[index] if index < len(values) else ""),
        ]
        for index, header in enumerate(headers)
    ]
    identity = {field: canonical.get(field, "") for field in _FINGERPRINT_FIELDS}
    fingerprint = _ordered_object_sha256(identity)
    canonical_content = {
        "identity_version": RAMP_IDENTITY_VERSION,
        "canonical": canonical,
    }
    return CanonicalRampRow(
        form_key=form_key,
        canonical=canonical,
        raw_headers=list(headers),
        raw_values=raw,
        raw_ordered_pairs=raw_pairs,
        source_name=source_name,
        sheet_name=sheet_name,
        logical_row=logical_row,
        transaction_id=transaction_id,
        transaction_parent_hash=_raw_sha256(receipt_link),
        canonical_fingerprint=fingerprint,
        raw_row_hash=_sha256([RAMP_RAW_ROW_HASH_VERSION, raw_pairs]),
        canonical_content_hash=_sha256(canonical_content),
    )


def _require_form_key(value: str) -> str:
    clean = _text(value).casefold()
    if clean not in RAMP_FORM_KEYS:
        raise ValueError(
            "Ramp form_key must be other_ramp or construction_ramp"
        )
    return clean


def _normalize_field(field: str, value: Any) -> str:
    text = _text(value)
    if not text:
        return ""
    if field in {"amount", "statement_amount"}:
        try:
            number = Decimal(text.replace(",", "").replace("$", ""))
        except InvalidOperation:
            return text
        return format(number.normalize(), "f")
    if field.endswith("_date"):
        for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d"):
            try:
                return datetime.strptime(text.split()[0], pattern).date().isoformat()
            except ValueError:
                continue
    if field == "has_receipt":
        return text.casefold()
    return text


def _sha256(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _ordered_object_sha256(value: dict[str, str]) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _raw_sha256(value: str) -> str:
    return hashlib.sha256(_text(value).encode("utf-8")).hexdigest()


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _raw_text(value: Any) -> str:
    return str(value if value is not None else "")

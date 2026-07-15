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
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

RAMP_ALIAS_VERSION = "ramp.headers.v1"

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

_IDENTITY_FIELDS = (
    "transaction_id",
    "transaction_date",
    "accounting_date",
    "amount",
    "merchant_name",
    "merchant_description",
    "user",
    "user_uuid",
    "card_last_4",
    "memo",
    "line_memo",
    "project",
    "project_id",
    "category",
    "category_id",
    "cost_code_id",
    "cost_code",
    "ramp_entity",
    "entity_id",
    "ramp_department",
    "department_id",
    "ramp_location",
    "location_id",
)

_RAMP_UUID_RE = re.compile(
    r"(?i)(?:ramp[.:/-])?([0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})"
)


@dataclass
class CanonicalRampRow:
    canonical: dict[str, str]
    raw_headers: list[str]
    raw_values: dict[str, str]
    source_name: str
    sheet_name: str
    logical_row: int
    transaction_id: str
    line_fingerprint: str
    content_hash: str
    occurrence_ordinal: int = 0

    @property
    def record_key(self) -> str:
        if self.occurrence_ordinal <= 0:
            raise RuntimeError("Ramp occurrence ordinal was not assigned")
        return (
            f"ramp:line:{self.line_fingerprint}:"
            f"occ:{self.occurrence_ordinal}"
        )

    def transformer_values(self) -> list[str]:
        return [self.canonical.get(_TRANSFORMER_TO_CANONICAL[item], "") for item in RAMP_TRANSFORMER_HEADERS]

    def provenance_payload(self) -> dict[str, Any]:
        return {
            "schema_version": RAMP_ALIAS_VERSION,
            "canonical": dict(self.canonical),
            "raw_headers": list(self.raw_headers),
            "raw_values": dict(self.raw_values),
            "provenance": {
                "source_name": self.source_name,
                "sheet_name": self.sheet_name,
                "logical_row": self.logical_row,
            },
            "transaction_id": self.transaction_id,
            "line_fingerprint": self.line_fingerprint,
            "occurrence_ordinal": self.occurrence_ordinal,
            "content_hash": self.content_hash,
        }


@dataclass(frozen=True)
class RampParseReport:
    source_columns: tuple[str, ...]
    matched_columns: dict[str, str]
    unknown_columns: tuple[str, ...]
    missing_columns: tuple[str, ...]
    input_tables: tuple[str, ...]


def parse_ramp_artifact(path: str, *, extract_dir: str) -> tuple[list[CanonicalRampRow], RampParseReport]:
    tables = _artifact_tables(path, extract_dir=extract_dir)
    rows: list[CanonicalRampRow] = []
    all_headers: list[str] = []
    matched: dict[str, str] = {}
    unknown: set[str] = set()
    table_names: list[str] = []
    for source_name, sheet_name, headers, values in tables:
        mapping, table_unknown, missing = _header_mapping(headers)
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
                )
            )
    if not rows:
        raise ValueError("Ramp import parsed 0 logical rows")
    _assign_occurrence_ordinals(rows)
    return rows, RampParseReport(
        source_columns=tuple(all_headers),
        matched_columns=matched,
        unknown_columns=tuple(sorted(unknown)),
        missing_columns=(),
        input_tables=tuple(table_names),
    )


def _artifact_tables(
    path: str, *, extract_dir: str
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
                out.extend(_single_artifact_tables(target, source_name=info.filename))
        return out
    return _single_artifact_tables(path, source_name=os.path.basename(path))


def _single_artifact_tables(
    path: str, *, source_name: str
) -> list[tuple[str, str, list[str], list[list[Any]]]]:
    suffix = Path(path).suffix.casefold()
    if suffix == ".csv":
        values = _read_csv(path)
        if not values:
            raise ValueError(f"Ramp table {source_name} is empty")
        return [(source_name, "Ramp", [_text(item) for item in values[0]], values[1:])]
    if suffix not in {".xlsx", ".xlsm"}:
        raise ValueError(f"unsupported Ramp file type: {suffix}")
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet_names = ["Ramp"] if "Ramp" in wb.sheetnames else list(wb.sheetnames)
        out = []
        for sheet_name in sheet_names:
            values = [list(row) for row in wb[sheet_name].iter_rows(values_only=True)]
            if not values or not any(_text(item) for item in values[0]):
                continue
            out.append((source_name, sheet_name, [_text(item) for item in values[0]], values[1:]))
        if not out:
            raise ValueError(f"Ramp workbook {source_name} contains no table")
        return out
    finally:
        wb.close()


def _read_csv(path: str) -> list[list[str]]:
    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "gbk"):
        try:
            with open(path, encoding=encoding, newline="") as stream:
                return [list(row) for row in csv.reader(stream)]
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(f"unable to identify Ramp CSV encoding: {last_error}")


def _header_mapping(
    headers: list[str],
) -> tuple[dict[str, tuple[int, ...]], tuple[str, ...], tuple[str, ...]]:
    cleaned = [_text(header) for header in headers]
    duplicates = sorted(header for header, count in Counter(cleaned).items() if header and count > 1)
    if duplicates:
        raise ValueError("Ramp table has duplicate headers: " + ", ".join(duplicates))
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
    canonical["transaction_id"] = _transaction_id(
        canonical.get("external_id", ""), receipt_link, transaction_link
    )
    if canonical["transaction_id"] and not canonical.get("external_id"):
        canonical["external_id"] = canonical["transaction_id"]
    raw = {
        header: _text(values[index] if index < len(values) else "")
        for index, header in enumerate(headers)
        if header
    }
    identity = {field: canonical.get(field, "") for field in _IDENTITY_FIELDS}
    fingerprint = _sha256(identity)
    content = {
        "canonical": canonical,
        "unmapped": {
            header: value
            for header, value in raw.items()
            if not any(header in aliases for aliases in RAMP_HEADER_ALIASES.values())
        },
    }
    return CanonicalRampRow(
        canonical=canonical,
        raw_headers=list(headers),
        raw_values=raw,
        source_name=source_name,
        sheet_name=sheet_name,
        logical_row=logical_row,
        transaction_id=canonical["transaction_id"],
        line_fingerprint=fingerprint,
        content_hash=_sha256(content),
    )


def _assign_occurrence_ordinals(rows: list[CanonicalRampRow]) -> None:
    grouped: dict[str, list[CanonicalRampRow]] = defaultdict(list)
    for row in rows:
        grouped[row.line_fingerprint].append(row)
    for members in grouped.values():
        members.sort(
            key=lambda row: (
                row.content_hash,
                json.dumps(row.canonical, ensure_ascii=False, sort_keys=True),
                row.source_name.casefold(),
                row.sheet_name.casefold(),
                row.logical_row,
            )
        )
        for ordinal, row in enumerate(members, start=1):
            row.occurrence_ordinal = ordinal


def _transaction_id(external_id: str, *links: str) -> str:
    clean = _text(external_id)
    if clean:
        return clean
    for link in links:
        match = _RAMP_UUID_RE.search(_text(link))
        if match:
            return "ramp." + match.group(1).casefold()
    return ""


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


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()

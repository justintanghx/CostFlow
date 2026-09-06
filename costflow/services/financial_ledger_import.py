"""Local-only, range-bound Excel ledger parsing; never evaluates formulas."""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from costflow.services.financial_ledger import PaymentLine, identifier, money
from costflow.services.financial_ledger_limits import (
    MAX_LEDGER_MAPPINGS,
    MAX_LEDGER_SCAN_ROWS,
    LedgerCapacityError,
    check_ledger_fields,
    check_ledger_rows,
)

LEDGER_FIELDS = (
    "ledger_type", "payment_date", "raw_amount", "category", "category2", "payee",
    "flow_no", "bank_card", "other", "other2",
)
OPTIONAL_CODE_FIELD = "raw_cost_code"


@dataclass(frozen=True, slots=True)
class SheetMapping:
    sheet: str
    start_row: int
    end_row: int
    columns: dict[str, int]


@dataclass(frozen=True, slots=True)
class ParsedLedger:
    file_name: str
    file_sha256: str
    mappings: tuple[SheetMapping, ...]
    lines: tuple[PaymentLine, ...]
    blank_rows: int


def _raw(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return "" if value is None else str(value)


def payment_date(value, *, epoch=None):
    if value is None or str(value).strip() == "":
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and epoch is not None:
        from openpyxl.utils.datetime import from_excel

        parsed = from_excel(value, epoch=epoch)
        if isinstance(parsed, datetime):
            return parsed.date().isoformat()
        raise ValueError("payment date is not an Excel date")
    text = str(value).strip()
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y%m%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise ValueError("payment date requires review")


def parse_ledger_file(path, mappings, *, cancelled=lambda: False):
    from openpyxl import load_workbook

    path = Path(path)
    mappings = tuple(mappings)
    if not mappings:
        raise ValueError("select a worksheet and detail row range")
    if any(not 1 <= item.start_row <= item.end_row <= 1048576 for item in mappings):
        raise ValueError("invalid inclusive Excel detail row range")
    if len(mappings) > MAX_LEDGER_MAPPINGS or sum(item.end_row - item.start_row + 1 for item in mappings) > MAX_LEDGER_SCAN_ROWS:
        raise LedgerCapacityError("select at most 64 worksheet ranges and 200000 source rows in total")
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError("save the ledger as an Excel .xlsx workbook")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            if cancelled():
                raise InterruptedError("ledger import cancelled")
            digest.update(chunk)
    cached = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    formulas = None
    try:
        formulas = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        lines, blank_count = [], 0
        seen_rows = set()
        for mapping in mappings:
            if mapping.sheet not in cached.sheetnames:
                raise ValueError("selected worksheet no longer exists")
            columns = dict(mapping.columns)
            if not columns.get("raw_amount"):
                raise ValueError("payment amount column is required")
            if set(columns) - {*LEDGER_FIELDS, OPTIONAL_CODE_FIELD}:
                raise ValueError("unknown ledger mapping field")
            if any(isinstance(column, bool) or not isinstance(column, int)
                   or not 1 <= column <= 16384 for column in columns.values()):
                raise ValueError("mapped columns must be Excel column indices")
            max_column = max(columns.values())
            bounds = dict(min_row=mapping.start_row, max_row=mapping.end_row, max_col=max_column)
            for row_number, (values, source_cells) in enumerate(zip(
                cached[mapping.sheet].iter_rows(**bounds),
                formulas[mapping.sheet].iter_rows(**bounds), strict=True,
            ), mapping.start_row):
                if cancelled():
                    raise InterruptedError("ledger import cancelled")
                row_key = (mapping.sheet, row_number)
                if row_key in seen_rows:
                    raise ValueError("worksheet detail ranges overlap")
                seen_rows.add(row_key)
                if all(source_cells[column - 1].value is None or str(source_cells[column - 1].value).strip() == ""
                       for column in columns.values()):
                    blank_count += 1
                    continue
                check_ledger_rows(len(lines) + 1)
                parsed, raw, issues = {}, {}, []
                for field, column in columns.items():
                    cell, source_cell = values[column - 1], source_cells[column - 1]
                    raw[field] = _raw(source_cell.value)
                    if source_cell.data_type == "f" and cell.value is None:
                        issues.append(f"{field}:formula_result_missing")
                    if cell.data_type == "e":
                        issues.append(f"{field}:excel_error")
                    try:
                        if field == "raw_amount":
                            parsed[field] = str(money(cell.value))
                        elif field in {"flow_no", "bank_card"}:
                            parsed[field] = identifier(cell.value, number_format=source_cell.number_format)
                        elif field == "payment_date":
                            parsed[field] = payment_date(cell.value, epoch=cached.epoch)
                        else:
                            parsed[field] = _raw(cell.value).strip()
                    except (ValueError, OverflowError):
                        parsed[field] = _raw(cell.value)
                        issues.append(f"{field}:invalid_value")
                summary_text = " ".join(str(parsed.get(key) or "") for key in ("ledger_type", "payee", "other", "other2"))
                if re.search(r"\b(?:grand\s+total|subtotal|total)\b|合计|总计|小计", summary_text, re.I):
                    issues.append("possible_summary_row")
                line = PaymentLine(
                    line_id=uuid.uuid4().hex, sheet=mapping.sheet, row_number=row_number,
                    raw_values=raw, issues=tuple(dict.fromkeys(issues)), **parsed,
                )
                check_ledger_fields(asdict(line))
                lines.append(line)
        return ParsedLedger(path.name, digest.hexdigest(), mappings, tuple(lines), blank_count)
    finally:
        cached.close()
        if formulas is not None:
            formulas.close()

"""Bounded XLSX acquisition for budget scans and explicitly selected imports.

Only one worksheet's sparse cells/formula state is resident. A scan retains
diagnostics, while an import retains at most eight explicitly selected grids.
No source file is repaired, saved, executed, or resolved over the network.
"""

from __future__ import annotations

import hashlib
import json
import math
import posixpath
import re
import threading
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from xml.parsers import expat

from openpyxl.cell.read_only import ReadOnlyCell
from openpyxl.formula.translate import Translator
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries
from openpyxl.utils.datetime import from_excel, from_ISO8601

from .cost_code_utils import looks_like_cost_code, normalise_cost_code
from .project_budget_import import _match_budget_columns
from .project_budget_workbook import (
    _TOKEN_RE,
    _cell_style,
    _fmt_cell_value,
    _parse_freeze,
    _SheetFormulaCalc,
)

NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
TAG = "{" + NS["s"] + "}"
BUDGET_READER_VERSION = "2026-11-06.bounded.1"
# A separate budget profile, never the default for other import families.
BUDGET_ARCHIVE_LIMITS = {
    "expanded_bytes": 128 * 1024 * 1024,
    "ratio": 100,
    "sheets": 128,
    "rows": 100_000,
    "columns": 128,
    "seconds": 30,
}
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_GRID_CELLS = 4_000_000
MAX_SHEET_CELLS = 250_000
MAX_SELECTED_CELLS = 500_000
MAX_SELECTED_SHEETS = 8
MAX_PARSED_BYTES = 24 * 1024 * 1024
MAX_SCAN_REPORT_BYTES = 32 * 1024 * 1024
MAX_SCAN_SECONDS = 180
_PARSER_SLOT = threading.BoundedSemaphore(1)


class BudgetScanCancelled(RuntimeError):
    """Stop local discovery without creating or changing an import request."""


def _cancel_check(cancelled):
    if cancelled is not None and cancelled():
        raise BudgetScanCancelled("budget_scan_cancelled")


def _bounded_json_size(value, remaining):
    size = 0
    for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(value):
        size += len(chunk.encode("utf-8"))
        if size > remaining:
            raise ValueError("budget_selected_payload_limit")
    return size


@contextmanager
def budget_reader_slot():
    if not _PARSER_SLOT.acquire(blocking=False):
        raise ValueError("budget_parser_busy_retry")
    try:
        yield
    finally:
        _PARSER_SLOT.release()


def _xml(data):
    """Reject DTD/entities and bound nodes/depth before allocating an XML tree."""
    parser = expat.ParserCreate()
    nodes = depth = 0

    def start(_name, _attrs):
        nonlocal nodes, depth
        nodes += 1
        depth += 1
        if nodes > 300_000 or depth > 64:
            raise ValueError("budget_xml_structure_limit")

    def end(_name):
        nonlocal depth
        depth -= 1

    def forbidden(*_args):
        raise ValueError("budget_xml_entities_not_allowed")

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.StartDoctypeDeclHandler = forbidden
    parser.EntityDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    try:
        parser.Parse(data, True)
        return ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError) as exc:
        raise ValueError("budget_invalid_xml") from exc


def inspect_budget_workbook(path, *, cancelled=None):
    """Preflight coordinates and ZIP metadata before openpyxl or dense allocation."""
    if Path(path).stat().st_size > 50 * 1024 * 1024:
        raise ValueError("budget_upload_size_limit")
    started = time.monotonic()
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [i.filename for i in infos]
        if len(infos) > 512 or len(names) != len(set(names)):
            raise ValueError("budget_archive_member_limit")
        expanded = sum(i.file_size for i in infos)
        compressed = sum(i.compress_size for i in infos)
        if expanded > BUDGET_ARCHIVE_LIMITS["expanded_bytes"] or (
            compressed and expanded / compressed > 100
        ):
            raise ValueError("budget_archive_expansion_limit")
        shapes = {}
        metadata = {}
        total_rows = cells = 0
        for info in infos:
            _cancel_check(cancelled)
            if (
                info.flag_bits & 1
                or info.file_size > MAX_MEMBER_BYTES
                or len(info.filename) > 255
                or "\\" in info.filename
                or PurePosixPath(info.filename).is_absolute()
                or ".." in PurePosixPath(info.filename).parts
            ):
                raise ValueError("budget_archive_member_limit")
            if not info.filename.endswith((".xml", ".rels")):
                continue
            root = _xml(archive.read(info))
            if info.filename.endswith(".rels"):
                for rel in root:
                    if rel.attrib.get("TargetMode", "").casefold() == "external":
                        target = rel.attrib.get("Target", "")
                        if not (
                            rel.attrib.get("Type", "").endswith("/hyperlink")
                            and target.partition(":")[0].casefold() in {"https", "http"}
                        ):
                            raise ValueError("budget_external_package_relationship")
            if info.filename in {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"}:
                metadata[info.filename] = root
            if re.fullmatch(r"xl/worksheets/[^/]+\.xml", info.filename):
                nr = nc = 0
                for cell in root.iter(TAG + "c"):
                    r, c = coordinate_to_tuple(cell.attrib.get("r", "A1"))
                    nr, nc = max(nr, r), max(nc, c)
                for merge in root.iter(TAG + "mergeCell"):
                    _c1, _r1, c2, r2 = range_boundaries(merge.attrib["ref"])
                    nr, nc = max(nr, r2), max(nc, c2)
                if nr > 10_000 or nc > 128 or nr * nc > MAX_SHEET_CELLS:
                    raise ValueError("budget_sheet_coordinate_limit")
                total_rows += nr
                cells += nr * nc
                if total_rows > 100_000 or cells > MAX_GRID_CELLS or len(shapes) >= 128:
                    raise ValueError("budget_workbook_shape_limit")
                shapes[info.filename] = (nr, nc)
            if time.monotonic() - started > BUDGET_ARCHIVE_LIMITS["seconds"]:
                raise ValueError("budget_archive_inspection_timeout")
        if "xl/workbook.xml" not in metadata or "xl/_rels/workbook.xml.rels" not in metadata:
            raise ValueError("budget_workbook_metadata_missing")
        relationships = {
            r.attrib["Id"]: r.attrib["Target"] for r in metadata["xl/_rels/workbook.xml.rels"]
        }
        sheets = []
        for sheet in metadata["xl/workbook.xml"].find("s:sheets", NS):
            rid = sheet.attrib[
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            ]
            target = relationships[rid]
            part = (
                target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
            )
            if part not in shapes:
                raise ValueError("budget_unsupported_sheet_relationship")
            nr, nc = shapes[part]
            sheets.append(
                {
                    "sheet_name": sheet.attrib["name"],
                    "state": sheet.attrib.get("state", "visible"),
                    "path": part,
                    "rows": nr,
                    "columns": nc,
                }
            )
        if len({s["sheet_name"].casefold() for s in sheets}) != len(sheets):
            raise ValueError("budget_duplicate_sheet_name")
    with open(path, "rb") as source:
        sha256 = hashlib.file_digest(source, "sha256").hexdigest()
    return {
        "sha256": sha256,
        "expanded_bytes": expanded,
        "sheets": sheets,
        "rows": total_rows,
        "grid_cells": cells,
    }


def validate_budget_selection(mapping):
    if not isinstance(mapping, dict) or set(mapping) != {"file_sha256", "sheets"}:
        raise ValueError("budget_selection_invalid")
    if not re.fullmatch(r"[0-9a-f]{64}", str(mapping["file_sha256"])):
        raise ValueError("budget_selection_invalid_hash")
    sheets = mapping["sheets"]
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= MAX_SELECTED_SHEETS:
        raise ValueError("budget_selection_sheet_limit")
    for row in sheets:
        if not isinstance(row, dict) or set(row) != {
            "sheet_name",
            "project_id",
            "budget_column",
            "summary_row",
        }:
            raise ValueError("budget_selection_invalid_sheet")
        if any(
            not isinstance(row[k], str) or not row[k].strip() or len(row[k]) > 255
            for k in ("sheet_name", "project_id")
        ):
            raise ValueError("budget_selection_invalid_identity")
        if any(type(row[k]) is not int or row[k] < 1 for k in ("budget_column", "summary_row")):
            raise ValueError("budget_selection_invalid_coordinate")
    if len({r["sheet_name"] for r in sheets}) != len(sheets):
        raise ValueError("budget_selection_duplicate_sheet")
    if len({r["project_id"] for r in sheets}) != len(sheets):
        raise ValueError("budget_selection_duplicate_project")
    return sheets


class _SparseSheet:
    def __init__(self, cells):
        self.cells = cells

    def cell(self, row, column):
        return SimpleNamespace(value=self.cells.get((row, column)))


class _BoundedCalc(_SheetFormulaCalc):
    def __init__(self, cached, raw, deadline, cancelled=None):
        super().__init__(_SparseSheet(cached), _SparseSheet(raw))
        self.calls = self.depth = 0
        self.exhausted = False
        self.deadline = deadline
        self.raw, self.cached = raw, cached
        self.errors, self.stack = {}, []
        self.nonblank_inputs = set()
        self.cancelled = cancelled
        self.was_cancelled = False

    def _formula_issue(self, text):
        if not text[1:].strip():
            return "empty_formula"
        if "!" in text:
            return "unsupported_external_or_cross_sheet_reference"
        depth, quoted = 0, False
        for ch in text[1:]:
            if ch == '"':
                quoted = not quoted
            elif not quoted:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif depth == 0 and ch in "=<>":
                    return "non_numeric_comparison_check"
        expression, pos = text[1:], 0
        while pos < len(expression):
            match = _TOKEN_RE.match(expression, pos)
            if match is None:
                return None if not expression[pos:].strip() else "unsupported_formula_syntax"
            if match.lastgroup == "func" and match.group("func").upper() not in {
                "SUM",
                "AVERAGE",
                "MIN",
                "MAX",
                "ROUND",
                "ROUNDUP",
                "ABS",
                "IFERROR",
                "IFNA",
            }:
                return "unsupported_formula_function"
            pos = match.end()
        return None

    def value(self, r, c):
        key = (r, c)
        parent = self.stack[-1] if self.stack else None
        self.stack.append(key)
        self.calls += 1
        self.depth += 1
        try:
            if self.calls % 1024 == 0 and self.cancelled is not None and self.cancelled():
                self.was_cancelled = True
            if self.was_cancelled:
                raise BudgetScanCancelled("budget_scan_cancelled")
            if (
                self.calls > 1_000_000
                or self.depth > 64
                or self.calls % 1024 == 0
                and time.monotonic() > self.deadline
            ):
                self.exhausted = True
            if self.exhausted:
                raise ValueError("budget_formula_resource_limit")
            source = self.raw.get(key)
            if key in self._busy:
                self.errors[key] = "circular_formula_reference"
            if isinstance(source, str) and source.startswith("=") and self.cached.get(key) is None:
                issue = self._formula_issue(source)
                if issue:
                    self.errors[key] = issue
            cached = self.cached.get(key)
            if isinstance(cached, str) and cached.startswith(
                ("#REF!", "#VALUE!", "#DIV/0!", "#N/A", "#NAME?", "#NUM!")
            ):
                self.errors[key] = "source_formula_error"
            result = None if key in self.errors else super().value(r, c)
            if self.was_cancelled:
                raise BudgetScanCancelled("budget_scan_cancelled")
            if isinstance(result, (int, float)) and not math.isfinite(result):
                self.errors[key] = "non_finite_formula_result"
            if (
                result is None
                and isinstance(source, str)
                and source.startswith("=")
                and key not in self.errors
                and (
                    key in self.nonblank_inputs
                    or any(m.lastgroup == "num" for m in _TOKEN_RE.finditer(source[1:]))
                )
            ):
                self.errors[key] = "unresolved_scalar_arithmetic"
            # The legacy calculator catches evaluation exceptions. A sticky
            # limit must propagate out through every ancestor, never become blank.
            if self.exhausted:
                raise ValueError("budget_formula_resource_limit")
            if key in self.errors:
                self._cache[key] = None
                if parent is not None:
                    self.errors[parent] = "depends_on_unresolved_formula"
                return None
            if result is not None and result != "" and parent is not None:
                self.nonblank_inputs.add(parent)
            return result
        finally:
            self.depth -= 1
            self.stack.pop()


def _header(values, budget_column=None, *, allow_ambiguous=False):
    anchor = None
    matches = {}
    end = 0
    amounts = {}
    for i, row in enumerate(values[:32]):
        found = _match_budget_columns(row)
        if "cost_code" in found and anchor is None:
            anchor, end, matches = i, i, dict(found)
        if anchor is not None and anchor <= i <= anchor + 2:
            if any(looks_like_cost_code(normalise_cost_code(v)) for v in row):
                break
            if found:
                end = i
                for field, match in found.items():
                    matches.setdefault(field, match)
            for c, label in enumerate(row):
                if str(label).strip().casefold() in {
                    "cost estimate",
                    "current budget",
                    "total budget",
                } or "budget" in _match_budget_columns([label]):
                    amounts[c] = str(label)
                    end = max(end, i)
    if anchor is None:
        return None
    if budget_column is None:
        if len(amounts) > 1 and not allow_ambiguous:
            raise ValueError("budget_amount_column_selection_required")
        chosen = next(iter(amounts), None) if len(amounts) == 1 else None
    else:
        chosen = budget_column - 1
        if chosen not in amounts:
            raise ValueError("budget_selected_column_not_a_budget_header")
    mapping = {str(m.source_index): key for key, m in matches.items() if key != "budget"}
    if chosen is not None:
        mapping[str(chosen)] = "budget"
    original = [
        " / ".join(
            dict.fromkeys(
                str(values[r][c]).strip()
                for r in range(anchor, end + 1)
                if c < len(values[r]) and str(values[r][c]).strip()
            )
        )
        for c in range(max(map(len, values[anchor : end + 1]), default=0))
    ]
    return {
        "header_row_number": end + 1,
        "header_start_row": anchor + 1,
        "column_label_map": mapping,
        "original_columns": original,
        "amount_columns": {str(c + 1): label for c, label in amounts.items()},
    }


def iter_budget_grids(path, inspection, *, selected=None, with_styles=True, cancelled=None):
    """Yield original-layout grids with one sparse worksheet/formula cache at a time."""
    import openpyxl

    deadline = time.monotonic() + MAX_SCAN_SECONDS
    _cancel_check(cancelled)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        shared_strings = wb.worksheets[0]._shared_strings if wb.worksheets else []
        style_cache = {}
        with zipfile.ZipFile(path) as archive:
            for meta in inspection["sheets"]:
                _cancel_check(cancelled)
                if selected is not None and meta["sheet_name"] not in selected:
                    continue
                root = _xml(archive.read(meta["path"]))
                ws = wb[meta["sheet_name"]]
                raw, cached, formats, styles, formulas, shared = {}, {}, {}, {}, {}, {}
                for cell in root.iter(TAG + "c"):
                    f = cell.find("s:f", NS)
                    if f is not None and f.attrib.get("t") == "shared" and f.text:
                        shared[f.attrib["si"]] = Translator("=" + f.text, origin=cell.attrib["r"])
                for cell in root.iter(TAG + "c"):
                    key = coordinate_to_tuple(cell.attrib["r"])
                    kind = cell.attrib.get("t", "n")
                    v, f = cell.find("s:v", NS), cell.find("s:f", NS)
                    value = v.text if v is not None else None
                    style_id = int(cell.attrib.get("s", "0"))
                    styled = ReadOnlyCell(ws, key[0], key[1], None, style_id=style_id)
                    if kind == "s" and value is not None:
                        value = shared_strings[int(value)]
                    elif kind == "inlineStr":
                        value = "".join(cell.find("s:is", NS).itertext())
                    elif kind == "b" and value is not None:
                        value = value == "1"
                    elif kind == "d" and value is not None:
                        value = from_ISO8601(value)
                    elif kind not in {"str", "e"} and value is not None:
                        value = float(value)
                        if not math.isfinite(value):
                            raise ValueError("budget_nonfinite_value")
                        if is_date_format(styled.number_format):
                            value = from_excel(value, wb.epoch)
                    cached[key] = value
                    if f is not None:
                        formula = "=" + str(f.text or "")
                        if f.attrib.get("t") == "shared":
                            formula = shared[f.attrib["si"]].translate_formula(cell.attrib["r"])
                        if len(formula) > 8192:
                            raise ValueError("budget_formula_length_limit")
                        formulas[key] = formula
                        # An uncached array/data-table formula is not a scalar
                        # expression. Keep its source text for review, never
                        # execute IMPORTRANGE or invent values for its output.
                        raw[key] = (
                            formula
                            if f.attrib.get("t", "normal") in {"normal", "shared"}
                            else "=__UNSUPPORTED_FORMULA_TYPE__"
                        )
                    elif value is not None:
                        if isinstance(value, str) and len(value) > 32767:
                            raise ValueError("budget_cell_text_limit")
                        raw[key] = value
                    formats[key] = styled.number_format
                    if with_styles:
                        if style_id not in style_cache:
                            style_cache[style_id] = _cell_style(styled)
                        if style_cache[style_id]:
                            styles[f"{key[0] - 1},{key[1] - 1}"] = style_cache[style_id]
                nr, nc = meta["rows"], meta["columns"]
                merges = []
                for merge in root.iter(TAG + "mergeCell"):
                    c1, r1, c2, r2 = range_boundaries(merge.attrib["ref"])
                    merges.append([r1 - 1, c1 - 1, r2 - 1, c2 - 1])
                    for r in range(r1, r2 + 1):
                        for c in range(c1, c2 + 1):
                            if (r, c) != (r1, c1):
                                raw.pop((r, c), None)
                                cached.pop((r, c), None)
                calc = _BoundedCalc(cached, raw, deadline, cancelled=cancelled)
                values = [[""] * nc for _ in range(nr)]
                no_value = []
                for (r, c), _value in raw.items():
                    computed = calc.value(r, c)
                    values[r - 1][c - 1] = _fmt_cell_value(computed, formats.get((r, c), ""))
                    if (r, c) in formulas and computed is None:
                        no_value.append({"row": r, "column": c, "formula": formulas[(r, c)]})
                outline = [0] * nr
                for row in root.iter(TAG + "row"):
                    r = int(row.attrib.get("r", "1"))
                    if 0 < r <= nr:
                        outline[r - 1] = int(row.attrib.get("outlineLevel", "0"))
                widths = [0.0] * nc
                for col in root.iter(TAG + "col"):
                    for c in range(int(col.attrib["min"]), min(nc, int(col.attrib["max"])) + 1):
                        widths[c - 1] = float(col.attrib.get("width", "0"))
                pane = root.find("s:sheetViews/s:sheetView/s:pane", NS)
                fr, fc = (
                    _parse_freeze(pane.attrib.get("topLeftCell")) if pane is not None else (0, 0)
                )
                grid = {
                    "values": values,
                    "styles": styles,
                    "merges": merges,
                    "col_widths": widths,
                    "freeze_row": fr,
                    "freeze_col": fc,
                    "outline": outline,
                    "recog_merges": [],
                    "n_rows": nr,
                    "n_cols": nc,
                }
                if time.monotonic() > deadline:
                    raise ValueError("budget_scan_timeout")
                yield (
                    meta,
                    grid,
                    {
                        "formulas": formulas,
                        "no_value": no_value,
                        "formula_calls": calc.calls,
                        "formula_errors": [
                            {
                                "row": r,
                                "column": c,
                                "reason": reason,
                                "formula": formulas.get((r, c), str(raw.get((r, c), ""))),
                            }
                            for (r, c), reason in calc.errors.items()
                        ],
                    },
                )
                del root, raw, cached, formats, styles, formulas, values, grid, calc
    finally:
        wb.close()


def parse_budget_workbook(path, filename, selection=None):
    """Build only bounded selected versions; large/multi-amount files require a plan."""
    with budget_reader_slot():
        inspection = inspect_budget_workbook(path)
        choices = validate_budget_selection(selection) if selection is not None else None
        if choices is not None and selection["file_sha256"] != inspection["sha256"]:
            raise ValueError("budget_selection_file_changed")
        if choices is None and len(inspection["sheets"]) > MAX_SELECTED_SHEETS:
            raise ValueError(
                "budget_sheet_selection_required: select at most 8 exact sheets with file hash, project, amount column and summary row"
            )
        by_name = {r["sheet_name"]: r for r in (choices or [])}
        known = {s["sheet_name"] for s in inspection["sheets"]}
        if not set(by_name).issubset(known):
            raise ValueError("budget_selected_sheet_missing")
        selected_cells = sum(
            s["rows"] * s["columns"]
            for s in inspection["sheets"]
            if choices is None or s["sheet_name"] in by_name
        )
        if selected_cells > MAX_SELECTED_CELLS:
            raise ValueError("budget_selected_cells_limit")
        result, encoded = [], 0
        for meta, grid, formula in iter_budget_grids(
            path, inspection, selected=set(by_name) if choices else None
        ):
            choice = by_name.get(meta["sheet_name"])
            header = _header(grid["values"], choice["budget_column"] if choice else None)
            if header is None:
                if choice:
                    raise ValueError("budget_selected_sheet_header_missing")
                continue
            if "budget" not in header["column_label_map"].values():
                raise ValueError("budget_amount_column_selection_required")
            row = {
                "file_name": filename,
                "sheet_name": meta["sheet_name"],
                "project_hint": choice["project_id"] if choice else meta["sheet_name"],
                "grid": grid,
                "header_row_number": header["header_row_number"],
                "original_columns": header["original_columns"],
                "column_label_map": header["column_label_map"],
            }
            if choice:
                summary = choice["summary_row"] - 1
                col = choice["budget_column"] - 1
                if not header["header_row_number"] <= summary < len(grid["values"]):
                    raise ValueError("budget_selected_summary_invalid")
                amount = grid["values"][summary][col]
                if not str(amount).strip():
                    raise ValueError("budget_selected_summary_missing")
                try:
                    numeric = float(str(amount).replace(",", "").replace("$", ""))
                except ValueError as exc:
                    raise ValueError("budget_selected_summary_not_numeric") from exc
                if not math.isfinite(numeric):
                    raise ValueError("budget_selected_summary_not_numeric")
                code_col = int(
                    next(
                        k for k, field in header["column_label_map"].items() if field == "cost_code"
                    )
                )

                def diagnostic_check(
                    error, grid=grid, summary=summary, code_col=code_col, header=header
                ):
                    cells = grid["values"][error["row"] - 1]
                    return (
                        error["reason"] == "non_numeric_comparison_check"
                        and error["row"] != summary + 1
                        and not str(cells[code_col]).strip()
                        and all(
                            not str(cells[int(k)]).strip()
                            for k, field in header["column_label_map"].items()
                            if field in {"item", "description", "quantity", "unit_price"}
                        )
                    )

                if any(
                    v["column"] == col + 1
                    and header["header_row_number"] < v["row"] <= summary + 1
                    and not diagnostic_check(v)
                    for v in formula["formula_errors"]
                ):
                    raise ValueError("budget_selected_amount_formula_unresolved")
                row["validated_summary_row"] = summary
            encoded += _bounded_json_size(row, MAX_PARSED_BYTES - encoded)
            result.append(row)
        with open(path, "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != inspection["sha256"]:
                raise ValueError("budget_selection_file_changed")
        return result


def scan_budget_workbook(path, *, cancelled=None):
    """Inspect every source version without choosing projects, columns or totals.

    Counts are source-layout diagnostics. A budget import writes one version
    per explicitly selected project, retaining its parent and child source cells.
    No scan count is an instruction to discard or add those overlapping scopes.
    """
    from .project_budget_workbook import auto_summary_row, leaf_detail_sum, summary_amount

    def cents(value):
        return None if value is None else str(Decimal(str(value)).quantize(Decimal("0.01")))

    with budget_reader_slot():
        inspection = inspect_budget_workbook(path, cancelled=cancelled)
        result = []
        encoded = 0
        for meta, grid, formula in iter_budget_grids(
            path, inspection, with_styles=False, cancelled=cancelled
        ):
            values = grid["values"]
            header = _header(values, allow_ambiguous=True)
            record = {
                **{k: v for k, v in meta.items() if k != "path"},
                "header": header,
                "source_title_cells": values[0] if values else [],
                "formula_count": len(formula["formulas"]),
                "formula_no_value": formula["no_value"],
                "formula_errors": formula["formula_errors"],
                "entered_code_rows": 0,
                "code_levels": {},
                "repeated_codes": {},
                "amount_columns": [],
                "version_flags": [],
                "project_id": None,
                "selected_for_import": False,
            }
            title = meta["sheet_name"].casefold()
            record["version_flags"] = [
                word
                for word in ("old", "initial", "reference", "copy", "working", "template", "temp")
                if word in title
            ]
            if header is not None:
                data_start = header["header_row_number"]
                ci = int(
                    next(
                        k for k, field in header["column_label_map"].items() if field == "cost_code"
                    )
                )
                coded = [
                    (i, normalise_cost_code(row[ci]))
                    for i, row in enumerate(values)
                    if i >= data_start
                    and ci < len(row)
                    and looks_like_cost_code(normalise_cost_code(row[ci]))
                ]
                counts = Counter(code for _i, code in coded)
                record["entered_code_rows"] = len(coded)
                record["distinct_source_codes"] = len(counts)
                record["repeated_codes"] = {
                    code: [i + 1 for i, value in coded if value == code]
                    for code, count in counts.items()
                    if count > 1
                }
                levels = Counter(
                    1
                    if code.split("-")[1:] == ["00", "0000"]
                    else 2
                    if code.endswith("-0000")
                    else 3
                    for _i, code in coded
                )
                record["code_levels"] = dict(levels)
                for column, label in header["amount_columns"].items():
                    col = int(column) - 1
                    mapping = dict(header["column_label_map"])
                    mapping = {k: field for k, field in mapping.items() if field != "budget"}
                    mapping[str(col)] = "budget"
                    summary = auto_summary_row(values, col, data_start)
                    amount = summary_amount(grid, mapping, summary)
                    leaf = leaf_detail_sum(grid, mapping, data_start, summary)
                    entered = [
                        (i, code, values[i][col])
                        for i, code in coded
                        if str(values[i][col]).strip()
                    ]
                    references = []
                    for (r, c), text in formula["formulas"].items():
                        direct = re.fullmatch(r"=\$?([A-Za-z]{1,3})\$?(\d+)", text)
                        if r <= header["header_start_row"] and direct:
                            rr, cc = coordinate_to_tuple(direct.group(1) + direct.group(2))
                            if cc == col + 1 and data_start < rr <= len(values):
                                references.append(
                                    {
                                        "pointer_row": r,
                                        "pointer_column": c,
                                        "target_row": rr,
                                        "formula": text,
                                        "source_row_labels": values[r - 1],
                                        "target_value": values[rr - 1][col],
                                    }
                                )
                    record["amount_columns"].append(
                        {
                            "column": int(column),
                            "label": label,
                            "entered_coded_rows": len(entered),
                            "entered_zero_rows": sum(
                                str(v).replace("$", "").replace(",", "").strip() in {"0", "0.00"}
                                for _i, _code, v in entered
                            ),
                            "source_code_values_sha256": hashlib.sha256(
                                json.dumps(entered, ensure_ascii=False).encode()
                            ).hexdigest(),
                            "source_total_references": references,
                            "heuristic_summary_row": summary + 1 if summary >= 0 else None,
                            "heuristic_summary_amount": cents(amount),
                            "diagnostic_leaf_amount": cents(leaf),
                            "leaf_minus_heuristic_summary": cents(leaf - amount)
                            if amount is not None
                            else None,
                            "formula_no_value": [
                                v for v in formula["no_value"] if v["column"] == col + 1
                            ],
                            "source_rows": [
                                {"row": i + 1, "cost_code": code, "amount": value}
                                for i, code, value in entered
                            ],
                            "summary_row_candidates": [
                                {
                                    "row": i + 1,
                                    "amount": cells[col],
                                    "labels": [
                                        str(v)[:256]
                                        for c, v in enumerate(cells)
                                        if c != col and str(v).strip()
                                    ][:6],
                                    "formula": formula["formulas"].get((i + 1, col + 1), ""),
                                }
                                for i, cells in enumerate(values)
                                if i >= data_start
                                and not looks_like_cost_code(normalise_cost_code(cells[ci]))
                                and re.fullmatch(r"\$?-?[\d,]+(?:\.\d+)?", str(cells[col]).strip())
                            ],
                            "accepted": False,
                        }
                    )
            encoded += _bounded_json_size(record, MAX_SCAN_REPORT_BYTES - encoded)
            result.append(record)
        with open(path, "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != inspection["sha256"]:
                raise ValueError("budget_selection_file_changed")
        return {
            "file_sha256": inspection["sha256"],
            "expanded_bytes": inspection["expanded_bytes"],
            "worksheet_count": len(result),
            "budget_layout_sheets": sum(r["header"] is not None for r in result),
            "source_code_rows": sum(r["entered_code_rows"] for r in result),
            "import_record_unit": "one explicitly selected version per stable project ID",
            "selected_version_records": 0,
            "selected_project_total": None,
            "authority": "scan only; no current version, ownership or amount-column choice inferred",
            "sheets": result,
        }


def selected_budget_report(rows):
    """Explain persisted version count separately from overlapping source rows."""
    result = []
    from .project_budget_projection import budget_footer_row_roles

    for row in rows:
        values = row["grid"]["values"]
        indexes = {field: int(col) for col, field in row["column_label_map"].items()}
        codes = [
            normalise_cost_code(cells[indexes["cost_code"]])
            for cells in values[row["header_row_number"] :]
            if looks_like_cost_code(normalise_cost_code(cells[indexes["cost_code"]]))
        ]
        counts = Counter(codes)
        summary = row.get("validated_summary_row")
        footer = budget_footer_row_roles(
            values, indexes, row["header_row_number"], summary if summary is not None else -1
        )
        result.append(
            {
                "sheet_name": row["sheet_name"],
                "project_hint": row["project_hint"],
                "source_coded_rows": len(codes),
                "distinct_source_codes": len(counts),
                "repeated_codes": {code: n for code, n in counts.items() if n > 1},
                "selected_summary_row": summary + 1 if summary is not None else None,
                "selected_summary_amount": values[summary][indexes["budget"]]
                if summary is not None
                else None,
                "qualified_by_explicit_selection": summary is not None,
                "budget_column": indexes.get("budget", -1) + 1,
                "detail_start_row": row["header_row_number"] + 1,
                "detail_end_row": len(values),
                "excluded_summary_row": summary + 1 if summary is not None else None,
                "preserved_source_rows": len(values),
                "excluded_project_footer_rows": [i + 1 for i in sorted(footer)],
            }
        )
    return {
        "reader_version": BUDGET_READER_VERSION,
        "record_unit": "budget_version",
        "version_records": len(result),
        "source_coded_rows": sum(r["source_coded_rows"] for r in result),
        "rows_are_overlapping_source_scopes": True,
        "selected_sheets": result,
    }

"""Project-level budget import service for the UI redesign.

The legacy importer writes a single project/cost-code table.  This module keeps
Phase 7 separate: it scans dynamic header rows, matches project sheets through
the Project resolver, produces an import preview, then writes traceable batches
and rows into the local ``cloud_budget_*`` mirror tables.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from ..db import AuditLogDAO, Database, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID
from ..project_identity import PROVISIONAL_PREFIX, resolve_project_identity
from ..project_map import ProjectResolver
from .budget_import import ALIASES, _as_float, _as_text
from .cost_code_utils import looks_like_cost_code, normalise_cost_code

DEFAULT_HEADER_SCAN_ROWS = 64


def budget_sheet_choices(path: str) -> list[str]:
    """Display candidates after the server requests a choice; server revalidates."""
    from .project_budget_workbook import read_styled_sheets

    sheets, errors = read_styled_sheets(path, with_styles=False)
    if errors:
        raise ValueError("budget_sheet_choices_unreadable")
    choices = []
    for name, grid in sheets:
        if name == "SFH Summary":
            continue
        values = grid.get("values") or []
        if not values:
            continue
        _, matches = detect_budget_header(pd.DataFrame(values))
        if "cost_code" in matches and "budget" in matches:
            choices.append(name)
    return choices

BUDGET_FIELD_TO_COLUMN = {
    "cost_code": "scope_cost_code",
    "item": "item",
    "description": "description",
    "quantity": "quantity",
    "unit": "unit",
    "unit_price": "unit_price",
    "budget": "budget_amount",
    "remark": "remark",
}


@dataclass(frozen=True)
class BudgetColumnMatch:
    field_key: str
    source_column: str
    source_index: int


@dataclass(frozen=True)
class BudgetProjectMatch:
    sheet_name: str
    project_id: str = ""
    project_name: str = ""
    state: str = "unmatched"
    method: str = ""
    score: float = 0.0


@dataclass(frozen=True)
class BudgetPreviewSheet:
    sheet_name: str
    project: BudgetProjectMatch
    header_row_number: int = 0
    column_matches: Mapping[str, BudgetColumnMatch] = field(default_factory=dict)
    rows: tuple[Mapping[str, Any], ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class BudgetImportPreview:
    file_name: str
    file_hash: str
    sheets: tuple[BudgetPreviewSheet, ...]
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def can_import(self) -> bool:
        if self.errors:
            return False
        return bool(self.sheets) and all(
            not sheet.errors and sheet.project.project_id for sheet in self.sheets
        )


@dataclass(frozen=True)
class BudgetImportResult:
    batch_id: str
    rows_imported: int
    preview: BudgetImportPreview


class ProjectBudgetImportService:
    """Preview and commit project-level budget imports."""

    def __init__(
        self,
        db: Database,
        project_resolver: ProjectResolver | None = None,
        *,
        org_id: str = LOCAL_ORG_ID,
    ):
        self.db = db
        self.project_resolver = project_resolver
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def preview_workbook(
        self,
        path: str,
        *,
        single_project_id: str = "",
        manual_header_rows: Mapping[str, int] | None = None,
        max_header_scan_rows: int = DEFAULT_HEADER_SCAN_ROWS,
    ) -> BudgetImportPreview:
        frames, errors = _read_workbook_frames(path)
        file_hash = _file_hash(path)
        if errors:
            return BudgetImportPreview(os.path.basename(path), file_hash, (), errors=tuple(errors))
        sheets = []
        for sheet_name, frame in frames.items():
            header_row = (manual_header_rows or {}).get(sheet_name)
            sheets.append(
                self.preview_sheet(
                    sheet_name,
                    frame,
                    single_project_id=single_project_id,
                    manual_header_row=header_row,
                    max_header_scan_rows=max_header_scan_rows,
                )
            )
        warnings = []
        if single_project_id and len(sheets) > 1:
            warnings.append("Single-project import applied the confirmed project to every sheet.")
        return BudgetImportPreview(
            os.path.basename(path),
            file_hash,
            tuple(sheets),
            warnings=tuple(warnings),
        )

    def preview_sheet(
        self,
        sheet_name: str,
        raw_frame: pd.DataFrame,
        *,
        single_project_id: str = "",
        manual_header_row: int | None = None,
        max_header_scan_rows: int = DEFAULT_HEADER_SCAN_ROWS,
    ) -> BudgetPreviewSheet:
        project = self._match_project(sheet_name, single_project_id=single_project_id)
        header_row_number, column_matches = detect_budget_header(
            raw_frame,
            manual_header_row=manual_header_row,
            max_header_scan_rows=max_header_scan_rows,
        )
        errors: list[str] = []
        warnings: list[str] = []
        if not project.project_id:
            errors.append(f"Sheet {sheet_name} has no usable project name or confirmed project.")
        if header_row_number <= 0:
            errors.append(f"Sheet {sheet_name} has no recognizable budget header row.")
        if "cost_code" not in column_matches:
            errors.append("Missing required scope_cost_code / Cost Code column.")
        has_budget = "budget" in column_matches
        has_calc = "quantity" in column_matches and "unit_price" in column_matches
        if not has_budget and not has_calc:
            errors.append(
                "Missing Budget column and cannot calculate Budget from Quantity * Unit Price."
            )
        rows: list[Mapping[str, Any]] = []
        if not errors:
            data_frame = _frame_with_header(raw_frame, header_row_number)
            rows, row_errors, row_warnings = _clean_budget_rows(
                data_frame, column_matches, header_row_number
            )
            errors.extend(row_errors)
            warnings.extend(row_warnings)
        return BudgetPreviewSheet(
            sheet_name=sheet_name,
            project=project,
            header_row_number=header_row_number,
            column_matches=column_matches,
            rows=tuple(rows),
            errors=tuple(errors),
            warnings=tuple(warnings),
        )

    def commit_preview(
        self,
        preview: BudgetImportPreview,
        *,
        imported_by: str = "local",
    ) -> BudgetImportResult:
        if not preview.can_import:
            raise ValueError("Budget preview contains errors and cannot be imported")
        batch_id = str(uuid.uuid4())
        now_text = str(time.time())
        project_match = {
            sheet.sheet_name: {
                "project_id": sheet.project.project_id,
                "project_name": sheet.project.project_name,
                "state": sheet.project.state,
                "method": sheet.project.method,
                "score": sheet.project.score,
            }
            for sheet in preview.sheets
        }
        column_match = {
            sheet.sheet_name: {
                field: match.source_column for field, match in sheet.column_matches.items()
            }
            for sheet in preview.sheets
        }
        header_rows = {sheet.sheet_name: sheet.header_row_number for sheet in preview.sheets}
        imported_rows = 0
        with self.db.transaction() as conn:
            if preview.file_hash:
                wanted = {sheet.sheet_name for sheet in preview.sheets}
                prior = conn.execute(
                    "SELECT id, project_match_json FROM cloud_budget_import_batches "
                    "WHERE org_id=? AND file_name=? AND file_hash=? AND is_deleted=0",
                    (self.org_id, preview.file_name, preview.file_hash),
                ).fetchall()
                for old in prior:
                    try:
                        previous = set(json.loads(old["project_match_json"] or "{}"))
                    except (TypeError, ValueError):
                        previous = set()
                    if previous == wanted:
                        count = conn.execute(
                            "SELECT COUNT(*) AS n FROM cloud_budget_rows "
                            "WHERE org_id=? AND import_batch_id=? AND is_deleted=0",
                            (self.org_id, old["id"]),
                        ).fetchone()
                        if not count["n"]:
                            continue
                        old_match = json.loads(old["project_match_json"] or "{}")
                        for sheet in preview.sheets:
                            old_id = str(old_match.get(sheet.sheet_name, {}).get("project_id") or "")
                            if (old_id and old_id != sheet.project.project_id
                                    and not old_id.startswith(PROVISIONAL_PREFIX)):
                                raise ValueError("Existing budget source is bound to another project")
                        return BudgetImportResult(str(old["id"]), int(count["n"]), preview)
                    if previous & wanted:
                        raise ValueError("Budget sheets from this source file were already imported")
            conn.execute(
                """
                INSERT INTO cloud_budget_import_batches(
                    id, org_id, file_name, file_hash, imported_by, imported_at,
                    project_match_json, column_match_json, header_row_number,
                    created_at, updated_at, raw_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    batch_id,
                    self.org_id,
                    preview.file_name,
                    preview.file_hash,
                    imported_by,
                    now_text,
                    json.dumps(project_match, ensure_ascii=False, sort_keys=True),
                    json.dumps(column_match, ensure_ascii=False, sort_keys=True),
                    min(header_rows.values()) if header_rows else 0,
                    now_text,
                    now_text,
                    json.dumps({"header_rows": header_rows}, ensure_ascii=False, sort_keys=True),
                ),
            )
            for sheet in preview.sheets:
                for row in sheet.rows:
                    conn.execute(
                        """
                        INSERT INTO cloud_budget_rows(
                            id, org_id, project_id, scope_cost_code, item, description,
                            quantity, unit, unit_price, budget_amount, remark,
                            import_batch_id, created_at, updated_at, raw_json
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            str(uuid.uuid4()),
                            self.org_id,
                            sheet.project.project_id,
                            row["scope_cost_code"],
                            row.get("item") or "",
                            row.get("description") or "",
                            row.get("quantity"),
                            row.get("unit") or "",
                            row.get("unit_price"),
                            row.get("budget_amount"),
                            row.get("remark") or "",
                            batch_id,
                            now_text,
                            now_text,
                            json.dumps(
                                {
                                    "sheet_name": sheet.sheet_name,
                                    "source_project_name": sheet.project.sheet_name,
                                    "project_identity_state": sheet.project.state,
                                    "source_row_number": row["source_row_number"],
                                },
                                ensure_ascii=False,
                                sort_keys=True,
                            ),
                        ),
                    )
                    imported_rows += 1
        self.audit.append(
            entity_type="budget_import_batch",
            entity_key=batch_id,
            field_key="budget_import_batch_id",
            old_value="",
            new_value=batch_id,
            action="import",
            source_window="budget_import",
            created_by=imported_by,
            payload={"rows_imported": imported_rows, "file_name": preview.file_name},
        )
        self.sync_queue.enqueue(
            entity_type="budget_import_batch",
            entity_key=batch_id,
            action="upsert",
            payload={"org_id": self.org_id, "id": batch_id, "rows_imported": imported_rows},
        )
        # 全量上云: 该批所有预算行也入队(整批 push; 镜像同步)。
        for r in self.db.fetchall(
            "SELECT id FROM cloud_budget_rows WHERE org_id=? AND import_batch_id=?",
            (self.org_id, batch_id),
        ):
            self.sync_queue.enqueue(
                entity_type="budget_row",
                entity_key=str(r["id"]),
                action="upsert",
                payload={"org_id": self.org_id, "id": str(r["id"])},
            )
        return BudgetImportResult(batch_id=batch_id, rows_imported=imported_rows, preview=preview)

    def _match_project(self, sheet_name: str, *, single_project_id: str) -> BudgetProjectMatch:
        if single_project_id:
            row = self.db.fetchone(
                """
                SELECT project_id, project_name FROM cloud_project_master
                WHERE org_id=? AND project_id=? AND is_deleted=0
                """,
                (self.org_id, single_project_id),
            )
            if not row:
                return BudgetProjectMatch(sheet_name, state="unmatched")
            return BudgetProjectMatch(
                sheet_name,
                project_id=row["project_id"],
                project_name=row["project_name"] or "",
                state="confirmed",
                method="manual_confirmed_project",
                score=1.0,
            )
        # Keep an unmatched complete source name as a provisional relation key;
        # the suggestion resolver also accepts substrings and cannot assign
        # financial ownership. A future unique full master name can rebind it.
        rows = self.db.fetchall(
            """
            SELECT project_id, project_name FROM cloud_project_master
            WHERE org_id=? AND is_deleted=0
            """,
            (self.org_id,),
        )
        try:
            identity = resolve_project_identity(sheet_name, rows)
        except ValueError:
            return BudgetProjectMatch(sheet_name, state="unmatched", method="none")
        return BudgetProjectMatch(
            sheet_name,
            project_id=identity.project_id,
            project_name=identity.project_name,
            state=identity.state,
            method="sheet_exact_name" if identity.state == "confirmed" else "source_full_name",
            score=1.0 if identity.state == "confirmed" else 0.0,
        )


def detect_budget_header(
    raw_frame: pd.DataFrame,
    *,
    manual_header_row: int | None = None,
    max_header_scan_rows: int = DEFAULT_HEADER_SCAN_ROWS,
) -> tuple[int, dict[str, BudgetColumnMatch]]:
    if raw_frame.empty:
        return 0, {}
    if manual_header_row is not None:
        candidates = [manual_header_row]
    else:
        candidates = list(range(1, min(max_header_scan_rows, len(raw_frame.index)) + 1))
    best_row = 0
    best_matches: dict[str, BudgetColumnMatch] = {}
    for row_number in candidates:
        if row_number < 1 or row_number > len(raw_frame.index):
            continue
        header_values = [_as_text(value) for value in raw_frame.iloc[row_number - 1].tolist()]
        matches = _match_budget_columns(header_values)
        score = _header_score(matches)
        if score > _header_score(best_matches):
            best_row = row_number
            best_matches = matches
    return best_row, best_matches


def _match_budget_columns(header_values: Sequence[str]) -> dict[str, BudgetColumnMatch]:
    normalised = {
        _normalise_header(value): (idx, value) for idx, value in enumerate(header_values) if value
    }
    out: dict[str, BudgetColumnMatch] = {}
    for field_key, aliases in ALIASES.items():
        for alias in aliases:
            hit = normalised.get(_normalise_header(alias))
            if hit:
                idx, source = hit
                out[field_key] = BudgetColumnMatch(field_key, source, idx)
                break
    # This project-budget entry accepts the SFH source's reviewed amount header.
    # Keep the separate strict legacy importer and an explicit Budget column's
    # existing precedence unchanged.
    if "budget" not in out:
        hit = normalised.get(_normalise_header("Cost Estimate"))
        if hit:
            idx, source = hit
            out["budget"] = BudgetColumnMatch("budget", source, idx)
    return out


def _header_score(matches: Mapping[str, BudgetColumnMatch]) -> int:
    score = len(matches)
    if "cost_code" in matches:
        score += 4
    if "budget" in matches:
        score += 2
    if "quantity" in matches and "unit_price" in matches:
        score += 2
    return score


def _frame_with_header(raw_frame: pd.DataFrame, header_row_number: int) -> pd.DataFrame:
    header = [_as_text(value) for value in raw_frame.iloc[header_row_number - 1].tolist()]
    data = raw_frame.iloc[header_row_number:].copy()
    data.columns = header
    return data.dropna(how="all")


def _clean_budget_rows(
    data_frame: pd.DataFrame,
    column_matches: Mapping[str, BudgetColumnMatch],
    header_row_number: int,
) -> tuple[list[Mapping[str, Any]], list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    cleaned: list[Mapping[str, Any]] = []
    seen_codes: set[str] = set()
    for frame_index, row in data_frame.iterrows():
        source_row_number = int(frame_index) + 1
        raw_code = _value_for(row, column_matches, "cost_code")
        if not raw_code:
            continue
        scope_cost_code = normalise_cost_code(raw_code)
        if not looks_like_cost_code(scope_cost_code):
            errors.append(f"Row {source_row_number}: invalid scope_cost_code {raw_code!r}.")
            continue
        if scope_cost_code in seen_codes:
            warnings.append(
                f"Row {source_row_number}: duplicate scope_cost_code in this sheet; kept as batch history."
            )
        seen_codes.add(scope_cost_code)
        quantity = _as_float(_value_for(row, column_matches, "quantity"))
        unit_price = _as_float(_value_for(row, column_matches, "unit_price"))
        budget_amount = _as_float(_value_for(row, column_matches, "budget"))
        if budget_amount is None and quantity is not None and unit_price is not None:
            budget_amount = round(quantity * unit_price, 2)
        if budget_amount is None:
            errors.append(
                f"Row {source_row_number}: missing Budget and cannot calculate Quantity * Unit Price."
            )
            continue
        cleaned.append(
            {
                "source_row_number": source_row_number,
                "header_row_number": header_row_number,
                "scope_cost_code": scope_cost_code,
                "item": _value_for(row, column_matches, "item"),
                "description": _value_for(row, column_matches, "description"),
                "quantity": quantity,
                "unit": _value_for(row, column_matches, "unit"),
                "unit_price": unit_price,
                "budget_amount": budget_amount,
                "remark": _value_for(row, column_matches, "remark"),
            }
        )
    if not cleaned and not errors:
        errors.append("No importable budget rows found.")
    return cleaned, errors, warnings


def _value_for(row: pd.Series, matches: Mapping[str, BudgetColumnMatch], field_key: str) -> str:
    match = matches.get(field_key)
    if not match:
        return ""
    return _as_text(row.get(match.source_column))


def _read_workbook_frames(path: str) -> tuple[dict[str, pd.DataFrame], list[str]]:
    if not path or not os.path.isfile(path):
        return {}, ["Budget file does not exist."]
    ext = os.path.splitext(path)[1].casefold()
    try:
        if ext in {".xlsx", ".xlsm", ".xltx", ".xltm", ".xls"}:
            frames = pd.read_excel(path, sheet_name=None, header=None, engine="openpyxl")
            return {str(name): frame for name, frame in frames.items()}, []
        if ext == ".csv":
            frame = pd.read_csv(path, header=None, skip_blank_lines=False)
            return {os.path.splitext(os.path.basename(path))[0]: frame}, []
    except Exception as exc:
        return {}, [f"Failed to read budget file: {exc}"]
    return {}, ["Unsupported budget file type."]


def _file_hash(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalise_header(value: Any) -> str:
    return " ".join(_as_text(value).replace("_", " ").casefold().split())

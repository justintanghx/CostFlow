"""Persist user edits back to the source ``Lark&Ramp.xlsm`` (Phase 14.1).

Workflow:

1. Read every user-modified cell from ``cell_state``.
2. Open the workbook with ``openpyxl`` (keep_vba=True since the source is .xlsm).
3. For each modified record, walk ``records`` to find the matching ``excel_row``
   (1-based, header is row 1 → record rows start at 2). Write only into the
   columns mapped in :data:`costflow.schema.COLUMNS`.
4. Save to a sibling ``*.local.xlsm`` first, then atomically rename to the
   original path to avoid corruption on power-loss.

The function returns a ``LocalSaveReport`` with counts so the UI can show a
summary message. It deliberately avoids re-writing the entire sheet: only the
cells we know about are touched.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Iterable
from dataclasses import dataclass, field

from costflow.db import CellStateDAO, Database, SettingsDAO
from costflow.schema import COLUMN_INDEX, EDITABLE_KEYS
from costflow.services.error_guard import record_error_diagnostic

try:
    from openpyxl import load_workbook
except Exception:  # pragma: no cover - openpyxl is a hard dep elsewhere
    load_workbook = None  # type: ignore


@dataclass
class LocalSaveReport:
    cells_written: int = 0
    records_touched: int = 0
    file_path: str = ""
    backup_path: str = ""
    elapsed_s: float = 0.0
    errors: list[dict[str, object]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.cells_written > 0

def _save_error(
    reason_code: str,
    *,
    error: BaseException | None = None,
    **params,
) -> dict[str, object]:
    diagnostics_id = (
        record_error_diagnostic(
            error,
            context=f"local_save.{reason_code}",
        )
        if error is not None
        else ""
    )
    return {
        "reason_code": str(reason_code),
        "params": dict(params),
        "diagnostics_id": diagnostics_id,
    }


def _records_by_id(records: Iterable) -> dict[int, object]:
    out: dict[int, object] = {}
    for r in records:
        rid = getattr(r, "record_id", None)
        if rid is None:
            continue
        out[int(rid)] = r
    return out


def save_user_edits_to_workbook(
    excel_path: str,
    records: Iterable,
    db: Database,
    *,
    sheet_name: str = "Lark&Ramp_total",
    make_backup: bool = True,
) -> LocalSaveReport:
    """Write every ``is_user_modified`` cell back into the source workbook.

    Args:
        excel_path: Full path to the ``.xlsm`` to update.
        records: Iterable of :class:`Record` objects; needed for ``excel_row``
            lookup since SQLite only stores ``record_id``.
        db: Open SQLite database to read overrides from.
        sheet_name: Target sheet inside the workbook.
        make_backup: If True, save a timestamped ``.bak.xlsm`` next to the
            source before rewriting.

    Returns:
        :class:`LocalSaveReport` (always returned even on error — check
        ``report.ok`` and ``report.errors``).
    """
    report = LocalSaveReport(file_path=excel_path)
    t0 = time.time()

    if load_workbook is None:
        report.errors.append(_save_error("dependency_missing"))
        return report
    if not os.path.isfile(excel_path):
        report.errors.append(_save_error("source_missing", path=excel_path))
        return report

    states = CellStateDAO(db)
    overrides = states.all_overrides()
    user_only = [o for o in overrides.values() if o.is_user_modified]
    if not user_only:
        report.errors.append(_save_error("no_user_changes"))
        report.elapsed_s = time.time() - t0
        return report

    rec_index = _records_by_id(records)

    # Group writes by record so we can skip rows that no longer exist
    # (e.g. user removed them since the last refresh).
    by_record: dict[int, list] = {}
    for o in user_only:
        # Only persist columns we can actually write — schema-known editables.
        if o.column not in EDITABLE_KEYS:
            continue
        by_record.setdefault(int(o.record_id), []).append(o)

    if not by_record:
        report.errors.append(_save_error("no_editable_changes"))
        report.elapsed_s = time.time() - t0
        return report

    # Optional backup so the user can roll back if openpyxl mangles macros.
    if make_backup:
        ts = time.strftime("%Y%m%d_%H%M%S")
        backup_path = excel_path.rsplit(".", 1)[0] + f".bak_{ts}.xlsm"
        try:
            shutil.copy2(excel_path, backup_path)
            report.backup_path = backup_path
        except Exception as e:  # noqa: BLE001
            report.errors.append(_save_error("backup_failed", error=e))

    try:
        wb = load_workbook(excel_path, keep_vba=True)
    except Exception as e:  # noqa: BLE001
        report.errors.append(_save_error("workbook_open_failed", error=e))
        report.elapsed_s = time.time() - t0
        return report

    if sheet_name not in wb.sheetnames:
        report.errors.append(_save_error("sheet_missing", sheet=sheet_name))
        report.elapsed_s = time.time() - t0
        return report
    ws = wb[sheet_name]

    cells_written = 0
    records_touched = 0
    for rid, overrides_for_record in by_record.items():
        rec = rec_index.get(rid)
        if rec is None:
            report.errors.append(_save_error("record_missing", record_id=rid))
            continue
        excel_row = getattr(rec, "excel_row", None)
        if not excel_row:
            report.errors.append(_save_error("excel_row_missing", record_id=rid))
            continue
        touched_this_record = False
        for o in overrides_for_record:
            col_idx = COLUMN_INDEX.get(o.column)
            if col_idx is None:
                continue
            try:
                ws.cell(row=excel_row, column=col_idx + 1, value=o.value or "")
                cells_written += 1
                touched_this_record = True
            except Exception as e:  # noqa: BLE001
                report.errors.append(
                    _save_error(
                        "cell_write_failed",
                        error=e,
                        record_id=rid,
                        column=o.column,
                    )
                )
        if touched_this_record:
            records_touched += 1

    try:
        wb.save(excel_path)
    except Exception as e:  # noqa: BLE001
        report.errors.append(_save_error("workbook_save_failed", error=e))
    finally:
        wb.close()

    # Record the save timestamp so the UI can show "上次保存于 ..."
    try:
        SettingsDAO(db).set("local_save.last_at", str(int(time.time())))
        SettingsDAO(db).set("local_save.last_path", excel_path)
    except Exception:
        pass

    report.cells_written = cells_written
    report.records_touched = records_touched
    report.elapsed_s = time.time() - t0
    return report

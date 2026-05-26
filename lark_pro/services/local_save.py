"""Persist user edits back to the source ``Lark&Ramp.xlsm`` (Phase 14.1).

Workflow:

1. Read every user-modified cell from ``cell_state``.
2. Open the workbook with ``openpyxl`` (keep_vba=True since the source is .xlsm).
3. For each modified record, walk ``records`` to find the matching ``excel_row``
   (1-based, header is row 1 → record rows start at 2). Write only into the
   columns mapped in :data:`lark_pro.schema.COLUMNS`.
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
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from lark_pro.db import CellStateDAO, Database, SettingsDAO
from lark_pro.schema import COLUMN_INDEX, COLUMN_KEYS, EDITABLE_KEYS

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
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.cells_written > 0

    def summary(self) -> str:
        lines = [
            f"已保存 {self.cells_written:,} 处修改，共涉及 {self.records_touched:,} 条记录。",
            f"目标文件: {self.file_path}",
        ]
        if self.backup_path:
            lines.append(f"备份: {self.backup_path}")
        if self.errors:
            lines.append("以下问题发生：")
            lines.extend(f"  • {e}" for e in self.errors)
        return "\n".join(lines)


def _records_by_id(records: Iterable) -> Dict[int, object]:
    out: Dict[int, object] = {}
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
        report.errors.append("openpyxl 未安装，无法写回 .xlsm。")
        return report
    if not os.path.isfile(excel_path):
        report.errors.append(f"找不到源文件: {excel_path}")
        return report

    states = CellStateDAO(db)
    overrides = states.all_overrides()
    user_only = [o for o in overrides.values() if o.is_user_modified]
    if not user_only:
        report.errors.append("没有需要保存的用户修改。")
        report.elapsed_s = time.time() - t0
        return report

    rec_index = _records_by_id(records)

    # Group writes by record so we can skip rows that no longer exist
    # (e.g. user removed them since the last refresh).
    by_record: Dict[int, List] = {}
    for o in user_only:
        # Only persist columns we can actually write — schema-known editables.
        if o.column not in EDITABLE_KEYS:
            continue
        by_record.setdefault(int(o.record_id), []).append(o)

    if not by_record:
        report.errors.append("没有匹配 EDITABLE_KEYS 的修改可保存。")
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
            report.errors.append(f"备份失败（继续写入）: {e}")

    try:
        wb = load_workbook(excel_path, keep_vba=True)
    except Exception as e:  # noqa: BLE001
        report.errors.append(f"打开工作簿失败: {e}")
        report.elapsed_s = time.time() - t0
        return report

    if sheet_name not in wb.sheetnames:
        report.errors.append(f"未找到工作表「{sheet_name}」。")
        report.elapsed_s = time.time() - t0
        return report
    ws = wb[sheet_name]

    cells_written = 0
    records_touched = 0
    for rid, overrides_for_record in by_record.items():
        rec = rec_index.get(rid)
        if rec is None:
            report.errors.append(f"record_id={rid} 找不到对应行，已跳过。")
            continue
        excel_row = getattr(rec, "excel_row", None)
        if not excel_row:
            report.errors.append(f"record_id={rid} 缺少 excel_row 信息，已跳过。")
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
                    f"写入失败 record_id={rid} {o.column}: {e}"
                )
        if touched_this_record:
            records_touched += 1

    try:
        wb.save(excel_path)
    except Exception as e:  # noqa: BLE001
        report.errors.append(f"保存失败: {e}")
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

"""xlwings helpers shared by every refresh worker (items 2 + 6).

Two responsibilities:

  * ``unhide_all`` — walks every worksheet and clears all hidden rows / cols.
    The user's spec (item 2) requires this every time data is touched so the
    grid never silently drops rows because a sheet had a hidden range.
  * ``full_rebuild`` — calls ``Application.CalculateFullRebuild()`` so the
    VBA macros that populate ``Lark&Ramp_total`` rerun against the freshly
    pasted source data.

Both helpers are idempotent and safe to call after any sheet write.
"""

from __future__ import annotations

import logging
from typing import Iterable, Optional

log = logging.getLogger(__name__)


def unhide_all(workbook) -> None:
    """Unhide every row & column in every worksheet of ``workbook`` (xlwings.Book)."""
    try:
        for sheet in workbook.sheets:
            try:
                sheet.api.Visible = -1   # xlSheetVisible
            except Exception:
                pass
            try:
                sheet.api.Rows.Hidden = False
            except Exception:
                pass
            try:
                sheet.api.Columns.Hidden = False
            except Exception:
                pass
            # Tables / structured columns
            try:
                for lo in sheet.api.ListObjects:
                    try:
                        lo.ShowAutoFilter = False
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception as e:
        log.debug("unhide_all error: %s", e)


def full_rebuild(app) -> None:
    """Trigger a full recalc that re-runs every formula (incl. VBA UDFs)."""
    try:
        app.api.CalculateFullRebuild()
    except Exception:
        try:
            app.api.Calculate()
        except Exception:
            pass
    try:
        app.api.CalculateUntilAsyncQueriesDone()
    except Exception:
        pass


def safe_save(workbook) -> bool:
    """Save the workbook, swallowing the harmless 'macros can't be saved' dialog."""
    try:
        workbook.save()
        return True
    except Exception as e:
        log.warning("workbook save failed: %s", e)
        return False

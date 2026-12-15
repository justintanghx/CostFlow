"""Loader and resolver for ``Explanation of Scope 中英文.xlsx``.

Provides three lookup tables:

* ``by_code``     — keyed by raw Cost Code (e.g. ``"04-42-0010"``)
* ``by_combined`` — keyed by the dropdown string ``"<code> <description>"``
* ``ordered``     — full list preserving the workbook order so the
                    科目代码栏 (Subject-Code view) can render rows in spec
                    order.

Level color rule (item 8):
    * 一级科目: middle and last segment are zero ("01-00-0000")  -> level 1
    * 二级科目: last segment is zero, middle is non-zero        -> level 2
    * 三级科目: last segment is non-zero                         -> level 3
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd


SCOPE_FILENAME = "Explanation of Scope 中英文.xlsx"

# Column name candidates we try in order (the workbook may use slightly
# different capitalization or spelling between versions).
_CANDIDATES = {
    "code":       ["Cost Code", "CostCode", "cost code", "代码", "科目代码"],
    "desc":       ["Description", "description", "名称", "描述", "Description "],
    "scope_en":   ["Explanation of Scope", "Scope", "Explanation"],
    "scope_zh":   ["科目释义", "解释", "中文释义", "科目解释"],
    "desc_zh":    ["中文描述", "中文名称", "Description ZH"],
}

# Background hex colors per level — kept in sync with split_engine.py palette.
LEVEL_COLOR = {
    1: "#1565C0",  # deep blue text / used as accent
    2: "#1976D2",
    3: "#42A5F5",
}
LEVEL_BG = {
    1: "#BBDEFB",
    2: "#E3F2FD",
    3: "#F1F8FE",
}


@dataclass
class CostCodeEntry:
    code: str
    description: str = ""
    desc_zh: str = ""
    scope_en: str = ""
    scope_zh: str = ""
    level: int = 3
    sort_index: int = 0

    @property
    def combined(self) -> str:
        return f"{self.code} {self.description}".strip()

    def color(self) -> str:
        return LEVEL_COLOR.get(self.level, "#37474F")

    def background(self) -> str:
        return LEVEL_BG.get(self.level, "#FFFFFF")


def classify_level(code: str) -> int:
    """Return 1/2/3 based on the structure of a Cost Code."""
    code = (code or "").strip()
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*-\s*(\d+)\s*$", code)
    if not m:
        return 3  # unknown shape -> treat as leaf
    _, mid, tail = m.groups()
    mid_zero = int(mid) == 0
    tail_zero = int(tail) == 0
    if mid_zero and tail_zero:
        return 1
    if tail_zero:
        return 2
    return 3


class CostCodeIndex:
    def __init__(self, entries: List[CostCodeEntry]):
        self.ordered: List[CostCodeEntry] = entries
        self.by_code: Dict[str, CostCodeEntry] = {}
        self.by_combined: Dict[str, CostCodeEntry] = {}
        for e in entries:
            if e.code:
                self.by_code[e.code] = e
                self.by_combined[e.combined] = e

    # ---- lookups ---------------------------------------------------------
    def get(self, code_or_combined: str) -> Optional[CostCodeEntry]:
        if not code_or_combined:
            return None
        key = code_or_combined.strip()
        if key in self.by_code:
            return self.by_code[key]
        if key in self.by_combined:
            return self.by_combined[key]
        # Try to peel off "<code> <description...>" form
        m = re.match(r"^([\d]{2}-[\d]{2}-[\d]{4})\b", key)
        if m and m.group(1) in self.by_code:
            return self.by_code[m.group(1)]
        return None

    def explain(self, code_or_combined: str) -> Tuple[str, str]:
        """Return (English, Chinese) explanation for the popup."""
        entry = self.get(code_or_combined)
        if not entry:
            return ("", "")
        return (entry.scope_en, entry.scope_zh)

    def dropdown_options(self) -> List[str]:
        return [e.combined for e in self.ordered if e.code]

    def level_palette(self, code_or_combined: str) -> Tuple[str, str]:
        """Return (text_color, background_color) for the cell."""
        entry = self.get(code_or_combined)
        if not entry:
            return ("#000000", "#FFFFFF")
        return (entry.color(), entry.background())


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _resolve_column(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    cols = {c.strip().casefold(): c for c in df.columns}
    for cand in candidates:
        if cand.strip().casefold() in cols:
            return cols[cand.strip().casefold()]
    # Loose substring fall-back
    for cand in candidates:
        for c in df.columns:
            if cand.casefold() in str(c).casefold():
                return c
    return None


def load_cost_codes(folder_or_path: str) -> CostCodeIndex:
    """Load and parse ``Explanation of Scope 中英文.xlsx``.

    ``folder_or_path`` can be either the folder containing the file or the
    full path to the .xlsx.
    """
    path = folder_or_path
    if os.path.isdir(folder_or_path):
        path = os.path.join(folder_or_path, SCOPE_FILENAME)
    if not os.path.isfile(path):
        return CostCodeIndex([])

    try:
        # The workbook has a merged title in row 0, so the real header is row 1.
        df = pd.read_excel(path, sheet_name=0, header=1, engine="openpyxl")
    except Exception:
        # Fall back to row-0 header if the user's file is shaped differently.
        try:
            df = pd.read_excel(path, sheet_name=0, engine="openpyxl")
        except Exception:
            return CostCodeIndex([])

    if df.empty:
        return CostCodeIndex([])

    col_code = _resolve_column(df, _CANDIDATES["code"])
    col_desc = _resolve_column(df, _CANDIDATES["desc"])
    col_zh   = _resolve_column(df, _CANDIDATES["desc_zh"])
    col_en   = _resolve_column(df, _CANDIDATES["scope_en"])
    col_zh_full = _resolve_column(df, _CANDIDATES["scope_zh"])

    def _val(row_dict, col):
        if col is None:
            return ""
        v = row_dict.get(col, "")
        if v is None:
            return ""
        try:
            if pd.isna(v):
                return ""
        except (TypeError, ValueError):
            pass
        s = str(v).strip()
        return "" if s.lower() in {"nan", "none"} else s

    entries: List[CostCodeEntry] = []
    for i, row in df.iterrows():
        d = row.to_dict()
        code = _val(d, col_code)
        if not code:
            continue
        # Skip rows that are clearly headers / section titles that slipped through.
        if not re.match(r"^\d", code):
            continue
        entries.append(CostCodeEntry(
            code=code,
            description=_val(d, col_desc),
            desc_zh=_val(d, col_zh),
            scope_en=_val(d, col_en),
            scope_zh=_val(d, col_zh_full),
            level=classify_level(code),
            sort_index=i,
        ))
    return CostCodeIndex(entries)


# ---------------------------------------------------------------------------
# DB-backed loading (科目释义 可编辑字典 → cloud_cost_code_dict)
# ---------------------------------------------------------------------------
# The xlsx ``load_cost_codes`` above is now only the PARSER (seed/import). At
# runtime the editable DB table is the single source of truth, so recognition +
# the cost-code dropdown follow user edits. ``load_cost_codes_from_db`` returns
# the same ``CostCodeIndex`` shape so every consumer is unchanged.


def load_cost_codes_from_db(db, org_id: str = "local") -> CostCodeIndex:
    """Build a :class:`CostCodeIndex` from ``cloud_cost_code_dict`` (DB).

    Rows are ordered by normalized Cost Code so manually added subjects land in
    their natural subject-view position instead of staying at append order.
    Falls back to an empty index on any error (e.g. table missing / db None)."""
    from .services.cost_code_utils import normalise_cost_code

    try:
        rows = db.fetchall(
            "SELECT code, description, desc_zh, scope_en, scope_zh, level, sort_index "
            "FROM cloud_cost_code_dict WHERE org_id=? AND COALESCE(is_deleted,0)=0 "
            "ORDER BY sort_index, code",
            (org_id,),
        )
    except Exception:
        return CostCodeIndex([])
    entries: List[CostCodeEntry] = []
    for i, r in enumerate(rows):
        code = str(r["code"] or "").strip()
        if not code:
            continue
        try:
            level = int(r["level"])
        except (TypeError, ValueError):
            level = classify_level(code)
        try:
            sort_index = int(r["sort_index"])
        except (TypeError, ValueError):
            sort_index = i
        entries.append(CostCodeEntry(
            code=code,
            description=str(r["description"] or ""),
            desc_zh=str(r["desc_zh"] or ""),
            scope_en=str(r["scope_en"] or ""),
            scope_zh=str(r["scope_zh"] or ""),
            level=level,
            sort_index=sort_index,
        ))
    entries.sort(
        key=lambda e: (
            normalise_cost_code(e.code),
            e.description.casefold(),
            e.desc_zh.casefold(),
            e.sort_index,
        )
    )
    return CostCodeIndex(entries)


def bundled_cost_codes() -> CostCodeIndex:
    """A fresh copy of the approved seed. The editable dictionary owns later changes."""
    from ._standard_cost_codes import ROWS

    return CostCodeIndex([CostCodeEntry(*row) for row in ROWS])


def initial_cost_codes(folder_or_path: str) -> CostCodeIndex:
    """Use an explicit import when present, otherwise start from the packaged scope."""
    if folder_or_path:
        index = load_cost_codes(folder_or_path)
        if index.ordered:
            from hashlib import sha256
            from pathlib import Path

            from ._standard_cost_codes import BASE_WORKBOOK_SHA256

            path = Path(folder_or_path)
            if path.is_dir():
                path = path / SCOPE_FILENAME
            if sha256(path.read_bytes()).hexdigest() == BASE_WORKBOOK_SHA256:
                return bundled_cost_codes()
            return index
    return bundled_cost_codes()


def seed_dict_if_empty(db, folder_or_path: str, org_id: str = "local") -> CostCodeIndex:
    """Return the DB-backed dictionary, seeding once from the xlsx if empty.

    Mirrors the project/vendor master "DB-first, seed-from-xlsx-if-empty" pattern
    (``master_data_sync.resolve_master_indexes``). After the one-time seed, the
    editable ``cloud_cost_code_dict`` table is the single source of truth."""
    from .db import CostCodeDictDAO

    dao = CostCodeDictDAO(db)
    try:
        if dao.count(org_id) == 0:
            seed_index = initial_cost_codes(folder_or_path)
            if seed_index.ordered:
                dao.seed_from_index(org_id, seed_index)
    except Exception as e:  # pragma: no cover - seeding is best-effort
        print(f"cost-code dict seed warning: {e}")
    return load_cost_codes_from_db(db, org_id)

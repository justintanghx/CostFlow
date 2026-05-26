"""Unit dropdown loader (Phase 6.4).

Reads building-industry units from the
"美国建筑工程工程量单位与换算.xlsx" file when it sits next to the script.
Falls back to a hard-coded built-in list when the file is missing so the
unit dropdown is never empty.

The file is expected to have at least one column where each row holds a
single unit (e.g. ``SF``, ``EA``, ``LF``, ``CY``, ``HR``). The loader
deduplicates and preserves first-seen order.
"""

from __future__ import annotations

import os
from typing import List

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None


DEFAULT_UNITS: List[str] = [
    "EA", "SF", "SY", "CY", "LF", "VLF", "MSF", "TON", "LB", "GAL",
    "HR", "DAY", "WK", "MO", "LS", "PCS", "SET", "BAG", "BOX", "PR",
    "STORY", "ROOM", "UNIT", "M2", "M3", "KG", "MM", "CM", "M", "INCH", "FT",
]

UNIT_FILE_CANDIDATES = (
    "美国建筑工程工程量单位与换算.xlsx",
    "Units.xlsx",
    "units.xlsx",
)


def load_units(script_dir: str) -> List[str]:
    """Return an ordered list of unique units for the dropdown."""
    units: List[str] = []
    if pd is not None:
        for fname in UNIT_FILE_CANDIDATES:
            path = os.path.join(script_dir, fname)
            if not os.path.isfile(path):
                continue
            try:
                df = pd.read_excel(path, header=0, engine="openpyxl")
            except Exception as e:
                print(f"load_units warning ({fname}): {e}")
                continue
            # Prefer a column literally called "Unit" / "单位"; otherwise take col B.
            target_col = None
            for col in df.columns:
                if str(col).strip().lower() in {"unit", "单位"}:
                    target_col = col
                    break
            if target_col is None and len(df.columns) >= 2:
                target_col = df.columns[1]
            if target_col is None and df.columns:
                target_col = df.columns[0]
            if target_col is None:
                continue
            seen = set()
            for raw in df[target_col].tolist():
                if raw is None:
                    continue
                token = str(raw).strip()
                if not token or token.lower() in {"nan", "none"}:
                    continue
                if token in seen:
                    continue
                seen.add(token)
                units.append(token)
            if units:
                return units
    return list(DEFAULT_UNITS)

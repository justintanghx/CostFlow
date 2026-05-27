"""Shared helpers for importing and validating cost-code shaped values."""

from __future__ import annotations

import re


def normalise_cost_code(value: str) -> str:
    text = str(value or "").strip()
    m = re.match(r"^(\d{1,2})\s*-\s*(\d{1,2})\s*-\s*(\d{1,4})", text)
    if not m:
        return text
    return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}-{int(m.group(3)):04d}"


def looks_like_cost_code(value: str) -> bool:
    return bool(re.match(r"^\d{2}-\d{2}-\d{4}$", value or ""))

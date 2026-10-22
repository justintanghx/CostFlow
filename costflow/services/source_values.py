"""Acquisition-independent value presence and explicit manual ownership."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True)
class MoneyCell:
    """Raw evidence plus exact numeric value; blank/error never becomes zero."""

    presence: str
    raw: Any
    amount: Decimal | None
    currency: str


def money_cell(fields: dict, field_key: str, *, currency: str) -> MoneyCell:
    """Normalize a mapped numeric field without guessing aliases or currency.

    Mappings and currency must first be validated against provider schema and
    source policy. Formatted currency text, dropdowns and formula errors remain
    unreadable. No rounding or currency conversion is performed here.
    """
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("currency_required")
    if field_key not in fields:
        return MoneyCell("not_returned", None, None, currency)
    raw = fields[field_key]
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return MoneyCell("empty", raw, None, currency)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str, Decimal)):
        return MoneyCell("unreadable", raw, None, currency)
    if isinstance(raw, str) and not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", raw.strip()
    ):
        return MoneyCell("unreadable", raw, None, currency)
    try:
        amount = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return MoneyCell("unreadable", raw, None, currency)
    if not amount.is_finite():
        return MoneyCell("unreadable", raw, None, currency)
    return MoneyCell("value", raw, amount, currency)


def effective_value(automatic: Any, manual: Any, *, overridden: bool) -> Any:
    """An existing override, including zero/empty/None, always remains effective."""
    if type(overridden) is not bool:
        raise ValueError("manual_presence_required")
    return manual if overridden else automatic

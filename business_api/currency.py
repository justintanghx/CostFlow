"""Single organization-level currency authority for CostFlow business data."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

BASE_CURRENCY = "USD"
ORG_ID = "local"


class CurrencyAuthorityError(ValueError):
    """Raised when business input attempts to cross the USD authority boundary."""


def normalize_currency(value: Any) -> str:
    """Return ISO USD for inherited/explicit USD and reject every other value."""
    if value is None or value == "":
        return BASE_CURRENCY
    currency = str(value).strip()
    if currency != BASE_CURRENCY:
        raise CurrencyAuthorityError(
            f"unsupported_currency:{currency}; expected ISO {BASE_CURRENCY}"
        )
    return BASE_CURRENCY


def validate_explicit_currency_mapping(value: Mapping[str, Any]) -> None:
    """Fail closed on any explicit non-USD currency, including raw source JSON."""
    for key in ("currency", "currency_code", "base_currency"):
        if key in value:
            normalize_currency(value.get(key))
    raw_json = value.get("raw_json")
    if isinstance(raw_json, Mapping):
        validate_explicit_currency_mapping(raw_json)
    elif isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            return
        if isinstance(parsed, Mapping):
            validate_explicit_currency_mapping(parsed)


def normalize_currency_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """Copy a business record, validate explicit currency, and inherit USD."""
    normalized = dict(value)
    validate_explicit_currency_mapping(normalized)
    normalized["currency"] = normalize_currency(normalized.get("currency"))
    return normalized

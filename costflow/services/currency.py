"""Single organization-level currency authority for CostFlow business data."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

BASE_CURRENCY = "USD"
ORG_ID = "local"
LARK_FLOW_DEFAULT_DECISION = "user_confirmed_missing_lark_flow_currency_usd_2026-10-23"
LARK_FLOW_COMPANY_USD_DECISION = "user_confirmed_only_usd_lark_flow_2026-10-25"
_MISSING = object()


class CurrencyAuthorityError(ValueError):
    """Raised when business input attempts to cross the USD authority boundary."""


def lark_flow_currency_evidence(raw_currency: Any = _MISSING) -> dict[str, Any]:
    """Keep the source cell separate from its agreed USD interpretation.

    All CostFlow Lark FLOW amounts are USD by the confirmed company rule.
    Wrong or multiple source selections remain visible as raw evidence and a
    diagnostic; no exchange conversion or provider write occurs. This helper
    is shared by API and workbook FLOW adapters. Typed non-Lark inputs retain
    the strict currency validator below.
    """
    present = raw_currency is not _MISSING
    raw = raw_currency if present else None
    if isinstance(raw, list):
        if not raw:
            value = ""
        elif not all(isinstance(item, str) for item in raw):
            return {"source_field_present": True, "raw": raw,
                    "effective_currency": None,
                    "basis": "unreadable_source_currency",
                    "financial_supported": False,
                    "diagnostic": "unreadable_currency_selection"}
        elif len(raw) == 1:
            value = raw[0].strip()
        else:
            return {"source_field_present": True, "raw": raw,
                    "effective_currency": BASE_CURRENCY,
                    "basis": LARK_FLOW_COMPANY_USD_DECISION,
                    "financial_supported": True,
                    "diagnostic": "ambiguous_currency_selection"}
    else:
        if raw is not None and not isinstance(raw, str):
            return {"source_field_present": True, "raw": raw,
                    "effective_currency": None,
                    "basis": "unreadable_source_currency",
                    "financial_supported": False,
                    "diagnostic": "unreadable_currency_selection"}
        value = raw.strip() if isinstance(raw, str) else raw
    if value is None or value == "":
        return {"source_field_present": present, "raw": raw,
                "effective_currency": BASE_CURRENCY,
                "basis": LARK_FLOW_DEFAULT_DECISION, "financial_supported": True}
    if value == BASE_CURRENCY:
        return {"source_field_present": True, "raw": raw,
                "effective_currency": BASE_CURRENCY,
                "basis": "explicit_source_currency", "financial_supported": True}
    return {"source_field_present": True, "raw": raw,
            "effective_currency": BASE_CURRENCY,
            "basis": LARK_FLOW_COMPANY_USD_DECISION,
            "financial_supported": True,
            "diagnostic": "source_currency_selection_mismatch"}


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

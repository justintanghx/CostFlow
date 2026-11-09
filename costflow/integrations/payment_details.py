"""Select one Payment detail bundle by the source Level, for every ingestion path."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

_PREFIXES = {
    "payment details": "legacy",
    "payment details (entity expense)": "entity",
    "payment details (project expense)": "project",
    "payment details (project expense - soft cost)": "soft",
    "payment details (project - soft cost)": "soft_legacy",
    "payment details (project expense - holding cost)": "holding",
    "payment details (project expense - hard cost)": "hard",
}
_LEVEL_GROUPS = {
    "entity expense": ("entity", "legacy"),
    "project expense": ("project", "holding", "legacy"),
    "project expense (soft cost)": ("soft", "soft_legacy", "legacy"),
    "project expense (hard cost)": ("hard", "legacy"),
    "client refund": (),
}
_DETAIL_ROLES = frozenset({
    "project", "reason for payment", "amount", "cost code",
    "cost code level 1", "cost code level 2", "cost code level 3",
    "a&e cost code", "muni fee cost code",
})


@dataclass(frozen=True)
class PaymentDetails:
    group: str | None
    fields: dict[str, str]
    observed_groups: dict[str, dict[str, str]]
    cost_code: str = ""


def select_payment_details(level: str, fields: Mapping[str, object]) -> PaymentDetails:
    """Return one complete bundle; never backfill roles from an inactive group.

    Inputs are decoded source cells, after an API caller binds stable field IDs.
    Historical aliases are alternatives, not additive facts. Conflicting aliases
    and unknown Levels with detail data are rejected with a sanitized error.
    Empty cells do not erase zero; values are not parsed, summed or scaled here.
    """
    if not isinstance(level, str):
        raise ValueError("payment_level_unreadable")
    groups: dict[str, dict[str, str]] = {}
    whole_request_code = ""
    for header, value in fields.items():
        if not isinstance(header, str):
            raise ValueError("payment_header_unreadable")
        if header.strip().casefold() == "cost code" and value is not None:
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                raise ValueError("payment_detail_cell_unreadable")
            text = str(value).strip()
            if text and re.search(r"\d", text):
                if whole_request_code and whole_request_code != text:
                    raise ValueError("payment_detail_cost_code_conflict")
                whole_request_code = text
        match = re.fullmatch(r"(Payment Details(?: \([^)]*\))?)-(.*)", header.strip(), re.I)
        if not match:
            continue
        group = _PREFIXES.get(match[1].casefold())
        if group is None:
            if value is not None and str(value).strip():
                raise ValueError("payment_detail_group_unknown")
            continue
        role = match[2].strip().casefold()
        if role not in _DETAIL_ROLES:
            continue
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError("payment_detail_cell_unreadable")
        text = str(value).strip()
        if not text:
            continue
        bundle = groups.setdefault(group, {})
        if role in bundle and bundle[role] != text:
            raise ValueError("payment_detail_role_ambiguous")
        bundle[role] = text
    key = level.strip().casefold()
    allowed = _LEVEL_GROUPS.get(key)
    if allowed is None:
        if key or len(groups) > 1:
            if groups:
                raise ValueError("payment_level_unknown_or_ambiguous")
            return PaymentDetails(None, {}, groups, whole_request_code)
        # A historical export without Level is usable only with one bundle.
        allowed = tuple(groups)
    active = [group for group in allowed if group in groups]
    if len(active) > 1 and any(groups[g] != groups[active[0]] for g in active[1:]):
        raise ValueError("payment_detail_alias_conflict")
    if not allowed and groups:
        raise ValueError("payment_refund_detail_conflict")
    selected = active[0] if active else None
    values = dict(groups.get(selected, {}))
    hierarchy = next(
        (values[role] for role in ("cost code level 3", "cost code level 2", "cost code level 1")
         if role in values and re.search(r"\d", values[role])),
        "",
    )
    alternatives = {values[role] for role in ("cost code", "a&e cost code", "muni fee cost code")
                    if role in values and re.search(r"\d", values[role])}
    if len(alternatives) > 1 or (hierarchy and alternatives and hierarchy not in alternatives):
        raise ValueError("payment_detail_cost_code_conflict")
    return PaymentDetails(selected, values, groups, hierarchy or next(iter(alternatives), whole_request_code))

"""Pin verified Base field IDs before any page reaches a candidate sink.

The profile contains business acquisition fields only. Bank, card, contact,
tax and attachment values stay in the transient provider response; no default
candidate sink can retain them. Missing/recreated IDs or changed field types
fail the entire unpublished source capture rather than guessing by label.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from costflow.paths import project_root
from costflow.services.currency import BASE_CURRENCY

from .lark_api_capture import CaptureError

_PROFILES = Path(project_root()) / "config" / "lark_api_field_projection.json"
_SENSITIVE = re.compile(r"bank|card|account|tax|attachment|contact|phone|tel|email|url|link", re.I)
_REQUIRED = {
    "speed_1": {"Request No.", "Status", "Project", "Amount", "Currency"},
    "speed_2": {"Request No.", "Status", "Project (Street #+Street Name Only)",
                "Amount(Please enter)", "Currency"},
    "speed_3": {"Request No.", "Status", "Project (Street #+Street Name Only)",
                "Amount(Please enter)", "Currency"},
    "payment": {"Request No.", "Status", "Level", "Confirm Total Amount"},
    "budget_directory": {"Project Name(Address)", "Project Types", "Budget Link"},
    "sfh_contracts": {"PROJECT", "Cost Code", "Bid Amount", "Negotiated / Final Amount", "Awarded",
                      "Bidders Request"},
    "adu_contracts": {"Project", "Trade/Materials Needed", "Bid Price",
                      "Awarded Bidder", "Awarded"},
}
_CONTRACT_MONEY = {
    "sfh_contracts": {"Bid Amount", "Negotiated / Final Amount", "Total Amount per House",
                      "Negotiated / Final Amount (1)", "Total Amount per House (1)"},
    "adu_contracts": {"Budget Amount", "Bid Price"},
}


def contract_amount_currency(source_id: str, schema: list[dict],
                             bound: dict[str, tuple[str, int]]) -> str:
    """Require every selected contract amount's real schema code to match USD authority."""
    roles = _CONTRACT_MONEY.get(source_id)
    if roles is None:
        raise CaptureError("lark_contract_source_unregistered")
    for role in roles:
        mapping = bound.get(role)
        matches = ([field for field in schema if field.get("field_name") == mapping[0]]
                   if mapping else [])
        field = matches[0] if len(matches) == 1 else None
        if (mapping is None or mapping[1] != 2 or not isinstance(field, dict)
                or field.get("ui_type") != "Currency"
                or not isinstance(field.get("property"), dict)
                or field["property"].get("currency_code") != BASE_CURRENCY):
            raise CaptureError("lark_contract_currency_unqualified")
    return BASE_CURRENCY


def bind_candidate_fields(source_id: str, schema: list[dict]) -> dict[str, tuple[str, int]]:
    """Return canonical alias -> (current provider label, verified field type)."""
    try:
        profiles = json.loads(_PROFILES.read_text(encoding="utf-8"))
        if profiles["version"] != "verified-lark-field-ids-20261022":
            raise ValueError
        selected = profiles["sources"][source_id]
    except (OSError, KeyError, TypeError, ValueError):
        raise CaptureError("lark_field_profile_unavailable") from None
    by_id = {field.get("field_id"): field for field in schema if isinstance(field, dict)}
    if len(by_id) != len(schema) or not selected:
        raise CaptureError("lark_field_schema_ambiguous")
    bound = {}
    for item in selected:
        identifier, kind, alias = item["field_id"], item["type"], item["canonical_name"]
        actual = by_id.get(identifier)
        if (actual is None or actual.get("type") != kind
                or not isinstance(actual.get("field_name"), str)
                or not actual["field_name"] or alias in bound
                or (_SENSITIVE.search(alias) and alias != "Budget Link")
                or (_SENSITIVE.search(actual["field_name"])
                    and actual["field_name"] != "Budget Link")):
            raise CaptureError("lark_field_profile_changed_or_sensitive")
        bound[alias] = actual["field_name"], kind
    if not _REQUIRED[source_id] <= set(bound):
        raise CaptureError("lark_field_profile_incomplete")
    if len({name for name, _ in bound.values()}) != len(bound):
        raise CaptureError("lark_field_schema_ambiguous")
    return bound


def parent_items_evidence(value) -> dict:
    """Retain bounded lineage proof, never the unapproved relation body."""
    if value is None:
        kind = "null"
    elif isinstance(value, dict):
        kind = "empty_object" if not value else "object"
    elif isinstance(value, list):
        kind = "empty_list" if not value else "list"
    else:
        kind = type(value).__name__
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    references = []

    def visit(item, depth):
        if depth > 5 or len(references) > 100:
            return
        if isinstance(item, str) and re.fullmatch(r"rec[A-Za-z0-9]{4,128}", item):
            references.append(item)
        elif isinstance(item, list):
            for child in item[:101]:
                visit(child, depth + 1)
        elif isinstance(item, dict):
            for child in list(item.values())[:101]:
                visit(child, depth + 1)

    visit(value, 0)
    if len(references) > 100:
        raise CaptureError("lark_parent_reference_bound")
    references.sort()
    reference_bytes = json.dumps(references, separators=(",", ":")).encode("utf-8")
    return {"kind": kind, "sha256": hashlib.sha256(canonical).hexdigest(),
            "reference_count": len(references),
            "references_hash": hashlib.sha256(reference_bytes).hexdigest(),
            # Provider IDs are the bounded relationship identity, not the
            # unapproved linked row body. Mapping uses these only when the
            # referenced parent is present in this same complete capture.
            "reference_ids": references}


def project_candidate_page(envelope: dict, bound: dict[str, tuple[str, int]],
                           *, source_id: str | None = None) -> dict:
    """Discard unapproved cells before returning a persistable page envelope."""
    data = envelope["data"]
    projected = []
    for record in data["items"]:
        values = record["fields"]
        fields = {alias: values[name] for alias, (name, _) in bound.items() if name in values}
        if source_id == "speed_1" and "Parent items" in values:
            # Preserve whether the source had a real parent relation or an
            # empty placeholder. The raw cell was not approved for staging.
            # Place proof in fields so the existing capture semantic hash
            # binds it to the row; the mapper ignores this reserved key.
            fields["__api_source_evidence"] = {
                "parent_items": parent_items_evidence(values["Parent items"]),
            }
        projected.append({"record_id": record["record_id"], "fields": fields})
    safe_data = {
        "items": projected,
        "has_more": data["has_more"],
    }
    for key in ("total", "page_token"):
        if key in data:
            safe_data[key] = data[key]
    return {"code": 0, "data": safe_data}

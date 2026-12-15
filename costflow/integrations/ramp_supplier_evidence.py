"""Corroborate the merchant with accounting fields on the same Ramp transaction."""

import json
import re

from costflow.project_map import _name_key, non_supplier_label
from costflow.services.supplier_identity import _GOV_TYPES, _TRADE, _supplier_form


def _compatible_merchant(merchant, accounting):
    """Both names must describe the same business; shared place or person is insufficient."""
    # DBA declarations can name a merchant independently of its legal firm's words.
    dba = re.search(r"\bd\.?\s*b\.?\s*a\.?\s+(.+)$", accounting, re.I)
    if dba and _name_key(merchant) == _name_key(dba[1]):
        return True

    source = _supplier_form(merchant)
    target = _supplier_form(accounting)
    if (source.legal and target.legal and source.legal != target.legal
            or source.generation != target.generation or not source.words or not target.words):
        return False
    left, right = source.words, target.words
    if left == right:
        return True
    if set(left + right) & _GOV_TYPES:
        return False
    if len(left) == 1:
        # A lone personal name or brand prefix cannot identify another person.
        return (len(left[0]) >= 4 and left[0] not in _TRADE and right[0] == left[0]
                and right[1:] in {("enterprises",), ("enterprise",), ("supply",)})
    if left[0] != right[0] or not set(left) & _TRADE:
        return False
    # Permit trade descriptors around the same business name. All distinctive
    # words, numeric branch identifiers and their order must still agree.
    short, long = sorted((left, right), key=len)
    additions = {"home", "premium", "management", "rental"}
    return (len(short) >= 2 and len(long) == len(short) + 1
            and any(word in additions and long[:i] + long[i+1:] == short
                    for i, word in enumerate(long)))


def ramp_observed_supplier(source, resolver, name):
    """Return a directory-backed reading of corroborated fields, else the merchant."""
    if source.get("source_key") != "ramp" or not name or non_supplier_label(name):
        return name
    payload = source.get("raw_json") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return name
    if not isinstance(payload, dict):
        return name
    raw = payload.get("raw_values")
    fields = payload.get("canonical_fields") or payload.get("canonical")
    if not isinstance(raw, dict) or not isinstance(fields, dict):
        return name
    merchant = _name_key(name)
    accounting = raw.get("Accounting Merchant")
    # The other-card export has no Accounting Merchant column. Still require
    # an Intacct ID, a compatible original merchant and a unique directory
    # owner. Never replace a conflicting accounting name or confirmed owner.
    if payload.get("form_key") == "other_ramp" and accounting is None:
        accounting = raw.get("Intacct Vendor")
    if (not isinstance(accounting, str) or not accounting.strip()
            or not str(raw.get("Intacct Vendor ID") or "").strip()
            or _name_key(fields.get("merchant_name")) != merchant
            or _name_key(raw.get("Merchant Name")) != merchant
            or _name_key(raw.get("Intacct Vendor")) != _name_key(accounting)
            or merchant == _name_key(accounting)
            or not _compatible_merchant(name, accounting)):
        return name
    candidate = resolver.resolve(accounting)
    if candidate.state != "confirmed" or not candidate.vendor_id:
        return name
    original = resolver.resolve(name)
    if original.vendor_id and original.vendor_id != candidate.vendor_id:
        return name
    return candidate.vendor_name

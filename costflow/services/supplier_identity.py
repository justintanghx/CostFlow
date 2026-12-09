"""Build one supplier resolver with unambiguous retained spelling aliases."""

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import replace

from costflow.project_map import (
    VendorIndex,
    VendorResolver,
    _name_key,
    _name_text,
    _vendor_profile,
    government_supplier_key,
    make_vendor,
)


def supplier_spelling_key(name):
    return _vendor_profile(name)["key"] or str(name).strip().casefold()


def supplier_resolver(rows, *, prefer_standard=False):
    """Use conservative recognition; priority does not change confidence rules.

    Identity imports retain the full index (``prefer_standard=False``), so an
    existing literal UID cannot be replaced by a standard's similar name.
    """
    rows = list(rows)
    standard_rows = [row for row in rows if not row.get("is_supplemental")]
    standard_resolver = None
    if prefer_standard and standard_rows and len(standard_rows) < len(rows):
        standard_resolver = supplier_resolver(standard_rows, prefer_standard=True)
    names = defaultdict(set)
    aliases = defaultdict(set)
    vendors = []
    for row in rows:
        identity = _name_text(row.get("vendor_id"))
        name = _name_text(row.get("vendor_name"))
        vendors.append(make_vendor(identity, name, vendor_number=row.get("vendor_number") or ""))
        if name:
            names[_name_key(name)].add(identity)
        for alias in row.get("recognition_aliases") or ():
            key = _name_key(alias)
            if key:
                aliases[key].add(identity)
    unique = {key: next(iter(ids)) for key, ids in aliases.items()
              if len(ids) == 1 and (not names.get(key) or names[key] == ids)}
    return VendorResolver(VendorIndex(vendors, strict_contains=True), aliases=unique,
                          standard_resolver=standard_resolver)


def _unlisted_spelling_key(name: str) -> tuple[str, str]:
    agency = government_supplier_key(name.rstrip(".,"))
    if agency:
        return "government", agency
    # Retain legal structures, numbers, DBA/branch qualifiers and meaningful
    # internal punctuation (including decimals, domains, hyphens and slashes).
    text = unicodedata.normalize("NFKC", name).casefold().replace("’", "'").replace("‘", "'")
    text = re.sub(r"\s*([/|])\s*", r" \1 ", text)
    text = re.sub(r",+(?=[^\W\d_])", " ", text)
    text = re.sub(r"[.,]+(?=\s|$)", "", text)
    # Short numeric trade names can use a separator between number and word.
    # Keep account codes, branch designations, ranges and alphanumeric IDs.
    if re.fullmatch(r"[0-9]{1,2}-[a-z]{3,}", text):
        text = text.replace("-", " ")
    # Bare surnames and embedded apostrophes remain literal. A possessive
    # before a trade description admits both punctuated and unpunctuated forms.
    text = re.sub(r"(?<=[^\W\d_])'s\b(?=.+\b(?:studio|florist|supply|supplies|services?|"
                  r"builders?|construction|engineering|plumbing|electric|restaurant|bakery|cleaning)\b)",
                  "s", text)
    return "spelling", " ".join(text.replace("&", " and ").split())


def unlisted_supplier_captions(names, retained=()):
    """Choose an attested caption for safe variants and reuse prior choices."""
    counts_by_key = defaultdict(Counter)
    for name in names:
        if name:
            counts_by_key[_unlisted_spelling_key(name)][name] += 1
    preferred = {key: min(counts, key=lambda name: (
        -counts[name], not any(c.islower() for c in name), name.casefold(), name))
        for key, counts in counts_by_key.items()}
    retained_by_key = defaultdict(set)
    for name in retained:
        key = _unlisted_spelling_key(name)
        if key in preferred:
            retained_by_key[key].add(name)
    for key, existing in retained_by_key.items():
        if len(existing) == 1:
            preferred[key] = next(iter(existing))
    return {name: preferred[key] for key, counts in counts_by_key.items() for name in counts}


def observed_vendor_resolution(row, resolver):
    """Resolve trusted supplier evidence and keep its spelling when unbound."""
    from costflow.integrations.source_flow_evidence import observed_supplier_name

    observed = _name_text(observed_supplier_name(row, resolver))
    result = resolver.resolve(observed)
    if result.vendor_id and result.vendor_name:
        return result
    return replace(result, vendor_name=getattr(result, "unlisted_name", "") or observed or _name_text(row.get("payee")))

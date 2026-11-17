"""Build one supplier resolver with unambiguous retained spelling aliases."""

from collections import defaultdict

from costflow.project_map import (
    VendorIndex,
    VendorResolver,
    _name_key,
    _name_text,
    _vendor_profile,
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

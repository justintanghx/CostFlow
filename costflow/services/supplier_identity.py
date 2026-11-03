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
    return _vendor_profile(name)["key"] or _name_key(name)


def supplier_resolver(rows):
    names = defaultdict(set)
    aliases = defaultdict(set)
    vendors = []
    for row in rows:
        identity = str(row.get("vendor_id") or "")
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
    resolver = VendorResolver(VendorIndex(vendors), aliases=unique)
    # Exact-name precedence is useful for suggestions, but a new financial
    # owner cannot be chosen when another entity retained that same spelling.
    resolver._financial_name_conflicts = frozenset(
        key for key, ids in aliases.items() if len(ids | names.get(key, set())) > 1
    )
    return resolver


def supplier_financial_name_conflict(resolver, raw_name):
    return _name_key(raw_name) in getattr(resolver, "_financial_name_conflicts", ())


def confirmed_supplier_owner(resolver, raw_name):
    """Return only a literal master name or an explicitly retained alias.

    The existing resolver can also confirm a profile-normalized spelling and
    suggest fuzzy candidates. Those methods do not prove financial ownership
    for a new contract. Callers may inspect ``resolver.resolve`` separately to
    report an ambiguous spelling without assigning an entity.
    """
    if supplier_financial_name_conflict(resolver, raw_name):
        return None
    result = resolver.resolve(raw_name)
    if result.state == "confirmed" and result.method in {"exact_name", "alias"}:
        return result
    return None

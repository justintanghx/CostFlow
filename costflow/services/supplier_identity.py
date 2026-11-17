"""Build one supplier resolver with unambiguous retained spelling aliases."""

from collections import defaultdict

from costflow.project_map import (
    VendorIndex,
    VendorResolution,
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
    extra = {"raw_alias_ids": aliases} if prefer_standard else {}
    cls = EvidenceFirstVendorResolver if prefer_standard else VendorResolver
    return cls(VendorIndex(vendors, strict_contains=True), **extra, aliases=unique,
                          standard_resolver=standard_resolver)


class EvidenceFirstVendorResolver(VendorResolver):
    """Isolated prototype: unique retained identity evidence beats weak hints.

    No new aliases, fuzzy thresholds, master writes or company merging.
    Only an originally suggested/ambiguous mixed-index result is reconsidered.
    Original confirmed/unmatched and pure-index behavior are unchanged. Within
    this narrow fallback, conflicting strong IDs reject; weak hints never become
    confirmation evidence.
    """
    def __init__(self, *args, raw_alias_ids, **kwargs):
        super().__init__(*args, **kwargs)
        self._retained_alias_ids = {k: frozenset(v) for k, v in raw_alias_ids.items()}

    def resolve(self, raw_name):
        if self._standard_resolver is None:
            return super().resolve(raw_name)
        original = super().resolve(raw_name)
        if original.state not in {"suggested", "ambiguous"}:
            return original
        raw = _name_text(raw_name)
        key = _name_key(raw)
        profile = _vendor_profile(raw, strict=True)
        exact = set(self.index._name_candidates.get(key, {}))
        alias = set(self._retained_alias_ids.get(key, ()))
        normalized = {
            identity for identity, vendor in self.index._normalized_candidates.get(profile['key'], {}).items()
            if not self.index._legal_conflict(profile, _vendor_profile(vendor.name, strict=True))
        }
        strong = exact | alias | normalized
        if len(strong) > 1:
            return VendorResolution(raw_name=raw, state='ambiguous', method='strong_identity_conflict', score=1.0)
        if not strong:
            return original
        identity = next(iter(strong))
        vendor = self.index.by_id.get(identity.upper())
        if vendor is None:
            return original
        method = 'alias' if alias else 'exact_name' if exact else 'normalized'
        return self.index._wrap(raw, vendor, method, 1.0, 'confirmed')

"""Build one supplier resolver with unambiguous retained spelling aliases."""

from collections import defaultdict

from costflow.project_map import VendorIndex, VendorResolver, _vendor_profile, make_vendor


def supplier_spelling_key(name):
    return _vendor_profile(name)["key"] or str(name).strip().casefold()


def supplier_resolver(rows, *, prefer_standard=False):
    rows = list(rows)
    standard_rows = [row for row in rows if not row.get("is_supplemental")]
    unconfirmed_names = set()
    if prefer_standard and standard_rows and len(standard_rows) < len(rows):
        standard_resolver = supplier_resolver(standard_rows)
        # An automatically supplemented spelling is not evidence against a
        # standard match, suggestion or ambiguity. Retain unrelated supplements
        # and their rename aliases; this only selects the recognition index.
        retained = []
        for row in rows:
            name = row.get("vendor_name") or ""
            if row.get("is_supplemental") and standard_resolver.resolve(name).state != "unmatched":
                for label in [name] + list(row.get("recognition_aliases") or ()):
                    if standard_resolver.resolve(label).state in {"suggested", "ambiguous"}:
                        unconfirmed_names.add(str(label).strip().casefold())
            else:
                retained.append(row)
        rows = retained
    names = defaultdict(set)
    aliases = defaultdict(set)
    vendors = []
    for row in rows:
        identity = str(row.get("vendor_id") or "")
        name = str(row.get("vendor_name") or "").strip()
        vendors.append(make_vendor(identity, name, vendor_number=row.get("vendor_number") or ""))
        if name:
            names[name.casefold()].add(identity)
        for alias in row.get("recognition_aliases") or ():
            key = str(alias).strip().casefold()
            if key:
                aliases[key].add(identity)
    unique = {key: next(iter(ids)) for key, ids in aliases.items()
              if len(ids) == 1 and (not names.get(key) or names[key] == ids)}
    return VendorResolver(VendorIndex(vendors), aliases=unique, unconfirmed_names=unconfirmed_names)

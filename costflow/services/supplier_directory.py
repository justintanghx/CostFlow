"""Adapt desktop directory snapshots to the shared expense supplier policy."""

from collections import defaultdict

from .supplier_identity import supplier_resolver


def supplier_resolver_from_index(index, aliases=None):
    """Keep retained spellings and supplemental status through desktop adapters."""
    rows = []
    attached = {row["vendor_id"]: row for row in getattr(index, "supplier_rows", ())}
    by_id = defaultdict(list)
    for name, identity in (aliases or {}).items():
        by_id[str(identity).upper()].append(name)
    for vendor in getattr(index, "all", ()):
        identity = vendor.vendor_id
        row = attached.get(identity, {})
        rows.append({
            **row,
            "vendor_id": identity,
            "vendor_name": vendor.name,
            "vendor_number": vendor.vendor_number,
            "is_supplemental": row.get("is_supplemental", identity.startswith("supplier-auto-")),
            "recognition_aliases": [*(row.get("recognition_aliases") or ()), *by_id[identity.upper()]],
        })
    return supplier_resolver(rows, prefer_standard=True)


def resolve_ordinary_contract_supplier(name, resolver):
    """Recognize a name with v9 and respect explicitly entered directory identifiers."""
    name = str(name or "").strip()
    if not name:
        return "", "", "empty"
    result = resolver.resolve(name)
    index = getattr(resolver, "index", None)
    key = name.upper()
    identified = {}
    if index and (key in index.by_id or key in index.by_number):
        identified = {v.vendor_id: v.name for v in index.all
                      if key in {v.vendor_id.upper(), v.vendor_number.upper()}}
    if result.state == "confirmed" and result.vendor_id:
        identified[result.vendor_id] = result.vendor_name
    if len(identified) > 1 or result.state == "ambiguous":
        return name, "", "ambiguous"
    if identified:
        identity, caption = next(iter(identified.items()))
        return caption, identity, "confirmed"
    from costflow.project_map import non_supplier_label

    if non_supplier_label(name):
        return "", "", "empty"
    return getattr(result, "unlisted_name", "") or name, "", result.state


def contract_supplier(contract, resolver, names_by_id, overrides):
    """Project a contract using the same recipient as FLOW."""

    key = str(contract["id"])
    if key in overrides:
        identity = overrides[key]
        if not identity or identity in names_by_id:
            return names_by_id.get(identity, ""), identity, "user"
    raw = contract["raw_json"] if "raw_json" in contract.keys() else None
    if raw:
        from .contract_source_records import source_contract_packet_from_raw

        packet = source_contract_packet_from_raw(raw)
        if packet is not None:
            name, identity, _ = source_contract_supplier(contract, packet, resolver)
            return name, identity, "confirmed" if identity else "unmatched"
    original = str(contract["vendor_name"] or "").strip()
    imported = str(contract["vendor_id"] or "").strip()
    from .contract_matching import ordinary_vendor_ambiguity

    if not imported and ordinary_vendor_ambiguity(raw):
        return original, "", "ambiguous"
    if not original and imported in names_by_id:
        return names_by_id[imported], imported, "confirmed"
    return resolve_ordinary_contract_supplier(original, resolver)


def source_contract_supplier(head, packet, resolver):
    """Rebind verified SFH evidence without editing raw cells or reviewed obligations."""
    from .contract_source_records import _observed_supplier, source_supplier_name_key

    name, uid = head["vendor_name"] or "", head["vendor_id"] or ""
    unchanged = name, uid, packet
    if "reviewed_obligation" in packet or "reviewed_obligation_sha256" in packet:
        return unchanged
    data = packet["source_contract"]
    display = packet.get("display")
    raw_record = packet.get("raw_record")
    if (not isinstance(display, dict) or not isinstance(raw_record, dict)
            or not isinstance(raw_record.get("fields"), dict)):
        return unchanged
    if uid != data.get("supplier_key", "") or name != display.get("vendor_name", ""):
        return unchanged
    evidence = packet.get("source_supplier")
    observed, _ = _observed_supplier(evidence, packet.get("raw_record"))
    if not observed:
        # Exact matches in early packets omitted the binding. Require a
        # unique original cell before changing a caption or clearing its ID.
        fields = packet["raw_record"]["fields"]
        matches = [key for key, value in fields.items() if isinstance(value, str) and value.strip() == name]
        if len(matches) != 1 or not source_supplier_name_key(name):
            return unchanged
        observed = name
        evidence = {"field": matches[0], "name": name, "match_review": False}
    result = resolver.resolve(observed)
    identity = result.vendor_id if result.state == "confirmed" else ""
    caption = result.vendor_name if identity else (result.unlisted_name or observed)
    review = not identity and result.state != "unmatched"
    if (identity, caption, review) == (uid, name, evidence["match_review"]):
        return unchanged
    return caption, identity, {
        **packet,
        "source_supplier": {**evidence, "match_review": review},
        "source_contract": {**data, "supplier_key": identity},
        "display": {**display, "vendor_name": caption},
    }

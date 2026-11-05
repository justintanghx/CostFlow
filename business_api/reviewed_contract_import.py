"""Append reviewed Lark contracts through the existing authorized import lifecycle.

The boundary independently re-reads the official complete source before preview
and apply. An uploaded source hash is an expectation, never proof of provenance.
This module owns the strict manifest and target checks, not authentication or
transaction commit. Apply must run inside the existing organization writer gate.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit

SCHEMA = "costflow.reviewed-lark-contracts.v1"
SCHEMA_V2 = "costflow.reviewed-lark-contracts.v2"
SOURCE_SCOPE = ("z1wxnr4c1l", "international", "V58pbeYEaahd9HsGjKdu1ifgsCc", "tblFzApsj6DGcpo0")
ROW_KEYS = frozenset({
    "source_identity", "source_record", "project_id", "project_name", "project_revision",
    "vendor_id", "vendor_name", "vendor_revision", "cost_code", "cost_code_revision",
    "final_amount", "currency", "expected_target_project_hash",
})
REGISTRATION_ROW_KEYS = frozenset({
    "source_identity", "source_record", "project_id", "project_name", "project_revision",
    "vendor_id", "vendor_name", "vendor_revision", "contract_amount", "amount_field",
    "vendor_field", "currency", "allocations", "expected_target_ledger_hash",
})
SOURCE_REVIEW_REASONS = frozenset({
    "", "source_project_document_identity_conflict", "source_change_order_parent_unconfirmed",
    "source_quote_signed_relationship_requires_review", "source_explicit_cancellation",
})


def _require(value, message):
    if not value:
        raise ValueError("reviewed_contract_" + message)


def _canonical(value):
    if isinstance(value, (Decimal, float)):
        number = Decimal(str(value))
        _require(number.is_finite(), "nonfinite_number")
        return format(number.normalize(), "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def digest(value):
    return hashlib.sha256(json.dumps(_canonical(value), ensure_ascii=False,
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and all(isinstance(x, dict) and isinstance(x.get("text"), str) for x in value):
        return "".join(x["text"] for x in value).strip()
    return ""


def _money(value):
    _require(type(value) in (str, int, float, Decimal), "amount_invalid")
    try:
        result = Decimal(str(value))
        _require(result.is_finite() and result > 0 and result == result.quantize(Decimal(".01")), "amount_invalid")
    except InvalidOperation as exc:
        raise ValueError("reviewed_contract_amount_invalid") from exc
    return format(result, ".2f")


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _complete_address_core(value):
    """Only a complete single street, optionally followed by city/state/ZIP."""
    from costflow.project_map import _ADDRESS_DOOR_RE, _name_key, normalize_address_core

    if not isinstance(value, str) or any(separator in value for separator in ("\n", "\r", "|")):
        return ""
    name = _name_key(value)
    street, _, location = name.partition(",")
    street, location = street.strip().rstrip("."), location.strip()
    if not _ADDRESS_DOOR_RE.fullmatch(street):
        return ""
    if re.search(r"\b(?:lot|lots|unit|apt|apartment|suite|phase|building|rear)\b", name):
        return ""
    if _ADDRESS_DOOR_RE.search(location):
        return ""
    if location and not re.fullmatch(r"[a-z][a-z .,'-]*,?\s+[a-z]{2}\s+\d{5}(?:-\d{4})?", location):
        return ""
    return normalize_address_core(street)


def _aliases(value):
    if isinstance(value, str):
        value = json.loads(value)
    _require(value is None or isinstance(value, (list, tuple)), "master_aliases_invalid")
    return [name for name in value or () if isinstance(name, str)]


def _project_aliases(master):
    raw = master.get("raw_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    _require(isinstance(raw, dict), "project_aliases_invalid")
    return [master.get("project_name") or "", *_aliases(raw.get("_api_name_aliases"))]


def _unqualified_address_alias_core(value):
    """Derive a street alias only from one complete, unqualified address."""
    from costflow.project_map import _ADDRESS_DOOR_RE, _name_key

    if not isinstance(value, str) or any(separator in value for separator in ("\n", "\r", "|")):
        return ""
    name = _name_key(value)
    if re.search(r"\b(?:units?|lots?|apt|apartment|suite|ste|phase|building|bldg|rear|front|adu)(?:\b|[a-z]\b|\d)", name):
        return ""
    street = _ADDRESS_DOOR_RE.match(name)
    if not street:
        return ""
    location = name[street.end():].strip(" ,.")
    return _complete_address_core(street.group() + (", " + location if location else ""))


def _verify_source_owners(row, projects, vendors):
    from costflow.project_map import _name_key

    source = row["source_record"]["fields"]
    project = source["PROJECT"]
    core = _complete_address_core(project)
    _require(core, "source_project_not_complete_address")
    location = " ".join(_name_key(project).partition(",")[2].replace(",", " ").split())
    project_ids = set()
    for master in projects:
        for alias in _project_aliases(master):
            alias_location = " ".join(_name_key(alias).partition(",")[2].replace(",", " ").split())
            if _complete_address_core(alias) == core and (not location or location == alias_location):
                project_ids.add(master["project_id"])
    _require(project_ids == {row["project_id"]}, "source_project_owner_not_unique")
    vendor = _name_key(_text(source["Awarded Bidder"]))
    vendor_ids = {master["vendor_id"] for master in vendors if vendor in {
        _name_key(name) for name in [master.get("vendor_name") or "", *_aliases(master.get("recognition_aliases"))]
    }}
    _require(vendor_ids == {row["vendor_id"]}, "source_vendor_owner_not_unique")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def parse_reviewed_contract_manifest(payload):
    """Parse a bounded explicit subset; no inferred vendor, price or allocation."""
    if isinstance(payload, (bytes, str)):
        payload = json.loads(payload, object_pairs_hook=_unique_object)
    if isinstance(payload, dict) and payload.get("schema") == SCHEMA_V2:
        return _parse_registration_manifest(payload)
    _require(isinstance(payload, dict) and set(payload) == {"schema", "source_snapshot_sha256", "rows"}, "manifest_shape")
    _require(payload["schema"] == SCHEMA and _sha(payload["source_snapshot_sha256"]), "manifest_identity")
    _require(isinstance(payload["rows"], list) and 1 <= len(payload["rows"]) <= 100, "row_count")
    rows, identities, grains, project_hashes = [], set(), set(), {}
    for source in payload["rows"]:
        _require(isinstance(source, dict) and set(source) == ROW_KEYS, "row_shape")
        row = dict(source)
        identity = row["source_identity"]
        _require(isinstance(identity, list) and len(identity) == 5 and tuple(identity[:4]) == SOURCE_SCOPE
                 and isinstance(identity[4], str) and re.fullmatch(r"rec[A-Za-z0-9]+", identity[4]), "source_identity")
        _require(identity[4] not in identities, "duplicate_source")
        identities.add(identity[4])
        record = row["source_record"]
        _require(isinstance(record, dict) and set(record) == {"record_id", "fields"}
                 and record["record_id"] == identity[4] and isinstance(record["fields"], dict), "source_record")
        fields = record["fields"]
        _require(fields.get("Awarded") is True and _text(fields.get("Awarded Bidder")), "source_not_awarded")
        _require(_text(fields.get("PROJECT")), "source_project_missing")
        # This narrow format represents one primary final amount, never a
        # secondary contract group or a per-house allocation. Zero is present,
        # and equal alternative amounts still require an explicit group review.
        for key in ("Negotiated / Final Amount (1)", "Total Amount per House", "Total Amount per House (1)"):
            value = fields.get(key)
            empty = value is None or value == [] or value == {} or (isinstance(value, str) and not value.strip())
            _require(empty, "alternative_amount_requires_review")
        _require(fields.get("Change Order") in (None, False), "change_order_requires_review")
        _require(not any(value for key, value in fields.items() if key.startswith("Parent items")), "parent_requires_review")
        secondary = _text(fields.get("Awarded Bidder (1)"))
        _require(not secondary or secondary == _text(fields["Awarded Bidder"]), "vendor_group_ambiguous")
        for key in ("project_id", "project_name", "vendor_id", "vendor_name"):
            _require(isinstance(row[key], str) and row[key] == row[key].strip() and 0 < len(row[key]) <= 500, "master_identity")
        for key in ("project_revision", "vendor_revision", "cost_code_revision"):
            _require(type(row[key]) is int and row[key] >= 0, "master_revision")
        _require(isinstance(row["cost_code"], str) and re.fullmatch(r"\d{2}-\d{2}-\d{4}", row["cost_code"]), "cost_code")
        _require(_text(fields.get("Cost Code")) == row["cost_code"], "source_cost_code")
        _require(row["currency"] == "USD", "currency")
        _require(isinstance(row["final_amount"], str) and re.fullmatch(r"\d+\.\d{2}", row["final_amount"]), "amount_decimal_string")
        _require(_money(row["final_amount"]) == _money(fields.get("Negotiated / Final Amount")), "source_final_amount")
        _require(_sha(row["expected_target_project_hash"]), "target_hash")
        prior_hash = project_hashes.setdefault(row["project_id"], row["expected_target_project_hash"])
        _require(prior_hash == row["expected_target_project_hash"], "mixed_project_snapshot")
        grain = (row["project_id"], row["vendor_id"], row["cost_code"])
        _require(grain not in grains, "duplicate_business_grain")
        grains.add(grain)
        row.update({"_reviewed_lark_contract": True,
            "source_snapshot_sha256": payload["source_snapshot_sha256"],
            "source_record_sha256": digest(record), "provider_key": digest(identity),
            "contract_name": (row["cost_code"] + " " + _text(fields.get("Description"))).strip(),
            "contract_amount": row["final_amount"]})
        row["contract_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "costflow:local:contract_ledger:" + row["provider_key"]))
        row["line_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "costflow:local:contract_ledger_line:" + row["provider_key"]))
        rows.append(row)
    return rows


def _registration_money(value):
    """An explicit source zero/credit is data; absence remains NULL, never zero."""
    _require(type(value) in (str, int, float, Decimal), "amount_invalid")
    try:
        result = Decimal(str(value))
        _require(result.is_finite() and result == result.quantize(Decimal(".01")), "amount_invalid")
    except InvalidOperation as exc:
        raise ValueError("reviewed_contract_amount_invalid") from exc
    return format(result, ".2f")


def _signed_drive_document_ids(fields):
    result = set()
    for key in ("Signed Contract Attachment", "Signed Contract Attachment (1)"):
        value = fields.get(key)
        link = value.get("link") if isinstance(value, dict) else value
        if not isinstance(link, str):
            continue
        try:
            parsed = urlsplit(link)
        except ValueError:
            continue
        if parsed.scheme != "https" or parsed.hostname != "drive.google.com":
            continue
        match = re.fullmatch(r"/file/d/([^/]+)(?:/.*)?", parsed.path)
        file_id = (match.group(1) if match else
                   (parse_qs(parsed.query).get("id") or [None])[0]
                   if parsed.path in {"/open", "/uc"} else None)
        if file_id:
            result.add(file_id)
    return result


def _registration_source_records(row):
    return [row["source_record"], *row.get("reviewed_source_alias_records", [])]


def _contract_id_for_source(identity):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "costflow:local:contract_ledger:" + digest(identity)))


def _parse_registration_manifest(payload):
    """Register source contracts without inventing master links or allocations."""
    _require(set(payload) == {"schema", "source_snapshot_sha256", "rows"}
             and _sha(payload["source_snapshot_sha256"]), "manifest_shape")
    _require(isinstance(payload["rows"], list) and 1 <= len(payload["rows"]) <= 6000, "row_count")
    rows, identities, snapshots = [], set(), set()
    for item in payload["rows"]:
        _require(isinstance(item, dict) and REGISTRATION_ROW_KEYS <= set(item)
                 and set(item) <= REGISTRATION_ROW_KEYS | {
                     "review_target_ids", "review_source_reason", "reviewed_source_alias_records",
                     "reviewed_independent_scope"}, "row_shape")
        row = dict(item)
        source_reason = row.setdefault("review_source_reason", "")
        _require(isinstance(source_reason, str) and source_reason in SOURCE_REVIEW_REASONS, "review_source_reason")
        review_targets = row.setdefault("review_target_ids", [])
        _require(isinstance(review_targets, list) and len(review_targets) <= 100
                 and all(isinstance(target, str) and target == target.strip() and 0 < len(target) <= 500
                         for target in review_targets)
                 and len(set(review_targets)) == len(review_targets), "review_target_ids")
        identity = row["source_identity"]
        _require(isinstance(identity, list) and len(identity) == 5 and tuple(identity[:4]) == SOURCE_SCOPE
                 and isinstance(identity[4], str) and re.fullmatch(r"rec[A-Za-z0-9]+", identity[4]), "source_identity")
        _require(identity[4] not in identities, "duplicate_source")
        identities.add(identity[4])
        record = row["source_record"]
        _require(isinstance(record, dict) and set(record) == {"record_id", "fields"}
                 and record["record_id"] == identity[4] and isinstance(record["fields"], dict), "source_record")
        fields = record["fields"]
        _require(fields.get("Awarded") is True, "source_not_awarded")
        if "reviewed_independent_scope" in row:
            evidence = row["reviewed_independent_scope"]
            _require(isinstance(evidence, dict) and set(evidence) == {"source_field", "label"}
                     and isinstance(evidence["source_field"], str)
                     and evidence["source_field"] in {"SOW", "Scope of Work", "Description", "Trade/Materials Needed"},
                     "independent_scope_evidence")
            label = evidence["label"]
            value = fields.get(evidence["source_field"])
            scope_text = (" / ".join(value) if isinstance(value, list) and all(isinstance(part, str) for part in value)
                          else _text(value))
            _require(isinstance(label, str) and label == label.strip() and 1 <= len(label) <= 300
                     and re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", scope_text), "independent_scope_not_in_source")
        aliases = row.get("reviewed_source_alias_records", [])
        _require(isinstance(aliases, list) and len(aliases) <= 100, "source_alias_records")
        documents = _signed_drive_document_ids(fields)
        ignored = {"Bid Amount", "Contract", "Proposals"}
        business_fields = {key: value for key, value in fields.items() if key not in ignored}
        for alias in aliases:
            _require(isinstance(alias, dict) and set(alias) == {"record_id", "fields"}
                     and isinstance(alias["record_id"], str) and re.fullmatch(r"rec[A-Za-z0-9]+", alias["record_id"])
                     and isinstance(alias["fields"], dict), "source_alias_records")
            _require(alias["record_id"] not in identities, "duplicate_source")
            identities.add(alias["record_id"])
            _require(alias["fields"].get("Awarded") is True, "source_not_awarded")
            _require(documents and _signed_drive_document_ids(alias["fields"]) == documents,
                     "source_alias_signed_document_differs")
            _require({key: value for key, value in alias["fields"].items() if key not in ignored} == business_fields,
                     "source_alias_business_fields_differ")
        if aliases:
            row["source_identity_aliases"] = [[*SOURCE_SCOPE, alias["record_id"]] for alias in aliases]
            row["source_alias_record_sha256"] = {alias["record_id"]: digest(alias) for alias in aliases}
        else:
            # Keep older v2 normalized rows and committed receipt fingerprints
            # byte-for-byte compatible when no source aliases are supplied.
            row.pop("reviewed_source_alias_records", None)
        for key in ("project_id", "project_name", "vendor_id", "vendor_name"):
            _require(isinstance(row[key], str) and row[key] == row[key].strip() and len(row[key]) <= 2000,
                     "master_identity")
        for kind in ("project", "vendor"):
            revision = row[kind + "_revision"]
            _require((type(revision) is int and revision >= 0) if row[kind + "_id"] else revision is None,
                     "master_revision")
        if not row["project_id"]:
            _require(row["project_name"] == _text(fields.get("PROJECT")), "source_project_name")
        vendor_field = row["vendor_field"]
        _require(vendor_field in (None, "Awarded Bidder", "Bidders Request", "Awarded Bidder (1)"), "vendor_field")
        source_vendor = _text(fields.get(vendor_field)) if vendor_field else ""
        if vendor_field:
            _require(source_vendor, "source_vendor_missing")
        else:
            _require(not any(_text(fields.get(key)) for key in
                             ("Awarded Bidder", "Bidders Request", "Awarded Bidder (1)")), "source_vendor_not_missing")
        if not row["vendor_id"]:
            _require(row["vendor_name"] == source_vendor, "source_vendor_name")
        amount_field = row["amount_field"]
        _require(amount_field in (None, "Negotiated / Final Amount"), "amount_field")
        _require(row["currency"] == "USD", "currency")
        if amount_field is None:
            _require(row["contract_amount"] is None, "unknown_amount_must_be_null")
        else:
            _require(isinstance(row["contract_amount"], str)
                     and row["contract_amount"] == _registration_money(row["contract_amount"])
                     and row["contract_amount"] == _registration_money(fields.get(amount_field)), "source_amount")
        # The checked bid is retained in source_record. No authoritative SFH
        # policy equates Bid Amount with final contract money, so it is not
        # promoted here; a bid-only contract is registered with a NULL amount.
        if amount_field == "Negotiated / Final Amount":
            primary = _text(fields.get("Awarded Bidder"))
            requested = _text(fields.get("Bidders Request"))
            _require(source_vendor == primary if primary else source_vendor == requested,
                     "final_award_pair_requires_review")
        allocations = row["allocations"]
        _require(isinstance(allocations, list) and len(allocations) <= 1, "allocation_requires_source_split")
        row["cost_code"], row["cost_code_revision"], row["line_id"] = "", None, None
        if allocations:
            allocation = allocations[0]
            _require(isinstance(allocation, dict) and set(allocation) ==
                     {"cost_code", "cost_code_revision", "split_amount"}, "allocation_shape")
            code = allocation["cost_code"]
            _require(row["project_id"] and row["contract_amount"] is not None
                     and isinstance(code, str) and re.fullmatch(r"\d{2}-\d{2}-\d{4}", code)
                     and _text(fields.get("Cost Code")) == code, "allocation_requires_source_split")
            _require(fields.get("Change Order") in (None, False) and not any(
                isinstance(value, dict) and (value.get("link_record_ids") or value.get("record_ids"))
                for key, value in fields.items() if key.startswith("Parent items")), "allocation_parent_or_change_order_requires_review")
            _require(type(allocation["cost_code_revision"]) is int and allocation["cost_code_revision"] >= 0,
                     "master_revision")
            _require(allocation["split_amount"] == row["contract_amount"], "allocation_total")
            row["cost_code"], row["cost_code_revision"] = code, allocation["cost_code_revision"]
        _require(_sha(row["expected_target_ledger_hash"]), "target_hash")
        snapshots.add(row["expected_target_ledger_hash"])
        row.update({"_reviewed_lark_contract": True, "reviewed_import_schema": SCHEMA_V2,
                    "source_snapshot_sha256": payload["source_snapshot_sha256"],
                    "source_record_sha256": digest(record), "provider_key": digest(identity),
                    "contract_name": (_text(fields.get("Cost Code")) + " " + _text(fields.get("Description"))).strip(),
                    "final_amount": row["contract_amount"]})
        if row.get("reviewed_independent_scope"):
            # Native financial deduplication includes contract_name, not raw/SOW.
            # Keep explicitly reviewed component scope visible and distinguishable.
            row["contract_name"] += " | " + row["reviewed_independent_scope"]["label"]
        row["contract_id"] = _contract_id_for_source(identity)
        if allocations:
            row["line_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "costflow:local:contract_ledger_line:" + row["provider_key"]))
        rows.append(row)
    _require(len(snapshots) == 1, "mixed_ledger_snapshot")
    _require(len(identities) <= 6000, "source_record_count")
    return rows


def target_project_hash(snapshot):
    """All columns, including deleted/manual rows; sort heads/lines by id, overrides by row_id."""
    _require(set(snapshot) == {"heads", "lines", "overrides"}, "snapshot_shape")
    return digest({key: sorted(snapshot[key], key=lambda row: row["row_id" if key == "overrides" else "id"])
                   for key in ("heads", "lines", "overrides")})


async def load_project_snapshot(cur, *, org_id, project_id):
    """Read-only: callers provide REPEATABLE READ for preview or writer gates for apply."""
    await cur.execute("select * from cloud_contract_ledger where org_id=%s and (project_id=%s or id in "
        "(select contract_id from cloud_contract_ledger_lines where org_id=%s and project_id=%s))",
        (org_id, project_id, org_id, project_id))
    heads = [dict(row) for row in await cur.fetchall()]
    head_ids = [row["id"] for row in heads]
    await cur.execute("select * from cloud_contract_ledger_lines where org_id=%s and (project_id=%s or contract_id=any(%s::text[]))",
                      (org_id, project_id, head_ids))
    lines = [dict(row) for row in await cur.fetchall()]
    line_ids = {row["id"] for row in lines}
    await cur.execute("select * from cloud_contract_row_overrides where org_id=%s", (org_id,))
    overrides = []
    for item in await cur.fetchall():
        row = dict(item)
        contracts = json.loads(row.get("contract_ids_json") or "[]")
        raw = json.loads(row.get("raw_json") or "{}")
        _require(isinstance(contracts, list) and isinstance(raw, dict), "override_shape")
        if set(contracts).intersection(head_ids) or raw.get("allocation_line_id") in line_ids:
            overrides.append(row)
    return {"heads": heads, "lines": lines, "overrides": overrides}


def _assert_no_collision(row, snapshot):
    for head in snapshot["heads"]:
        if head["id"] == row["contract_id"]:
            raise ValueError("reviewed_contract_existing_target")
        amount = head.get("contract_amount")
        same_amount = amount is not None and Decimal(str(amount)) == Decimal(row["final_amount"])
        codes = {line["scope_cost_code"] for line in snapshot["lines"] if line["contract_id"] == head["id"]}
        same_vendor = (head.get("vendor_id") == row["vendor_id"] or
            _text(head.get("vendor_name")).casefold() in {row["vendor_name"].casefold(),
                _text(row["source_record"]["fields"]["Awarded Bidder"]).casefold()})
        # These are conflict candidates, never automatic duplicate decisions.
        if (same_vendor or same_amount or (not head.get("vendor_id") and row["cost_code"] in codes)
                or head.get("contract_name") == row["contract_name"]):
            raise ValueError("reviewed_contract_existing_identity_requires_review")


async def review_contract_targets(cur, rows, *, org_id):
    """Recheck reviewed snapshots and absence without locks or mutations."""
    _require(org_id == "local" and rows and all(row.get("_reviewed_lark_contract") is True for row in rows), "target_scope")
    if rows[0].get("reviewed_import_schema") == SCHEMA_V2:
        return await _review_registrations(cur, rows, org_id=org_id)
    reparsed = parse_reviewed_contract_manifest({"schema": SCHEMA,
        "source_snapshot_sha256": rows[0]["source_snapshot_sha256"],
        "rows": [{key: row[key] for key in ROW_KEYS} for row in rows]})
    _require(rows == reparsed, "parsed_state_changed")
    await cur.execute("select project_id,project_name,raw_json,revision from cloud_project_master "
                      "where org_id=%s and coalesce(is_deleted,0)=0", (org_id,))
    projects = [dict(master) for master in await cur.fetchall()]
    await cur.execute("select vendor_id,vendor_name,recognition_aliases,revision from cloud_vendor_master "
                      "where org_id=%s and coalesce(is_deleted,0)=0", (org_id,))
    vendors = [dict(master) for master in await cur.fetchall()]
    snapshots = {}
    for row in rows:
        _verify_source_owners(row, projects, vendors)
        for table, id_column, name_column, key, revision in (
            ("cloud_project_master", "project_id", "project_name", "project_id", "project_revision"),
            ("cloud_vendor_master", "vendor_id", "vendor_name", "vendor_id", "vendor_revision"),
            ("cloud_cost_code_dict", "code", None, "cost_code", "cost_code_revision"),
        ):
            # Identifiers are fixed literals above; all user data is parameterized.
            await cur.execute(f"select * from {table} where org_id=%s and {id_column}=%s", (org_id, row[key]))
            master = await cur.fetchone()
            _require(master and not master["is_deleted"] and master["revision"] == row[revision], "master_changed")
            if name_column:
                _require(master[name_column] == row[name_column], "master_name_changed")
        if row["project_id"] not in snapshots:
            snapshots[row["project_id"]] = await load_project_snapshot(cur, org_id=org_id, project_id=row["project_id"])
        snapshot = snapshots[row["project_id"]]
        _require(target_project_hash(snapshot) == row["expected_target_project_hash"], "target_changed")
        _assert_no_collision(row, snapshot)
        await cur.execute("select 1 from business_api_entity_bindings where org_id=%s and entity_type='contract_ledger' "
            "and (provider_key=%s or entity_id=%s)", (org_id, row["provider_key"], row["contract_id"]))
        _require(await cur.fetchone() is None, "already_bound_use_original_run")
        await cur.execute("select 1 from cloud_contract_ledger where org_id=%s and id=%s union all "
            "select 1 from cloud_contract_ledger_lines where org_id=%s and id=%s union all "
            "select 1 from business_revisions where entity_key=any(%s::text[])",
            (org_id, row["contract_id"], org_id, row["line_id"],
             ["contract_ledger:" + row["contract_id"], "contract_ledger_line:" + row["line_id"]]))
        _require(await cur.fetchone() is None, "identity_or_history_exists")
    return {"schema": SCHEMA, "confirm_allowed": True, "new_count": len(rows), "update_count": 0,
        "restore_count": 0, "currency": "USD", "total_amount": format(sum(Decimal(row["final_amount"]) for row in rows), ".2f"),
        "source_record_ids": [row["source_identity"][4] for row in rows],
        "contract_ids": [row["contract_id"] for row in rows],
        "contracts": [{"source_record_id": row["source_identity"][4], "contract_id": row["contract_id"],
            "project_name": row["project_name"], "vendor_name": row["vendor_name"],
            "cost_code": row["cost_code"], "final_amount": row["final_amount"]} for row in rows]}


async def load_ledger_snapshot(cur, *, org_id):
    """Unassigned sources must also be checked against already assigned heads."""
    result = {}
    for key, table in (("heads", "cloud_contract_ledger"), ("lines", "cloud_contract_ledger_lines"),
                       ("overrides", "cloud_contract_row_overrides")):
        await cur.execute(f"select * from {table} where org_id=%s", (org_id,))
        result[key] = [dict(row) for row in await cur.fetchall()]
    return result


def _json_object(value):
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else {}
    return value if isinstance(value, dict) else {}


def _document_links(fields):
    result = set()
    for key in ("Signed Contract Attachment", "Signed Contract Attachment (1)"):
        value = fields.get(key)
        if isinstance(value, dict):
            link = value.get("link") or value.get("url")
            if isinstance(link, str) and link.strip():
                result.add(link.strip())
    return result


def _shared_source_document_records(rows):
    """A shared observed document requires grain review, never amount deduplication."""
    documents = {}
    for row in rows:
        fields = row["source_record"]["fields"]
        identities = set()
        attachments = fields.get("Contract")
        for attachment in attachments if isinstance(attachments, list) else []:
            token = attachment.get("file_token") if isinstance(attachment, dict) else None
            if isinstance(token, str) and token:
                identities.add("lark:contract-file:" + token)
        for field in ("Signed Contract Attachment", "Signed Contract Attachment (1)"):
            value = fields.get(field)
            link = value.get("link") if isinstance(value, dict) else value
            if not isinstance(link, str) or not link:
                continue
            try:
                parsed = urlsplit(link)
            except ValueError:
                continue
            if parsed.hostname == "drive.google.com":
                match = re.match(r"/file/d/([^/]+)", parsed.path)
                file_id = (match.group(1) if match else
                           (parse_qs(parsed.query).get("id") or [None])[0]
                           if parsed.path in {"/open", "/uc"} else None)
                if file_id:
                    identities.add("gdrive:file:" + file_id)
                # Drive folders are not a contract document identity.
            elif parsed.scheme == "https":
                identities.add("signed-url:" + link)
        for identity in identities:
            documents.setdefault(identity, set()).add(row["source_identity"][4])
    return {record_id for records in documents.values() if len(records) > 1 for record_id in records}


def _registration_project_index(projects):
    """Use the native project resolver with every active parent and child intact."""
    from costflow.project_map import ProjectIndex, ProjectResolver, _name_key, make_project

    native, owners, historical_cores, current_cores = [], {}, {}, {}
    for master in projects:
        raw = _json_object(master.get("raw_json"))
        native.append(make_project(master["project_id"], master["project_name"], raw.get("parent_id"),
                                   project_number=master.get("project_number") or master["project_id"]))
        for alias in _project_aliases(master):
            if _name_key(alias):
                owners.setdefault(_name_key(alias), set()).add(master["project_id"])
        for alias in _aliases(raw.get("_api_name_aliases")):
            core = _unqualified_address_alias_core(alias)
            if core:
                historical_cores.setdefault(core, set()).add(master["project_id"])
        current_core = _unqualified_address_alias_core(master["project_name"])
        if current_core:
            current_cores.setdefault(current_core, set()).add(master["project_id"])
    # Historical unqualified addresses retain their UID after display names gain
    # units. Current unqualified owners still participate in ambiguity checks.
    for core, ids in historical_cores.items():
        owners.setdefault(core, set()).update(ids | current_cores.get(core, set()))
    aliases = {name: next(iter(ids)) for name, ids in owners.items() if len(ids) == 1}
    return ProjectResolver(ProjectIndex(native), aliases=aliases), owners


def _registration_project_match(name, project_index):
    """Only native confirmed, single-UID evidence binds a header to a project."""
    from costflow.project_map import _name_key

    resolver, exact_owners = project_index
    resolutions = resolver.resolve_text(name)
    possible, confirmed = set(), set()
    states = []
    for result in resolutions:
        exact = set(exact_owners.get(_name_key(result.raw_token), set()))
        bare_core = _complete_address_core(result.raw_token) if "," not in result.raw_token else ""
        if bare_core:
            exact.update(exact_owners.get(bare_core, set()))
        if len(exact) > 1:
            possible.update(exact)
            states.append("ambiguous")
            continue
        states.append(result.state)
        if result.state == "confirmed" and result.project_id:
            confirmed.add(result.project_id)
            possible.add(result.project_id)
        elif result.state == "ambiguous":
            possible.update(candidate.project_id for candidate in result.candidates if candidate.project_id)
    linked = next(iter(confirmed)) if states and all(state == "confirmed" for state in states) and len(confirmed) == 1 else ""
    return {"project_id": linked, "possible_project_ids": possible,
            "state": "confirmed" if linked else "ambiguous" if "ambiguous" in states or len(confirmed) > 1
            else "suggested" if "suggested" in states else "unmatched"}


def _native_vendor_candidate_match(first, second):
    """Use native exact/normalized vendor evidence only to request review."""
    from costflow.project_map import VendorIndex, _vendor_profile

    left, right = _vendor_profile(first, strict=True), _vendor_profile(second, strict=True)
    return bool(left["raw"] and right["raw"] and (
        left["raw"].casefold() == right["raw"].casefold()
        or len(left["key"]) >= 3 and left["key"] == right["key"]
        and not VendorIndex._legal_conflict(left, right)))


def _native_cost_code_candidate_match(first, second):
    """Native parent/child evidence requests review; it never reallocates money."""
    from costflow.cost_rollup import code_ancestors
    from costflow.services.cost_code_utils import explicit_cost_code

    left, right = explicit_cost_code(first), explicit_cost_code(second)
    return bool(left and right and (left == right or left in code_ancestors(right) or right in code_ancestors(left)))


def _legacy_project_candidate_ids(name, project_index):
    """Suggestions can withhold a possible duplicate, never assign a project."""
    candidates = set(_registration_project_match(name, project_index)["possible_project_ids"])
    for resolution in project_index[0].resolve_text(name):
        if resolution.state == "suggested":
            if resolution.project_id:
                candidates.add(resolution.project_id)
            candidates.update(candidate.project_id for candidate in resolution.candidates if candidate.project_id)
    return candidates


def _source_scope_text(value):
    return " / ".join(value) if isinstance(value, list) and all(isinstance(part, str) for part in value) else _text(value)


def _source_document_identities(fields):
    identities = {"drive:" + value for value in _signed_drive_document_ids(fields)}
    identities.update("url:" + value for value in _document_links(fields))
    for field in ("Contract", "Proposals"):
        attachments = fields.get(field)
        for item in attachments if isinstance(attachments, list) else []:
            token = item.get("file_token") if isinstance(item, dict) else None
            if isinstance(token, str) and token:
                identities.add("lark:" + token)
    return identities


def _distinct_source_trade_at_address(row, head, raw, historical_fields):
    """Do not mistake a bare address caption for equal, explicitly distinct work."""
    from costflow.project_map import _name_key

    if not row.get("reviewed_independent_scope") or raw.get("user_edited") is not False:
        return False
    record = raw.get("source_record")
    if not isinstance(record, dict) or raw.get("source_record_sha256") != digest(record) or raw.get("source_alias_records"):
        return False
    address = _text(historical_fields.get("PROJECT"))
    if (_name_key(head.get("contract_name") or "") != _name_key(address)
            or not _unqualified_address_alias_core(address)):
        return False
    fields = row["source_record"]["fields"]
    trades = []
    for source in (fields, historical_fields):
        trade = source.get("Trade/Materials Needed")
        if isinstance(trade, list) and len(trade) != 1:
            return False
        trades.append(_name_key(_source_scope_text(trade)))
    if not all(trades) or any(re.search(r"(?<!\w)" + re.escape(first) + r"(?!\w)", second)
                             for first, second in (trades, trades[::-1])):
        return False
    current_documents, old_documents = _source_document_identities(fields), _source_document_identities(historical_fields)
    return bool(current_documents and old_documents and not current_documents & old_documents)


def _legacy_overlap_ids(row, heads, projects, vendors, line_codes, project_index=None, project_matches=None):
    """Evidence for review, never a same-vendor/amount deduplication rule."""
    from costflow.project_map import _name_key

    fields = row["source_record"]["fields"]
    documents = _document_links(fields)
    vendor_names = {row["vendor_name"], _text(fields.get(row["vendor_field"]))} - {""}
    vendor_owners = [master for master in vendors if any(_native_vendor_candidate_match(name, alias)
        for name in vendor_names for alias in [master.get("vendor_name") or "", *_aliases(master.get("recognition_aliases"))])]
    if len(vendor_owners) == 1:
        vendor_names.update(alias for alias in [vendor_owners[0].get("vendor_name") or "",
                            *_aliases(vendor_owners[0].get("recognition_aliases"))] if alias)
    names = {_name_key(row["contract_name"]),
             _name_key((_text(fields.get("Cost Code")) + " " + _text(fields.get("Description"))).strip())} - {""}
    source_codes = set(re.findall(r"(?<!\d)\d{2}-\d{2}-\d{4}(?!\d)", _text(fields.get("Cost Code"))))
    source_projects = {_name_key(_text(fields.get("PROJECT"))), _name_key(row["project_name"])} - {""}
    project_index = project_index or _registration_project_index(projects)
    project_matches = {} if project_matches is None else project_matches
    possible_projects = _legacy_project_candidate_ids(_text(fields.get("PROJECT")), project_index)
    if row["project_id"]:
        possible_projects = possible_projects | {row["project_id"]}
    if row["project_id"]:
        owner = next((master for master in projects if master["project_id"] == row["project_id"]), None)
        if owner:
            source_projects.update(_name_key(alias) for alias in _project_aliases(owner) if alias)
    result = []
    for head in heads:
        raw = _json_object(head.get("raw_json"))
        source_record = _json_object(raw.get("source_record"))
        historical_fields = _json_object(source_record.get("fields"))
        historical_names = [head.get("project_id") or "", raw.get("source_project_name") or "",
                            _text(historical_fields.get("PROJECT"))]
        if isinstance(raw.get("project_ids"), list):
            historical_names.extend(value for value in raw["project_ids"] if isinstance(value, str))
        same_project = ((row["project_id"] and row["project_id"] == head.get("project_id"))
                        or head.get("project_id") in possible_projects
                        or bool(source_projects & {_name_key(value) for value in historical_names if value}))
        if not same_project and possible_projects:
            for name in historical_names:
                if name and name not in project_matches:
                    project_matches[name] = _legacy_project_candidate_ids(name, project_index)
                if possible_projects & project_matches.get(name, set()):
                    same_project = True
                    break
        document_match = bool(documents & {str(head.get(key) or "").strip() for key in ("preview_url", "download_url")})
        same_vendor = any(_native_vendor_candidate_match(head.get("vendor_name") or "", name) for name in vendor_names)
        same_scope = _name_key(head.get("contract_name") or "") in names
        scope = row.get("reviewed_independent_scope")
        if scope:
            if same_scope and _distinct_source_trade_at_address(row, head, raw, historical_fields):
                same_scope = False
            historical_scope = " ".join(_name_key(value) for value in (
                head.get("contract_name") or "", head.get("remark") or "",
                *(_source_scope_text(historical_fields.get(key)) for key in
                  {scope["source_field"], "Trade/Materials Needed", "SOW", "Scope of Work"})))
            same_scope = same_scope or bool(re.search(r"(?<!\w)" + re.escape(_name_key(scope["label"])) + r"(?!\w)", historical_scope))
        historical_codes = line_codes.get(head["id"], set()) | set(re.findall(
            r"(?<!\d)\d{2}-\d{2}-\d{4}(?!\d)", str(head.get("contract_name") or "")))
        same_code = any(_native_cost_code_candidate_match(source, old) for source in source_codes for old in historical_codes)
        if document_match or (same_project and same_vendor and (same_scope or same_code)):
            result.append(head["id"])
    return result


def _verify_registration_owners(row, projects, vendors, project_index=None):
    from costflow.project_map import _name_key

    fields = row["source_record"]["fields"]
    if row["project_id"]:
        matched = _registration_project_match(_text(fields.get("PROJECT")),
                                               project_index or _registration_project_index(projects))
        _require(matched["project_id"] == row["project_id"], "source_project_owner_not_unique")
    if row["vendor_id"]:
        name = _name_key(_text(fields.get(row["vendor_field"])))
        exact = {master["vendor_id"] for master in vendors if name in {_name_key(alias) for alias in
                 [master.get("vendor_name") or "", *_aliases(master.get("recognition_aliases"))]}}
        _require(exact == {row["vendor_id"]}, "source_vendor_owner_not_unique")


async def _review_registrations(cur, rows, *, org_id):
    reparsed = parse_reviewed_contract_manifest({"schema": SCHEMA_V2,
        "source_snapshot_sha256": rows[0]["source_snapshot_sha256"],
        "rows": [{**{key: row[key] for key in REGISTRATION_ROW_KEYS},
                  "review_target_ids": row["review_target_ids"],
                  "review_source_reason": row["review_source_reason"],
                  **({"reviewed_source_alias_records": row["reviewed_source_alias_records"]}
                     if row.get("reviewed_source_alias_records") else {}),
                  **({"reviewed_independent_scope": row["reviewed_independent_scope"]}
                     if row.get("reviewed_independent_scope") else {})} for row in rows]})
    _require(rows == reparsed, "parsed_state_changed")
    snapshot = await load_ledger_snapshot(cur, org_id=org_id)
    _require(target_project_hash(snapshot) == rows[0]["expected_target_ledger_hash"], "target_changed")
    await cur.execute("select project_id,project_name,raw_json,revision from cloud_project_master "
                      "where org_id=%s and coalesce(is_deleted,0)=0", (org_id,))
    projects = [dict(master) for master in await cur.fetchall()]
    project_index = _registration_project_index(projects)
    await cur.execute("select vendor_id,vendor_name,recognition_aliases,revision from cloud_vendor_master "
                      "where org_id=%s and coalesce(is_deleted,0)=0", (org_id,))
    vendors = [dict(master) for master in await cur.fetchall()]
    await cur.execute("select * from business_api_entity_bindings where org_id=%s and entity_type='contract_ledger'", (org_id,))
    bindings = [dict(binding) for binding in await cur.fetchall()]
    heads = {head["id"]: head for head in snapshot["heads"]}
    binding_keys = {binding["provider_key"]: binding for binding in bindings}
    source_heads = {}
    for head in snapshot["heads"]:
        raw = _json_object(head.get("raw_json"))
        for identity in [raw.get("source_identity"), *(raw.get("source_identity_aliases") or [])]:
            if isinstance(identity, list) and len(identity) == 5 and tuple(identity[:4]) == SOURCE_SCOPE:
                source_heads.setdefault(digest(identity), set()).add(head["id"])
    # Revision histories are retained identities even if their current row was removed.
    source_entity_ids = {}
    for row in rows:
        identities = [row["source_identity"], *row.get("source_identity_aliases", [])]
        contracts = {_contract_id_for_source(identity) for identity in identities}
        lines = {str(uuid.uuid5(uuid.NAMESPACE_URL, "costflow:local:contract_ledger_line:" + digest(identity)))
                 for identity in identities[1:]}
        if row["line_id"]:
            lines.add(row["line_id"])
        source_entity_ids[row["contract_id"]] = (contracts, lines)
    await cur.execute("select entity_key from business_revisions where entity_key=any(%s::text[])",
                      ([prefix + identity for contracts, lines in source_entity_ids.values()
                        for prefix, ids in (("contract_ledger:", contracts), ("contract_ledger_line:", lines))
                        for identity in sorted(ids)],))
    history = {item["entity_key"] for item in await cur.fetchall()}
    line_ids = {line["id"] for line in snapshot["lines"]}
    line_codes = {}
    for line in snapshot["lines"]:
        line_codes.setdefault(line["contract_id"], set()).add(str(line.get("scope_cost_code") or "").strip())
    shared_document_records = _shared_source_document_records(rows)
    historical_project_matches = {}
    contracts, new_ids, existing, conflicts = [], [], [], []
    for row in rows:
        _require(set(row["review_target_ids"]).issubset(heads), "review_target_missing")
        _verify_registration_owners(row, projects, vendors, project_index)
        for masters, key, name_key in ((projects, "project", "project_name"), (vendors, "vendor", "vendor_name")):
            if row[key + "_id"]:
                master = next((item for item in masters if item[key + "_id"] == row[key + "_id"]), None)
                _require(master and master["revision"] == row[key + "_revision"]
                         and master[name_key] == row[name_key], "master_changed")
        if row["cost_code"]:
            await cur.execute("select revision,is_deleted from cloud_cost_code_dict where org_id=%s and code=%s",
                              (org_id, row["cost_code"]))
            master = await cur.fetchone()
            _require(master and not master["is_deleted"] and master["revision"] == row["cost_code_revision"], "master_changed")
        identities = [row["source_identity"], *row.get("source_identity_aliases", [])]
        targets_by_source = []
        for source_identity in identities:
            provider_key = digest(source_identity)
            targets = set(source_heads.get(provider_key, set()))
            binding = binding_keys.get(provider_key)
            if binding:
                identity = binding["provider_identity"]
                if isinstance(identity, str):
                    identity = json.loads(identity)
                _require(identity == source_identity, "provider_identity_conflict")
                targets.add(binding["entity_id"])
            targets_by_source.append(targets)
        matched = set().union(*targets_by_source)
        status, reason, existing_id = "new", "", None
        if matched:
            if len(matched) != 1 or not matched.issubset(heads):
                status, reason = "conflict", "source_identity_has_multiple_or_missing_targets"
            elif not all(targets == matched for targets in targets_by_source):
                status, reason = "conflict", "source_aliases_not_all_bound_to_same_existing_contract"
            else:
                existing_id = next(iter(matched))
                status = "preserved_deleted" if heads[existing_id].get("is_deleted") else "already_present"
                reason = "existing_source_contract_preserved"
        elif (source_entity_ids[row["contract_id"]][0] & heads.keys()
              or source_entity_ids[row["contract_id"]][1] & line_ids
              or any(prefix + identity in history for prefix, ids in zip(
                  ("contract_ledger:", "contract_ledger_line:"), source_entity_ids[row["contract_id"]], strict=True) for identity in ids)):
            status, reason = "conflict", "identity_or_history_exists_without_source_proof"
        legacy_ids = []
        if status == "new":
            legacy_ids = _legacy_overlap_ids(row, snapshot["heads"], projects, vendors, line_codes, project_index,
                                             historical_project_matches)
            if legacy_ids:
                status, reason = "conflict", "existing_document_or_project_vendor_scope_or_code_requires_review"
            if row["review_target_ids"]:
                legacy_ids = sorted(set(legacy_ids) | set(row["review_target_ids"]))
                status, reason = "conflict", "operator_identified_existing_contract_requires_review"
            source_winner = _text(row["source_record"]["fields"].get("Awarded Bidder")).casefold()
            if source_winner in {"rejected", "cancel", "cancelled", "canceled"}:
                status, reason = "conflict", "source_award_checkbox_and_winner_disagree"
        if (status == "new" and row["source_identity"][4] in shared_document_records
                and not row.get("reviewed_independent_scope")):
            status, reason = "conflict", "source_shared_contract_document_grain_requires_review"
        if status == "new" and row["review_source_reason"]:
            status, reason = "conflict", row["review_source_reason"]
        detail = {"source_record_id": row["source_identity"][4], "contract_id": row["contract_id"],
            "existing_contract_id": existing_id, "project_name": row["project_name"],
            "source_project_name": _text(row["source_record"]["fields"].get("PROJECT")),
            "vendor_name": row["vendor_name"], "cost_code": row["cost_code"],
            "final_amount": row["contract_amount"], "registration_state": status, "reason": reason,
            "review_source_reason": row["review_source_reason"],
            "possible_existing_contract_ids": legacy_ids}
        if row.get("reviewed_source_alias_records"):
            detail["source_record_ids"] = [record["record_id"] for record in _registration_source_records(row)]
        if row.get("reviewed_independent_scope"):
            detail.update(contract_name=row["contract_name"], reviewed_independent_scope=row["reviewed_independent_scope"])
        contracts.append(detail)
        if status == "new":
            new_ids.append(row["contract_id"])
        elif status == "already_present":
            existing.append(detail)
        else:
            conflicts.append(detail)
    return {"schema": SCHEMA_V2, "source_binding_mode": "contract_raw_and_mutation_audit",
        "confirm_allowed": True, "new_count": len(new_ids), "update_count": 0,
        "restore_count": 0, "already_present_count": len(existing), "conflict_count": len(conflicts),
        "currency": "USD", "total_amount": format(sum((Decimal(row["contract_amount"]) for row in rows
            if row["contract_amount"] is not None), Decimal(0)), ".2f"),
        "unknown_amount_count": sum(row["contract_amount"] is None for row in rows),
        "unassigned_project_count": sum(not row["project_id"] for row in rows),
        "source_record_ids": [record["record_id"] for row in rows for record in _registration_source_records(row)],
        "source_records_covered": sum(len(_registration_source_records(row)) for row in rows if row["contract_id"] in new_ids),
        "contract_ids": [row["contract_id"] for row in rows], "created_contract_ids": new_ids,
        "created_line_ids": [row["line_id"] for row in rows if row["contract_id"] in new_ids and row["line_id"]],
        "already_present": existing, "conflicts": conflicts, "contracts": contracts}


async def append_reviewed_contracts(cur, rows, *, user):
    """Append contracts atomically, retaining native source identity and audit.

    V2 stores identity on the contract itself: the deployed master binding table
    accepts projects only. Existing source identities are preserved by review;
    same-run replay belongs to the durable transaction receipt.
    """
    from psycopg.types.json import Jsonb

    from .contract_edit_history import publish_cascade_line_revisions
    from .financial_ledger_accounting import lock_accounting_mutation_scopes
    from .models import MutationDryRunRequest

    registration = rows and rows[0].get("reviewed_import_schema") == SCHEMA_V2
    from .server_database_principal import ServerDatabasePrincipal, verify_server_database_principal

    if type(user) is ServerDatabasePrincipal:
        await verify_server_database_principal(cur, user, rows)
    elif registration:
        from .secure_file_imports import ImportAuthorizationError

        if user.org_id != "local" or (user.role not in {"admin", "super_admin"} and
                (any(not row["project_id"] for row in rows)
                 or not {row["project_id"] for row in rows}.issubset(set(user.project_ids)))):
            raise ImportAuthorizationError("reviewed_contract_project_scope_denied")
    await lock_accounting_mutation_scopes(cur, [MutationDryRunRequest(
        operation="upsert", entity_type="contract_ledger", entity_id=row["contract_id"],
        client_mutation_id="reviewed-import:" + row["provider_key"],
        payload={"project_id": row["project_id"], "project_name": row["project_name"] if row["project_id"] else ""},
    ) for row in rows], user)
    for table, key, value_key in (
        ("cloud_project_master", "project_id", "project_id"),
        ("cloud_vendor_master", "vendor_id", "vendor_id"),
        ("cloud_cost_code_dict", "code", "cost_code"),
    ):
        await cur.execute(f"select {key} from {table} where org_id=%s and {key}=any(%s::text[]) "
            f"order by {key} for share", (user.org_id, sorted({row[value_key] for row in rows if row[value_key]})))
        await cur.fetchall()
    review = await review_contract_targets(cur, rows, org_id=user.org_id)
    if registration:
        new_ids = set(review["created_contract_ids"])
        rows = [row for row in rows if row["contract_id"] in new_ids]
    now = datetime.now(UTC).isoformat()
    for row in rows:
        values = {"contract_name": row["contract_name"], "vendor_id": row["vendor_id"],
            "vendor_name": row["vendor_name"], "contract_amount": row["final_amount"], "signed_date": "",
            "remark": "", "project_id": row["project_id"], "contracting_method": "", "award_status": "中标",
            "preview_url": "https://z1wxnr4c1l.larksuite.com/base/" + SOURCE_SCOPE[2] + "?table=" + SOURCE_SCOPE[3] + "&record=" + row["source_identity"][4],
            "download_url": ""}
        raw = {"source_identity": row["source_identity"], "source_record": row["source_record"],
            "source_snapshot_sha256": row["source_snapshot_sha256"], "source_record_sha256": row["source_record_sha256"],
            "reviewed_import_schema": SCHEMA_V2 if registration else SCHEMA, "user_edited": False}
        if registration:
            raw.update({"source_project_name": _text(row["source_record"]["fields"].get("PROJECT")),
                        "source_binding_mode": "contract_raw_and_mutation_audit",
                        "source_provider_key": row["provider_key"],
                        "source_vendor_field": row["vendor_field"], "source_amount_field": row["amount_field"],
                        "allocation_state": "allocated" if row["line_id"] else "unallocated"})
            if row.get("reviewed_source_alias_records"):
                raw.update({"source_identity_aliases": row["source_identity_aliases"],
                            "source_alias_records": row["reviewed_source_alias_records"],
                            "source_alias_record_sha256": row["source_alias_record_sha256"]})
            if row.get("reviewed_independent_scope"):
                raw["reviewed_independent_scope"] = row["reviewed_independent_scope"]
            if row["contract_amount"] is None and row["source_record"]["fields"].get("Negotiated / Final Amount") not in (None, ""):
                raw["source_amount_review_required"] = True
                values["remark"] = "source_amount_review_required: 原始最终金额需核实合同范围，暂未计入合同金额。"
        await cur.execute("insert into cloud_contract_ledger(id,org_id,contract_name,vendor_id,vendor_name,contract_amount,"
            "signed_date,remark,project_id,contracting_method,award_status,preview_url,download_url,"
            "created_at,updated_at,revision,is_deleted,deleted_at,raw_json) "
            "values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,0,null,%s)",
            (row["contract_id"], user.org_id, *(values[key] for key in values), now, now,
             json.dumps(raw, ensure_ascii=False, allow_nan=False)))
        if row["line_id"]:
            await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,scope_cost_code,split_amount,"
                "project_id,created_at,updated_at,revision,is_deleted,deleted_at,raw_json) "
                "values(%s,%s,%s,%s,%s,%s,%s,%s,1,0,null,%s)",
                (row["line_id"], user.org_id, row["contract_id"], row["cost_code"], row["final_amount"],
                 row["project_id"], now, now, json.dumps({"source_identity": row["source_identity"], "user_edited": False})))
        if not registration:
            # Retain the original v1 binding contract for schemas supporting it.
            values["contract_amount"] = (format(Decimal(row["final_amount"]).normalize(), "f")
                                         if row["final_amount"] is not None else None)
            await cur.execute("insert into business_api_entity_bindings(org_id,entity_type,provider_key,provider_identity,"
                "entity_id,source_values,effective_values,manual_values,aliases,revision,api_created,source_active,source_origin) "
                "values(%s,'contract_ledger',%s,%s,%s,%s,%s,%s,%s,1,true,true,%s)",
                (user.org_id, row["provider_key"], Jsonb(row["source_identity"]), row["contract_id"],
                 Jsonb(values), Jsonb(values), Jsonb({}), Jsonb([]), Jsonb({"source": "sfh_contracts",
                 "hash": row["source_snapshot_sha256"], "record_hash": row["source_record_sha256"],
                 "mode": "reviewed_subset"})))
    await publish_cascade_line_revisions(cur, [{"id": row["contract_id"], "revision": 1} for row in rows], entity_type="contract_ledger")
    await publish_cascade_line_revisions(cur, [{"id": row["line_id"], "revision": 1} for row in rows if row["line_id"]], entity_type="contract_ledger_line")
    if registration:
        return {"rows_imported": len(rows), "created_contract_ids": [row["contract_id"] for row in rows],
                "source_binding_mode": "contract_raw_and_mutation_audit",
                "source_records_covered": sum(len(_registration_source_records(row)) for row in rows),
                "source_record_ids": review["source_record_ids"],
                "created_source_contracts": [{"source_record_id": record["record_id"],
                    "contract_id": row["contract_id"], "provider_key": digest([*SOURCE_SCOPE, record["record_id"]]),
                    "source_record_sha256": digest(record)} for row in rows for record in _registration_source_records(row)],
                "created_line_ids": [row["line_id"] for row in rows if row["line_id"]],
                "already_present": review["already_present"], "conflicts": review["conflicts"],
                "unknown_amount_count": sum(row["final_amount"] is None for row in rows),
                "unassigned_project_count": sum(not row["project_id"] for row in rows)}
    return len(rows)

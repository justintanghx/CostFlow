"""Revalidate a reviewed contract subset against the existing official reader.

The upload chooses financial records, never the provider capture boundaries.
Both preview and apply require a fresh complete capture; no Lark writes occur.
"""

from __future__ import annotations

import hashlib
import json

SOURCE_FIELDS = frozenset({
    "Description", "PROJECT", "Project Type", "Cost Type", "Cost Code",
    "Trade/Materials Needed", "Bidders Request", "Awarded", "Change Order",
    "Bid Amount", "Bid Received Date", "Area / Quantity", "Unit Price",
    "Proposals", "SOW", "Proposals Links", "Signed Date",
    "Negotiated / Final Amount", "Contract", "Awarded Bidder",
    "Signed Contract Attachment", "Scope of Work",
    "Negotiated / Final Amount (1)", "Contract (1)", "Awarded Bidder (1)",
    "Signed Contract Attachment (1)", "Scope of Work (1)",
    "Parent items", "Parent items 2", "Parent items 3", "Parent items 4", "Parent items 5",
    "Parent items (1)", "Parent items 2 (1)", "Parent items 3 (1)",
    "Parent items 4 (1)", "Parent items 5 (1)",
    "Total Amount per House", "Total Amount per House (1)",
})


def source_digest(value) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


async def _capture_current_source(*, complete=False):
    try:
        from costflow.integrations.lark_api_registry import registered_sources
        from costflow.integrations.lark_live_capture import LarkLiveCapture
        from costflow.integrations.lark_read_transport import LarkReadTransport
    except ImportError as exc:
        raise ValueError("reviewed_contract_official_reader_unavailable") from exc

    source = next(item for item in registered_sources() if item.source_id == "sfh_contracts")
    if (source.document_token, source.table_id) != (
        "V58pbeYEaahd9HsGjKdu1ifgsCc", "tblFzApsj6DGcpo0",
    ):
        raise ValueError("reviewed_contract_registered_source_changed")
    records, seen = [], set()

    async def page(_number, _cursor, envelope, _receipt):
        for record in envelope["data"]["items"]:
            identity = record["record_id"]
            if identity in seen:
                raise ValueError("reviewed_contract_duplicate_provider_record")
            seen.add(identity)
            if complete:
                records.append({"record_id": identity, "fields": record["fields"]})
            elif record["fields"].get("Awarded") is True:
                records.append({"record_id": identity, "fields": {
                    key: value for key, value in record["fields"].items() if key in SOURCE_FIELDS
                }})

    async with LarkReadTransport() as transport:
        _, schema, capture, schema_hash = await LarkLiveCapture(transport).base(source, page)
    if (len(seen) != capture.unique_count or capture.provider_total != capture.unique_count
            or capture.duplicate_count):
        raise ValueError("reviewed_contract_provider_capture_incomplete")
    fields = [item for item in schema if item.get("field_name") == "Negotiated / Final Amount"]
    if len(fields) != 1 or fields[0].get("property", {}).get("currency_code") != "USD":
        raise ValueError("reviewed_contract_source_currency_changed")
    return sorted(records, key=lambda row: row["record_id"]), {
        "provider_total": capture.provider_total,
        "unique_count": capture.unique_count,
        "duplicate_count": capture.duplicate_count,
        "awarded_count": sum(record["fields"].get("Awarded") is True for record in records),
        "schema_hash": schema_hash,
        "selection": ("complete original table; all record fields" if complete else
                      "Awarded is boolean true; complete original table captured"),
    }


async def verify_reviewed_contract_source(rows: list[dict]) -> dict:
    if not rows or not all(row.get("_reviewed_lark_contract") is True for row in rows):
        raise ValueError("reviewed_contract_mixed_or_empty_batch")
    hashes = {row.get("source_snapshot_sha256") for row in rows}
    if len(hashes) != 1:
        raise ValueError("reviewed_contract_source_snapshot_mixed")
    complete = all(row.get("reviewed_import_schema") == "costflow.reviewed-lark-contracts.v2" for row in rows)
    if any(row.get("reviewed_import_schema") == "costflow.reviewed-lark-contracts.v2" for row in rows) and not complete:
        raise ValueError("reviewed_contract_source_protocol_mixed")
    records, receipt = await _capture_current_source(complete=True) if complete else await _capture_current_source()
    current_hash = source_digest(records)
    if hashes != {current_hash}:
        raise ValueError("reviewed_contract_source_changed_repreview_required")
    current = {record["record_id"]: record for record in records}
    selected_ids = set()
    for row in rows:
        aliases = row.get("reviewed_source_alias_records", [])
        if not isinstance(aliases, list) or (aliases and not complete):
            raise ValueError("reviewed_contract_source_alias_protocol_invalid")
        for record in [row["source_record"], *aliases]:
            if not isinstance(record, dict) or current.get(record.get("record_id")) != record:
                raise ValueError("reviewed_contract_selected_source_record_changed")
            selected_ids.add(record["record_id"])
    return receipt | {
        "source_snapshot_sha256": current_hash,
        "selected_count": len(rows),
        "selected_source_record_count": len(selected_ids),
        "selected_alias_record_count": len(selected_ids) - len(rows),
        "unselected_source_record_count": len(records) - len(selected_ids),
        "unselected_awarded_count": sum(record["fields"].get("Awarded") is True for record in records)
        - sum(current[record_id]["fields"].get("Awarded") is True for record_id in selected_ids),
        "publication_mode": "reviewed_contract_ledger_append_only" if complete else "reviewed_subset_append_only",
    }

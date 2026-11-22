"""Server-installed, content-pinned supplementary lot registry. No client authority.

Installation is a trusted bootstrap operation, never a request/manifest field.
The caller must independently review the registry hash and document bytes.
This module neither grants import permission nor proves Drive equals Lark.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def require(ok):
    if not ok:
        raise ValueError("reviewed_lot_binding_changed_repreview_required")


@dataclass(frozen=True)
class ReviewedLotRegistry:
    registry_path: Path
    registry_sha256: str
    document_path: Path
    document_sha256: str

    def read(self):
        raw = self.registry_path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == self.registry_sha256)
        require(hashlib.sha256(self.document_path.read_bytes()).hexdigest() == self.document_sha256)
        data = json.loads(raw)
        require(
            set(data)
            == {"schema", "document", "source_hash", "schema_digest", "items", "total_minor"}
        )
        require(data["schema"] == "costflow.reviewed-drive-lots.v1")
        doc = data["document"]
        require(set(doc) == {"provider", "file_id", "sha256", "currency"})
        require(
            doc["provider"] == "Drive"
            and doc["sha256"] == self.document_sha256
            and bool(doc["file_id"])
            and doc["currency"] == "USD"
        )
        require(type(data["total_minor"]) is int and data["total_minor"] > 0)
        require(type(data["items"]) is list and 1 < len(data["items"]) <= 1000)
        return data

    def bind_source(self, rows, schema):
        data = self.read()
        require(data["schema_digest"] == digest(schema))
        import re

        require(
            type(data["source_hash"]) is str and re.fullmatch("[a-f0-9]{64}", data["source_hash"])
        )
        # The reviewed full capture is audit provenance, not a perpetual freeze
        # of unrelated contracts. Exact reviewed records remain immutable.
        require(type(rows) in (list, tuple))
        records = {}
        for row in rows:
            require(type(row) is dict and type(row.get("record_id")) is str and row["record_id"])
            require(row["record_id"] not in records)
            records[row["record_id"]] = row
        selected = set()
        for item in data["items"]:
            key = item.get("source_identity")
            require(
                type(key) in (list, tuple)
                and len(key) == 5
                and all(type(x) is str and x for x in key)
            )
            rid = key[-1]
            require(rid not in selected and rid in records)
            require(digest(records[rid]) == item["raw_record_sha256"])
            selected.add(rid)
        return self.registry_sha256

    def partition(self, mapped_rows, original_packets, *, current_source_hash):
        import re

        from costflow.services.contract_source_dedup import _business_key

        require(
            type(current_source_hash) is str and re.fullmatch("[a-f0-9]{64}", current_source_hash)
        )
        data = self.read()
        packets = {tuple(p["source_identity"]): p for p in original_packets}
        rows = {tuple(r["source_identity"]): r for r in mapped_rows}
        require(len(rows) == len(mapped_rows) == len(packets))
        seen, lots, evidence = set(), set(), {}
        total = 0
        for item in data["items"]:
            require(
                set(item)
                == {
                    "source_identity",
                    "lot_id",
                    "raw_record_sha256",
                    "source_contract_sha256",
                    "supplier_key",
                    "project_id",
                    "code",
                    "amount_minor",
                    "proposal_title",
                    "page",
                }
            )
            key = tuple(item["source_identity"])
            require(key in packets and key not in seen)
            lot = item["lot_id"]
            require(
                type(lot) is str
                and lot == lot.strip().casefold()
                and lot
                and not any(ord(c) < 32 for c in lot)
                and lot not in lots
            )
            p = packets[key]
            c = p["source_contract"]
            require(
                digest(p["raw_record"]) == item["raw_record_sha256"]
                and digest(c) == item["source_contract_sha256"]
            )
            require(
                c["awarded"] is True
                and c["supplier_key"] == item["supplier_key"]
                and bool(c["supplier_key"])
                and tuple(c["projects"]) == (item["project_id"],)
                and tuple(c["codes"]) == (item["code"],)
                and type(item["amount_minor"]) is int
                and c["total_minor"] == item["amount_minor"]
            )
            require(c["details_complete"] is True and len(c["details"]) == 1)
            line = c["details"][0]
            require(
                line["project_id"] == item["project_id"]
                and line["code"] == item["code"]
                and line["amount_minor"] == item["amount_minor"]
            )
            require(type(item["page"]) is int and item["page"] > 0 and item["proposal_title"])
            # Exact full raw hash binds the independently reviewed title/attachments;
            # this is not a heuristic PDF-to-record match by price or filename.
            require(
                any(
                    a.get("raw", {}).get("name") == item["proposal_title"]
                    for a in p["display"]["proposals"]
                )
            )
            seen.add(key)
            lots.add(lot)
            total += item["amount_minor"]
            evidence[key] = {
                "schema": "costflow.reviewed-lot-binding.v2",
                "registry_sha256": self.registry_sha256,
                "document": data["document"],
                "source_hash": current_source_hash,
                "reviewed_source_hash": data["source_hash"],
                "schema_digest": data["schema_digest"],
                "item": item,
                "drive_equals_lark_bytes": False,
            }
        require(total == data["total_minor"])
        # A new unreviewed record in a covered business group must not be hidden.
        business_keys = {_business_key(rows[k]) for k in seen}
        require(None not in business_keys)
        require({k for k, r in rows.items() if _business_key(r) in business_keys} == seen)
        return evidence


def installed(repository):
    registry = getattr(repository, "_reviewed_contract_lots", None)
    require(registry is None or type(registry) is ReviewedLotRegistry)
    return registry


def bind_preview(repository, parsed):
    if parsed.source_kind != "verified_lark_contract_capture":
        return parsed
    registry = installed(repository)
    # Parser never accepts this server-only key from the uploaded manifest.
    require("reviewed_lot_registry_sha256" not in parsed.source_metadata)
    if registry is not None:
        parsed.source_metadata["reviewed_lot_registry_sha256"] = registry.bind_source(
            parsed.rows, parsed.source_metadata["schema"]
        )
    return parsed


def require_preview_binding(repository, parsed):
    registry = installed(repository)
    expected = (
        registry.bind_source(parsed.rows, parsed.source_metadata["schema"]) if registry else None
    )
    require(parsed.source_metadata.get("reviewed_lot_registry_sha256") == expected)
    return registry


def validate_persisted_obligation(packet):
    """Validate stored binding, not re-authorize an arbitrary DB writer.

    Default packets retain their existing contract. The dedicated decision
    marker makes missing supplemental evidence reject instead of disappearing.
    Local files/server config are not required by downstream financial readers.
    """
    import re

    decision = packet.get("duplicate")
    marker = isinstance(decision, dict) and decision.get("reason") == "reviewed_distinct_obligation"
    present = "reviewed_obligation" in packet
    if not marker and not present and "reviewed_obligation_sha256" not in packet:
        return
    require(marker and present)
    e = packet["reviewed_obligation"]
    require(type(e) is dict)
    keys = {
        "schema",
        "registry_sha256",
        "document",
        "source_hash",
        "schema_digest",
        "item",
        "drive_equals_lark_bytes",
    }
    if e.get("schema") == "costflow.reviewed-lot-binding.v2":
        keys.add("reviewed_source_hash")
        require(
            type(e.get("reviewed_source_hash")) is str
            and re.fullmatch("[a-f0-9]{64}", e["reviewed_source_hash"]) is not None
        )
    else:
        # Previously stored v1 used source_hash for both current and review.
        require(e.get("schema") == "costflow.reviewed-lot-binding.v1")
    require(set(e) == keys)
    require(packet.get("reviewed_obligation_sha256") == digest(e))
    require(e["drive_equals_lark_bytes"] is False)
    doc = e["document"]
    item = e["item"]
    require(type(doc) is dict and set(doc) == {"provider", "file_id", "sha256", "currency"})
    require(
        doc["provider"] == "Drive"
        and type(doc["file_id"]) is str
        and bool(doc["file_id"])
        and doc["currency"] == "USD"
    )
    require(
        type(item) is dict
        and set(item)
        == {
            "source_identity",
            "lot_id",
            "raw_record_sha256",
            "source_contract_sha256",
            "supplier_key",
            "project_id",
            "code",
            "amount_minor",
            "proposal_title",
            "page",
        }
    )
    for value in (
        e["registry_sha256"],
        doc["sha256"],
        e["source_hash"],
        e["schema_digest"],
        item["raw_record_sha256"],
        item["source_contract_sha256"],
    ):
        require(type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None)
    key = packet.get("source_identity")
    require(
        isinstance(key, (list, tuple)) and len(key) == 5 and all(type(x) is str and x for x in key)
    )
    require(
        isinstance(item["source_identity"], (list, tuple))
        and tuple(item["source_identity"]) == tuple(key)
    )
    require(
        decision.get("state") == "independent"
        and tuple(decision.get("source_identity") or ()) == tuple(key)
        and tuple(decision.get("canonical_source_identity") or ()) == tuple(key)
        and type(decision.get("cost_eligible")) is bool
    )
    raw = packet.get("raw_record")
    contract = packet.get("source_contract")
    require(type(raw) is dict and raw.get("record_id") == key[-1] and type(contract) is dict)
    require(
        digest(raw) == item["raw_record_sha256"]
        and digest(contract) == item["source_contract_sha256"]
    )
    require(
        contract.get("source_record_id") == key[-1]
        and contract.get("awarded") is True
        and contract.get("supplier_key") == item["supplier_key"]
        and bool(item["supplier_key"])
        and tuple(contract.get("projects") or ()) == (item["project_id"],)
        and tuple(contract.get("codes") or ()) == (item["code"],)
        and type(item["amount_minor"]) is int
        and contract.get("total_minor") == item["amount_minor"]
    )
    lot = item["lot_id"]
    require(
        type(lot) is str
        and lot
        and lot == lot.strip().casefold()
        and not any(ord(c) < 32 for c in lot)
    )
    require(
        type(item["page"]) is int
        and item["page"] > 0
        and type(item["proposal_title"]) is str
        and bool(item["proposal_title"])
    )
    require(contract.get("details_complete") is True and len(contract.get("details") or ()) == 1)
    line = contract["details"][0]
    require(
        line.get("project_id") == item["project_id"]
        and line.get("code") == item["code"]
        and line.get("amount_minor") == item["amount_minor"]
    )

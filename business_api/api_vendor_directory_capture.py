"""Complete vendor directory capture in the trusted collector process.

Only mapped master fields enter the candidate set. Raw sheet cells, provider
credentials and attachment data are never part of this handoff.
"""
from __future__ import annotations

import uuid

from costflow.integrations.lark_nightly_collector import LarkNightlyCollector

from .api_source_staging import digest
from .api_vendor_direct_capture import (
    _HASH,
    SOURCE,
    VendorMasterScopedSink,
    _candidate,
    _valid_vendor_id,
)

PROTOCOL = "api.source.vendor-directory.v1"
MAX_MEMBERS = 5000
_RECEIPT_KEYS = {"kind", "rows", "columns", "candidates", "pages",
                 "semantic_hash", "revision_present", "complete"}
_BUSINESS_KEYS = {"complete", "pages_expected", "pages_received",
                  "provider_count", "received_count", "mapped_count",
                  "mapped_hash", "schema_before", "schema_after", "capture_hash"}


def validate_directory_capture(packet):
    if (not isinstance(packet, dict)
            or set(packet) != {"protocol", "run_id", "source_id", "source_version",
                               "complete_receipt", "business_receipt", "candidates",
                               "packet_sha256"}
            or packet["protocol"] != PROTOCOL or packet["source_id"] != SOURCE):
        raise ValueError("api_vendor_directory_packet_invalid")
    try:
        uuid.UUID(packet["run_id"])
    except (TypeError, ValueError, AttributeError):
        raise ValueError("api_vendor_directory_run_invalid") from None
    version, receipt, business, rows = (packet["source_version"],
                                        packet["complete_receipt"],
                                        packet["business_receipt"], packet["candidates"])
    if (not isinstance(version, str) or not _HASH.fullmatch(version)
            or not isinstance(receipt, dict) or set(receipt) != _RECEIPT_KEYS
            or receipt.get("complete") is not True
            or receipt.get("kind") != "master_sheet"
            or type(receipt.get("rows")) is not int or not 2 <= receipt["rows"] <= 5000
            or type(receipt.get("columns")) is not int or receipt["columns"] < 3
            or type(receipt.get("candidates")) is not int
            or type(receipt.get("pages")) is not int or receipt["pages"] < 1
            or type(receipt.get("revision_present")) is not bool
            or not isinstance(receipt.get("semantic_hash"), str)
            or not _HASH.fullmatch(receipt["semantic_hash"])
            or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_MEMBERS
            or len(rows) != receipt["candidates"]
            or len(rows) > receipt["rows"] - 1):
        raise ValueError("api_vendor_directory_receipt_invalid")
    seen, seen_sheet_rows = set(), set()
    for row in rows:
        vendor_id = row.get("values", {}).get("vendor_number") if isinstance(row, dict) else None
        if not _valid_vendor_id(vendor_id):
            raise ValueError("api_vendor_directory_candidate_invalid")
        _candidate(row, vendor_id)
        key = digest(row["identity"])
        sheet_row = row["source_records"][0]["sheet_row"]
        if (key in seen or sheet_row in seen_sheet_rows
                or sheet_row > receipt["rows"]):
            raise ValueError("api_vendor_directory_member_duplicate_or_outside")
        seen.add(key)
        seen_sheet_rows.add(sheet_row)
    if (not isinstance(business, dict) or set(business) != _BUSINESS_KEYS
            or business.get("complete") is not True
            or business.get("pages_expected") != receipt["pages"]
            or business.get("pages_received") != receipt["pages"]
            or business.get("provider_count") != receipt["rows"] - 1
            or business.get("received_count") != receipt["rows"] - 1
            or business.get("mapped_count") != len(rows)
            or business.get("mapped_hash") != digest(rows)
            or any(business.get(k) != version for k in
                   ("schema_before", "schema_after", "capture_hash"))
            or packet["packet_sha256"] != digest({
                k: v for k, v in packet.items() if k != "packet_sha256"})):
        raise ValueError("api_vendor_directory_capture_changed")
    return {"member_count": len(rows), "member_hash": digest(sorted(seen)),
            "mapped_hash": digest(rows), "source_version": version}


class VendorDirectorySink(VendorMasterScopedSink):
    def __init__(self):
        self.run_id = str(uuid.uuid4())
        self.sheet_pages = 0
        self.candidates_seen = None
        self.selected = []
        self.receipt = None

    async def master_candidates(self, source, candidates):
        if (source != SOURCE or self.candidates_seen is not None
                or not isinstance(candidates, (list, tuple))
                or not 1 <= len(candidates) <= MAX_MEMBERS):
            raise ValueError("api_vendor_directory_candidates_invalid")
        self.candidates_seen = len(candidates)
        self.selected = list(candidates)

    def export(self, snapshots):
        if (not isinstance(snapshots, dict) or set(snapshots) != {SOURCE}
                or self.receipt is None or not self.selected):
            raise ValueError("api_vendor_directory_capture_incomplete")
        version = snapshots[SOURCE]
        info = {"complete": True, "pages_expected": self.receipt["pages"],
                "pages_received": self.receipt["pages"],
                "provider_count": self.receipt["rows"] - 1,
                "received_count": self.receipt["rows"] - 1,
                "mapped_count": len(self.selected), "mapped_hash": digest(self.selected),
                "schema_before": version, "schema_after": version,
                "capture_hash": version}
        body = {"protocol": PROTOCOL, "run_id": self.run_id, "source_id": SOURCE,
                "source_version": version, "complete_receipt": self.receipt,
                "business_receipt": info, "candidates": self.selected}
        packet = body | {"packet_sha256": digest(body)}
        validate_directory_capture(packet)
        return packet


async def capture_vendor_directory(claim, *, collector_factory=LarkNightlyCollector):
    if getattr(claim, "source_id", None) != SOURCE:
        raise ValueError("api_vendor_directory_source_changed")
    sink = VendorDirectorySink()
    result = await collector_factory(sink=sink, capture_unit="master:vendor_master")(claim)
    if (not isinstance(result, dict) or result.get("capture_only") is not True
            or result.get("capture_unit") != "master:vendor_master"):
        raise ValueError("api_vendor_directory_capture_incomplete")
    return sink.export(result.get("snapshots"))

"""One vendor-ID slice from a complete trusted vendor directory capture.

This is a capture/validation adapter, not a database publisher.  It keeps the
full directory in the trusted process and passes only the selected source row
and a complete-source receipt to the source-scoped publication boundary.
"""

from __future__ import annotations

import re
import uuid

from business_api.api_source_staging import digest, encoded
from costflow.integrations.lark_nightly_collector import LarkNightlyCollector

SOURCE = "vendor_master"
PROTOCOL = "api.source.scoped.vendor.v1"
MAX_PACKET_BYTES = 256 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_SOURCE_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
_LINK = re.compile(r"(?:https?://|(?:www|ftp)\.|(?:mailto|file|lark):)", re.I)
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_BARE_WWW = re.compile(r"www\.[A-Za-z0-9.-]+\.[A-Za-z]{2,24}[.,;:]?\Z", re.I)


def _unsafe_name_link(value: str) -> bool:
    # The shared Sheets/file import keeps displayed vendor text, including a
    # bare website token. Reject active URI schemes and any web token with a
    # path, query, fragment or credential syntax. Never follow a source link.
    for match in _LINK.finditer(value):
        if match.group().casefold() == "www.":
            token = value[match.start():].split()[0]
            if _BARE_WWW.fullmatch(token):
                continue
        return True
    return False


def _valid_vendor_id(value):
    # The shared Sheets mapper treats Vendor ID as an opaque displayed value.
    # Do not impose a new application-specific numbering format on that source.
    return (isinstance(value, str) and value == value.strip() and bool(value)
            and len(value.encode("utf-8")) <= 256
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)
            and not _LINK.search(value) and not _EMAIL.search(value))


def _candidate(value, expected_vendor_id):
    if (not isinstance(value, dict)
            or set(value) != {"identity", "values", "source_records",
                                 "same_name_source_count"}):
        raise ValueError("api_vendor_candidate_invalid")
    identity, fields = value["identity"], value["values"]
    if (not isinstance(identity, list) or len(identity) != 5
            or any(not isinstance(part, str) or not _SOURCE_ID.fullmatch(part)
                   for part in identity[:4])
            or identity[1] != "international"
            or not isinstance(fields, dict)
            or set(fields) != {"vendor_name", "vendor_number"}
            or fields["vendor_number"] != expected_vendor_id
            or not _valid_vendor_id(expected_vendor_id)
            or identity[4] != "vendor-id:" + expected_vendor_id
            or not isinstance(fields["vendor_name"], str)
            or not fields["vendor_name"].strip()
            or len(fields["vendor_name"].encode("utf-8")) > 512
            or _unsafe_name_link(fields["vendor_name"])
            or _EMAIL.search(fields["vendor_name"])
            or not isinstance(value["source_records"], list)
            or len(value["source_records"]) != 1
            or not isinstance(value["source_records"][0], dict)
            or set(value["source_records"][0]) != {"sheet_row", "source_vendor_id"}
            or type(value["source_records"][0]["sheet_row"]) is not int
            or value["source_records"][0]["sheet_row"] < 2
            or value["source_records"][0]["source_vendor_id"] != expected_vendor_id
            or type(value["same_name_source_count"]) is not int
            or value["same_name_source_count"] < 1):
        raise ValueError("api_vendor_candidate_invalid")


def validate_vendor_packet(packet, *, expected_vendor_id):
    if (not _valid_vendor_id(expected_vendor_id)
            or not isinstance(packet, dict)
            or set(packet) != {"protocol", "run_id", "source_id", "scope",
                               "source_version", "complete_receipt",
                               "business_receipt", "candidates", "packet_sha256"}
            or packet["protocol"] != PROTOCOL or packet["source_id"] != SOURCE
            or packet["scope"] != {"kind": "vendor_id", "vendor_id": expected_vendor_id}
            or len(encoded(packet)) > MAX_PACKET_BYTES):
        raise ValueError("api_vendor_packet_shape_invalid")
    try:
        uuid.UUID(packet["run_id"])
    except (TypeError, ValueError, AttributeError):
        raise ValueError("api_vendor_run_id_invalid") from None
    body = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if packet["packet_sha256"] != digest(body):
        raise ValueError("api_vendor_packet_hash_changed")
    version = packet["source_version"]
    if not isinstance(version, str) or not _HASH.fullmatch(version):
        raise ValueError("api_vendor_source_version_invalid")
    full, receipt, rows = (packet["complete_receipt"],
                           packet["business_receipt"], packet["candidates"])
    if (not isinstance(full, dict)
            or set(full) != {"kind", "rows", "columns", "candidates", "pages",
                             "semantic_hash", "revision_present", "complete"}
            or full["kind"] != "master_sheet" or full["complete"] is not True
            or any(type(full[key]) is not int or full[key] < 1
                   for key in ("rows", "columns", "candidates", "pages"))
            or full["rows"] < 2 or full["candidates"] > full["rows"] - 1
            or not isinstance(full["semantic_hash"], str)
            or not _HASH.fullmatch(full["semantic_hash"])
            or type(full["revision_present"]) is not bool
            or not isinstance(rows, list) or len(rows) != 1):
        raise ValueError("api_vendor_complete_receipt_invalid")
    _candidate(rows[0], expected_vendor_id)
    if rows[0]["source_records"][0]["sheet_row"] > full["rows"]:
        raise ValueError("api_vendor_candidate_row_invalid")
    if (not isinstance(receipt, dict)
            or set(receipt) != {"complete", "pages_expected", "pages_received",
                               "provider_count", "received_count", "mapped_count",
                               "mapped_hash", "schema_before", "schema_after",
                               "capture_hash"}
            or receipt["complete"] is not True
            or any(type(receipt[key]) is not int for key in
                   ("pages_expected", "pages_received", "provider_count",
                    "received_count", "mapped_count"))
            or receipt["pages_expected"] != full["pages"]
            or receipt["pages_received"] != full["pages"]
            or receipt["provider_count"] != full["rows"] - 1
            or receipt["received_count"] != full["rows"] - 1
            or receipt["mapped_count"] != 1
            or receipt["mapped_hash"] != digest(rows)
            or any(receipt[key] != version for key in
                   ("schema_before", "schema_after", "capture_hash"))):
        raise ValueError("api_vendor_business_receipt_invalid")
    return body


class VendorMasterScopedSink:
    def __init__(self, *, vendor_id):
        if not _valid_vendor_id(vendor_id):
            raise ValueError("api_vendor_scope_invalid")
        self.vendor_id = vendor_id
        self.run_id = str(uuid.uuid4())
        self.sheet_pages = 0
        self.candidates_seen = None
        self.selected = []
        self.receipt = None

    async def sheet_page(self, source, _token, _sheet, _proof, _region, _values, _formulas):
        if source != SOURCE or self.receipt is not None:
            raise ValueError("api_vendor_source_changed")
        self.sheet_pages += 1

    async def master_candidates(self, source, candidates):
        if (source != SOURCE or self.candidates_seen is not None
                or not isinstance(candidates, (list, tuple))):
            raise ValueError("api_vendor_source_changed")
        selected = []
        for value in candidates:
            if not isinstance(value, dict) or not isinstance(value.get("values"), dict):
                raise ValueError("api_vendor_candidate_invalid")
            observed_id = value["values"].get("vendor_number")
            if not _valid_vendor_id(observed_id):
                raise ValueError("api_vendor_candidate_invalid")
            _candidate(value, observed_id)
            if observed_id == self.vendor_id:
                selected.append(value)
        if len(selected) != 1:
            raise ValueError("api_vendor_target_missing_or_ambiguous")
        self.candidates_seen = len(candidates)
        self.selected = selected

    async def master_complete(self, source, receipt):
        if (source != SOURCE or self.receipt is not None or self.candidates_seen is None
                or type(receipt.rows) is not int or receipt.rows < 2
                or self.candidates_seen > receipt.rows - 1 or self.sheet_pages < 1):
            raise ValueError("api_vendor_capture_incomplete")
        self.receipt = {"kind": "master_sheet", "rows": receipt.rows,
                        "columns": receipt.columns, "candidates": self.candidates_seen,
                        "pages": self.sheet_pages, "semantic_hash": receipt.semantic_hash,
                        "revision_present": receipt.revision is not None, "complete": True}

    def export(self, snapshots):
        if (not isinstance(snapshots, dict) or set(snapshots) != {SOURCE}
                or not isinstance(snapshots[SOURCE], str)
                or not _HASH.fullmatch(snapshots[SOURCE])
                or self.receipt is None or len(self.selected) != 1):
            raise ValueError("api_vendor_capture_incomplete")
        version = snapshots[SOURCE]
        business_receipt = {"complete": True, "pages_expected": self.receipt["pages"],
                            "pages_received": self.receipt["pages"],
                            "provider_count": self.receipt["rows"] - 1,
                            "received_count": self.receipt["rows"] - 1,
                            "mapped_count": 1, "mapped_hash": digest(self.selected),
                            "schema_before": version, "schema_after": version,
                            "capture_hash": version}
        packet = {"protocol": PROTOCOL, "run_id": self.run_id, "source_id": SOURCE,
                  "scope": {"kind": "vendor_id", "vendor_id": self.vendor_id},
                  "source_version": version, "complete_receipt": self.receipt,
                  "business_receipt": business_receipt, "candidates": self.selected}
        result = packet | {"packet_sha256": digest(packet)}
        validate_vendor_packet(result, expected_vendor_id=self.vendor_id)
        return result


async def capture_vendor_master_packet(claim, *, vendor_id,
                                       collector_factory=LarkNightlyCollector):
    if getattr(claim, "source_id", None) != SOURCE:
        raise ValueError("api_vendor_source_changed")
    sink = VendorMasterScopedSink(vendor_id=vendor_id)
    result = await collector_factory(sink=sink, capture_unit="master:vendor_master")(claim)
    if (not isinstance(result, dict) or result.get("capture_only") is not True
            or result.get("capture_unit") != "master:vendor_master"):
        raise ValueError("api_vendor_capture_incomplete")
    return sink.export(result.get("snapshots"))

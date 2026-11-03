"""Scoped project-master capture inside the existing trusted API process.

The full master Sheet is checked by the existing collector. This sink retains
only the approved candidate and count/hash receipt in process memory. No new
credential, process, spool mount or browser profile is created here.
"""

from __future__ import annotations

import re
import uuid

from costflow.integrations.lark_business_mapping import name_key
from costflow.integrations.lark_nightly_collector import LarkNightlyCollector

from .api_master_source_publication import MAX_PACKET_BYTES, SOURCE, validate_master_packet
from .api_source_staging import digest, encoded


_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
_LINK = re.compile(r"(?:https?://|(?:www|ftp)\.|(?:mailto|file|lark):)", re.I)
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)


class ProjectMasterScopedSink:
    def __init__(self, *, target_name: str):
        if (not isinstance(target_name, str) or not target_name.strip()
                or len(target_name.encode("utf-8")) > 512
                or _LINK.search(target_name) or _EMAIL.search(target_name)):
            raise ValueError("api_master_scope_invalid")
        self.target_name = target_name
        self.run_id = str(uuid.uuid4())
        self.sheet_pages = 0
        self.candidates_seen = None
        self.selected = []
        self.receipt = None

    async def sheet_page(self, source, _token, _sheet, _proof, _region, _values, _formulas):
        if source != SOURCE or self.receipt is not None:
            raise ValueError("api_master_source_changed")
        self.sheet_pages += 1

    async def master_candidates(self, source, candidates):
        if source != SOURCE or self.candidates_seen is not None or not isinstance(candidates, list):
            raise ValueError("api_master_source_changed")
        wanted = name_key(self.target_name)
        selected = []
        for item in candidates:
            if (not isinstance(item, dict) or set(item) != {"identity", "values"}
                    or not isinstance(item["identity"], list)
                    or len(item["identity"]) != 5
                    or any(not isinstance(part, str) or not _ID.fullmatch(part)
                           for part in item["identity"][:4])
                    or item["identity"][1] != "international"
                    or not isinstance(item["values"], dict)
                    or set(item["values"]) != {"project_name", "project_number"}
                    or item["values"]["project_number"] != ""):
                raise ValueError("api_master_candidate_shape_changed")
            name = item["values"]["project_name"]
            if not isinstance(name, str) or _LINK.search(name) or _EMAIL.search(name):
                raise ValueError("api_master_candidate_text_invalid")
            if item["identity"][4] != "name:" + name_key(name):
                raise ValueError("api_master_candidate_identity_changed")
            if name_key(name) == wanted:
                selected.append(item)
        if len(selected) != 1:
            raise ValueError("api_master_target_missing_or_ambiguous")
        self.candidates_seen = len(candidates)
        self.selected = selected

    async def master_complete(self, source, receipt):
        if (source != SOURCE or self.receipt is not None or self.candidates_seen is None
                or type(receipt.rows) is not int or receipt.rows < 2
                or self.candidates_seen > receipt.rows - 1 or self.sheet_pages < 1):
            raise ValueError("api_master_capture_incomplete")
        self.receipt = {
            "kind": "master_sheet", "rows": receipt.rows,
            "columns": receipt.columns, "candidates": self.candidates_seen,
            "pages": self.sheet_pages, "semantic_hash": receipt.semantic_hash,
            "revision_present": receipt.revision is not None,
            "complete": True,
        }

    def export(self, snapshots):
        if (not isinstance(snapshots, dict) or set(snapshots) != {SOURCE}
                or not isinstance(snapshots[SOURCE], str)
                or not _HASH.fullmatch(snapshots[SOURCE])
                or self.receipt is None or len(self.selected) != 1):
            raise ValueError("api_master_capture_incomplete")
        version = snapshots[SOURCE]
        business_receipt = {
            "complete": True, "pages_expected": self.receipt["pages"],
            "pages_received": self.receipt["pages"],
            "provider_count": self.receipt["rows"] - 1,
            "received_count": self.receipt["rows"] - 1,
            "mapped_count": 1, "mapped_hash": digest(self.selected),
            "schema_before": version, "schema_after": version,
            "capture_hash": version,
        }
        packet = {
            "protocol": "api.source.scoped.master.v1", "run_id": self.run_id,
            "source_id": SOURCE,
            "scope": {"kind": "approved_project", "target_name": self.target_name},
            "source_version": version, "complete_receipt": self.receipt,
            "business_receipt": business_receipt, "candidates": self.selected,
        }
        if len(encoded(packet)) > MAX_PACKET_BYTES:
            raise ValueError("api_master_packet_byte_bound")
        return packet | {"packet_sha256": digest(packet)}


async def capture_project_master_packet(claim, *, target_name,
                                        collector_factory=LarkNightlyCollector):
    if getattr(claim, "source_id", None) != SOURCE:
        raise ValueError("api_master_source_changed")
    sink = ProjectMasterScopedSink(target_name=target_name)
    result = await collector_factory(sink=sink, capture_unit="master:project_master")(claim)
    if (not isinstance(result, dict) or result.get("capture_only") is not True
            or result.get("capture_unit") != "master:project_master"):
        raise ValueError("api_master_capture_incomplete")
    packet = sink.export(result.get("snapshots"))
    validate_master_packet(packet, expected_project_name=target_name)
    return packet

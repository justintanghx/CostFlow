"""Complete project-name directory from the existing trusted Sheets mapper.

No project number participates in matching. The original one-project packet
remains a separate, bounded export for the existing Berlyn acceptance path.
"""
from __future__ import annotations

import uuid
import re

from costflow.integrations.lark_business_mapping import name_key
from costflow.integrations.lark_master_candidates import validate_project_parent_ids
from costflow.integrations.lark_nightly_collector import LarkNightlyCollector

SOURCE = "project_master"
_HASH = re.compile(r"[0-9a-f]{64}\Z")

_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")

_LINK = re.compile(r"(?:https?://|(?:www|ftp)\.|(?:mailto|file|lark):)", re.I)

_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)


def _sha(value):
    return isinstance(value,str) and bool(_HASH.fullmatch(value))
from .api_source_staging import digest

LEGACY_PROTOCOL = "api.source.project-directory.v1"
PREVIOUS_PROTOCOL = "api.source.project-directory.v2"
PROTOCOL = "api.source.project-directory.v3"
MAX_MEMBERS = 5000
_RECEIPT = {"kind", "rows", "columns", "candidates", "pages", "semantic_hash",
            "revision_present", "complete"}
_BUSINESS = {"complete", "pages_expected", "pages_received", "provider_count",
             "received_count", "mapped_count", "mapped_hash", "schema_before",
             "schema_after", "capture_hash"}


def validate_project_directory_capture(packet):
    if (not isinstance(packet, dict)
            or set(packet) != {"protocol", "run_id", "source_id", "source_version",
                               "complete_receipt", "business_receipt", "candidates",
                               "packet_sha256"}
            or packet["protocol"] != PROTOCOL or packet["source_id"] != SOURCE):
        raise ValueError("api_project_directory_packet_invalid")
    try:
        uuid.UUID(packet["run_id"])
    except (TypeError, ValueError, AttributeError):
        raise ValueError("api_project_directory_run_invalid") from None
    version, full, business, rows = (packet["source_version"],
                                     packet["complete_receipt"],
                                     packet["business_receipt"], packet["candidates"])
    if (not _sha(version) or not isinstance(full, dict) or set(full) != _RECEIPT
            or full["kind"] != "master_sheet" or full["complete"] is not True
            or type(full["rows"]) is not int or not 2 <= full["rows"] <= 5000
            or type(full["columns"]) is not int or full["columns"] < 6
            or type(full["candidates"]) is not int
            or type(full["pages"]) is not int or full["pages"] < 1
            or type(full["revision_present"]) is not bool
            or not _sha(full["semantic_hash"])
            or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_MEMBERS
            or len(rows) != full["candidates"] or len(rows) > full["rows"] - 1):
        raise ValueError("api_project_directory_receipt_invalid")
    seen, names = set(), set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"identity", "values", "parent_source_id"}
                or not isinstance(row["identity"], list)
                or len(row["identity"]) != 5
                or any(not isinstance(part, str) or not _ID.fullmatch(part)
                       for part in row["identity"][:4])
                or row["identity"][1] != "international"
                or not isinstance(row["values"], dict)
                or set(row["values"]) != {"project_name", "project_number"}
                or not isinstance(row["values"]["project_number"], str)
                or len(row["values"]["project_number"].encode("utf-8")) > 256
                or any(ord(ch) < 32 for ch in row["values"]["project_number"])):
            raise ValueError("api_project_directory_candidate_invalid")
        parent = row["parent_source_id"]
        if (not isinstance(parent, str) or parent != parent.strip()
                or len(parent.encode("utf-8")) > 256
                or any(ord(ch) < 32 for ch in parent)):
            raise ValueError("api_project_directory_parent_invalid")
        name = row["values"]["project_name"]
        if (not isinstance(name, str) or not name.strip()
                or len(name.encode("utf-8")) > 512 or _LINK.search(name)
                or _EMAIL.search(name)
                or not isinstance(row["identity"][4], str)
                or not row["identity"][4].startswith("project-id:")
                or not row["identity"][4][11:].strip()
                or row["identity"][4][11:] != row["identity"][4][11:].strip()
                or len(row["identity"][4][11:].encode("utf-8")) > 256
                or any(ord(ch) < 32 for ch in row["identity"][4])):
            raise ValueError("api_project_directory_name_or_id_invalid")
        if name_key(name) in names:
            raise ValueError("api_project_directory_name_ambiguous")
        names.add(name_key(name))
        key = digest(row["identity"])
        if key in seen:
            raise ValueError("api_project_directory_member_duplicate")
        seen.add(key)
    if len({tuple(row["identity"][:4]) for row in rows}) != 1:
        raise ValueError("api_project_directory_parent_namespace_changed")
    validate_project_parent_ids({row["identity"][4][11:]: row["parent_source_id"] for row in rows})
    if (not isinstance(business, dict) or set(business) != _BUSINESS
            or business["complete"] is not True
            or business["pages_expected"] != full["pages"]
            or business["pages_received"] != full["pages"]
            or business["provider_count"] != full["rows"] - 1
            or business["received_count"] != full["rows"] - 1
            or business["mapped_count"] != len(rows)
            or business["mapped_hash"] != digest(rows)
            or any(business[k] != version for k in
                   ("schema_before", "schema_after", "capture_hash"))
            or packet["packet_sha256"] != digest({
                k: v for k, v in packet.items() if k != "packet_sha256"})):
        raise ValueError("api_project_directory_capture_changed")
    return {"member_count": len(rows), "member_hash": digest(sorted(seen)),
            "mapped_hash": digest(rows), "source_version": version}


class ProjectDirectorySink:
    def __init__(self, *, pool=None):
        self._pool = pool
        self.run_id = str(uuid.uuid4())
        self.sheet_pages = 0
        self.candidates_seen = None
        self.selected = []
        self.receipt = None

    async def previous_project_ids(self, tenant, document, sheet):
        """Only unambiguous live bindings in the same resolved sheet qualify."""
        if self._pool is None:
            return {}
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                """select b.source_values->>'project_name' as label, b.provider_identity->>4 as member,
                          b.effective_values->>'project_name' as effective, p.project_name as current_name,
                          b.source_values->>'project_number' as number
                   from business_api_entity_bindings b
                   join cloud_project_master p on p.org_id=b.org_id and p.project_id=b.entity_id
                   where b.org_id='local' and b.entity_type='project_master'
                     and b.source_active and b.suspended_by is null and p.is_deleted=0
                     and b.source_origin->>'source'='project_master'
                     and b.provider_identity->>0=%s and b.provider_identity->>1='international'
                     and b.provider_identity->>2=%s and b.provider_identity->>3=%s
                     and jsonb_array_length(b.provider_identity)=5""", (tenant, document, sheet)
            )).fetchall()
        previous = {}
        seen = set()
        for row in rows:
            label, number = row["label"], row["number"]
            if (label in seen or not label or not number or row["member"] != "project-id:" + number
                    or label != row["effective"] or label != row["current_name"]):
                previous.pop(label, None)
            else:
                previous[label] = number
            seen.add(label)
        return previous

    async def sheet_page(self, source, _token, _sheet, _proof, _region, _values, _formulas):
        if source != SOURCE or self.receipt is not None:
            raise ValueError("api_master_source_changed")
        self.sheet_pages += 1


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


    async def master_candidates(self, source, candidates):
        if (source != SOURCE or self.candidates_seen is not None
                or not isinstance(candidates, (list, tuple))
                or not 1 <= len(candidates) <= MAX_MEMBERS):
            raise ValueError("api_project_directory_candidates_invalid")
        self.candidates_seen = len(candidates)
        self.selected = list(candidates)

    def export(self, snapshots):
        if (not isinstance(snapshots, dict) or set(snapshots) != {SOURCE}
                or not _sha(snapshots[SOURCE]) or self.receipt is None
                or not self.selected):
            raise ValueError("api_project_directory_capture_incomplete")
        version = snapshots[SOURCE]
        business = {"complete": True, "pages_expected": self.receipt["pages"],
                    "pages_received": self.receipt["pages"],
                    "provider_count": self.receipt["rows"] - 1,
                    "received_count": self.receipt["rows"] - 1,
                    "mapped_count": len(self.selected),
                    "mapped_hash": digest(self.selected),
                    "schema_before": version, "schema_after": version,
                    "capture_hash": version}
        body = {"protocol": PROTOCOL, "run_id": self.run_id,
                "source_id": SOURCE, "source_version": version,
                "complete_receipt": self.receipt, "business_receipt": business,
                "candidates": self.selected}
        packet = body | {"packet_sha256": digest(body)}
        validate_project_directory_capture(packet)
        return packet


async def capture_project_directory(claim, *, collector_factory=LarkNightlyCollector, pool=None):
    if getattr(claim, "source_id", None) != SOURCE:
        raise ValueError("api_project_directory_source_changed")
    sink = ProjectDirectorySink(pool=pool)
    result = await collector_factory(sink=sink,
                                     capture_unit="master:project_master",
                                     stable_project_identity=True, project_hierarchy=True)(claim)
    if (not isinstance(result, dict) or result.get("capture_only") is not True
            or result.get("capture_unit") != "master:project_master"):
        raise ValueError("api_project_directory_capture_incomplete")
    return sink.export(result.get("snapshots"))

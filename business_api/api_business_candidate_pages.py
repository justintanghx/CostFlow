"""Bounded, unpublished pages for six qualified Lark business source roles.

Only canonical candidates enter this store. Capture pages, attachment bodies and
provider credentials are not accepted. A sealed receipt proves durable page
completeness, not permission to publish or delete any business entity.
"""

from __future__ import annotations

import hashlib
import re
import uuid

from psycopg.types.json import Jsonb

from .api_atomic_publication import BUSINESS_SOURCES, budget_evidence
from .api_held_business_role import HOLD_MODE, prove_held_role
from .api_nightly_schedule import _authorize
from .api_source_staging import digest, encoded, require_enabled

PAGE_ROWS = 250
PAGE_BYTES = 8 * 1024 * 1024
SET_BYTES = 250 * 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_COMMON = frozenset({"identity", "adoption"})
_ALLOWED = {
    "project_master": _COMMON | {"values", "parent_source_id"},
    "vendor_master": _COMMON | {"values", "source_records", "same_name_source_count"},
    "sfh_contracts": _COMMON | {"project_identity", "project_source_name", "vendor_identity", "vendor_alias_proof", "values",
                                "source_financial_grain"},
    "adu_contracts": _COMMON | {"project_identity", "project_source_name", "vendor_identity", "vendor_alias_proof", "values",
                                "source_financial_grain"},
    "budget_directory": _COMMON | {"source_document_token", "project_identity", "project_source_name",
        "approved_current_source", "validated_total", "layout", "scan",
        "summary_row_index", "qualification_issues", "source_selection",
        "source_item_is_canonical_cost_code", "source_item_column", "source_project_title_proof"},
    "sfh_budget": _COMMON | {"source_document_token", "project_identity", "project_source_name",
        "approved_current_source", "validated_total", "layout", "scan",
        "summary_row_index", "qualification_issues", "source_selection",
        "source_item_is_canonical_cost_code", "source_item_column", "source_project_title_proof"},
}
_VALUES = {
    "project_master": frozenset({"project_name", "project_number"}),
    "vendor_master": frozenset({"vendor_name", "vendor_number", "scope_of_work"}),
    "sfh_contracts": frozenset({"contract_name", "contract_amount", "signed_date",
        "remark", "contracting_method", "award_status"}),
    "adu_contracts": frozenset({"contract_name", "contract_amount", "signed_date",
        "remark", "contracting_method", "award_status"}),
}


def _candidate(source: str, value: dict) -> None:
    if (source not in BUSINESS_SOURCES or not isinstance(value, dict)
            or set(value) - _ALLOWED[source]
            or not isinstance(value.get("identity"), list)
            or not value["identity"]
            or any(not isinstance(part, str) or not part for part in value["identity"])):
        raise ValueError("api_business_candidate_shape_invalid")
    if source == "project_master" and "parent_source_id" in value:
        identity, parent = value["identity"], value["parent_source_id"]
        if (len(identity) != 5 or not identity[4].startswith("project-id:")
                or not identity[4][11:].strip() or identity[4][11:] != identity[4][11:].strip()
                or len(identity[4][11:].encode("utf-8")) > 256
                or any(ord(ch) < 32 for ch in identity[4])
                or not isinstance(parent, str) or parent != parent.strip()
                or len(parent.encode("utf-8")) > 256 or any(ord(ch) < 32 for ch in parent)
                or parent == identity[4][11:]):
            raise ValueError("api_business_project_parent_invalid")
    if source in {"sfh_contracts", "adu_contracts", "budget_directory", "sfh_budget"}:
        identity = value.get("project_identity")
        name = value.get("project_source_name")
        if not ((isinstance(identity, list) and identity
                 and all(isinstance(part, str) and part for part in identity)
                 and name is None)
                or (identity is None and isinstance(name, str)
                    and 0 < len(name.strip().encode("utf-8")) <= 512)):
            raise ValueError("api_business_project_source_invalid")
    if source in {"project_master", "vendor_master", "sfh_contracts", "adu_contracts"}:
        if (not isinstance(value.get("values"), dict)
                or set(value["values"]) - _VALUES[source]):
            raise ValueError("api_business_candidate_shape_invalid")
    if source in {"sfh_contracts", "adu_contracts"} and "vendor_alias_proof" in value:
        proof = value["vendor_alias_proof"]
        if (not isinstance(proof, dict)
                or set(proof) != {"alias", "vendor_id", "vendor_revision",
                                      "binding_revision", "source_identity",
                                      "source_vendor_name", "source_capture_hash"}
                or not isinstance(proof["alias"], str) or not proof["alias"].strip()
                or not isinstance(proof["vendor_id"], str) or not proof["vendor_id"]
                or type(proof["vendor_revision"]) is not int
                or type(proof["binding_revision"]) is not int
                or proof["vendor_revision"] < 1 or proof["binding_revision"] < 1
                or proof["source_identity"] != value.get("vendor_identity")
                or not isinstance(proof["source_vendor_name"], str)
                or not proof["source_vendor_name"]
                or not isinstance(proof["source_capture_hash"], str)
                or not _HASH.fullmatch(proof["source_capture_hash"])):
            raise ValueError("api_business_vendor_alias_proof_invalid")
    if source in {"budget_directory", "sfh_budget"}:
        # The existing manual-import evidence check is shared with publisher.
        budget_evidence(value, source=source)


class ApiBusinessCandidatePages:
    """Append only while collecting; stream one verified page at a time."""

    def __init__(self, pool):
        self.pool = pool

    async def begin(self, *, user, owner_claim: str) -> str:
        require_enabled()
        _authorize(user)
        if not isinstance(owner_claim, str) or not 1 <= len(owner_claim) <= 128:
            raise ValueError("api_business_candidate_owner_invalid")
        set_id = str(uuid.uuid4())
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into business_api_business_candidate_sets(set_id,org_id,owner_claim) "
                "values(%s,%s,%s)", (set_id, user.org_id, owner_claim),
            )
        return set_id

    async def append(self, set_id: str, source: str, rows: list[dict], *, user) -> dict:
        require_enabled()
        _authorize(user)
        if (source not in BUSINESS_SOURCES or not isinstance(rows, list)
                or not 1 <= len(rows) <= PAGE_ROWS):
            raise ValueError("api_business_candidate_page_invalid")
        for row in rows:
            _candidate(source, row)
        if len(encoded(rows)) > PAGE_BYTES:
            raise ValueError("api_business_candidate_page_byte_bound")
        async with self.pool.connection() as conn:
            async with conn.transaction():
                row = await (await conn.execute(
                    "select state from business_api_business_candidate_sets "
                    "where set_id=%s and org_id=%s for update", (set_id, user.org_id),
                )).fetchone()
                if not row or row["state"] != "collecting":
                    raise ValueError("api_business_candidate_set_not_collecting")
                size = await (await conn.execute(
                    "select coalesce(sum(payload_bytes),0) as bytes from "
                    "business_api_business_candidate_pages where set_id=%s", (set_id,),
                )).fetchone()
                if size["bytes"] + len(encoded(rows)) > SET_BYTES:
                    raise ValueError("api_business_candidate_set_byte_bound")
                next_page = await (await conn.execute(
                    "select coalesce(max(page_no),0)+1 as page from "
                    "business_api_business_candidate_pages where set_id=%s and source_id=%s",
                    (set_id, source),
                )).fetchone()
                page = next_page["page"]
                stored = await (await conn.execute(
                    "with body as (select %s::jsonb as value) "
                    "insert into business_api_business_candidate_pages "
                    "(set_id,org_id,source_id,page_no,rows,row_count,payload_bytes,payload_hash) "
                    "select %s,%s,%s,%s,value,jsonb_array_length(value),octet_length(value::text),"
                    "encode(sha256(convert_to(value::text,'UTF8')),'hex') from body "
                    "returning page_no,row_count,payload_bytes,payload_hash",
                    (Jsonb(rows), set_id, user.org_id, source, page),
                )).fetchone()
                if size["bytes"] + stored["payload_bytes"] > SET_BYTES:
                    raise ValueError("api_business_candidate_set_byte_bound")
        return dict(stored)

    async def rebase_without_source(self, set_id: str, source: str, *, user) -> str:
        """Copy valid roles to a new set; leave failed partial pages unpublished.

        Runtime has no DELETE privilege on page bodies. Rebase occurs only on
        a failed source, and the old set becomes terminal failed.
        """
        require_enabled()
        _authorize(user)
        if source not in BUSINESS_SOURCES:
            raise ValueError("api_business_candidate_source_invalid")
        replacement = await self.begin(user=user, owner_claim=f"hold:{set_id}")
        try:
            async with self.pool.connection() as conn:
                state = await (await conn.execute(
                    "select state from business_api_business_candidate_sets "
                    "where set_id=%s and org_id=%s",
                    (set_id, user.org_id),
                )).fetchone()
                if not state or state["state"] != "collecting":
                    raise ValueError("api_business_candidate_set_not_collecting")
            for kept in sorted(BUSINESS_SOURCES - {source}):
                async with self.pool.connection() as conn:
                    span = await (await conn.execute(
                        "select count(*) as pages,coalesce(max(page_no),0) as maximum "
                        "from business_api_business_candidate_pages "
                        "where set_id=%s and org_id=%s and source_id=%s",
                        (set_id, user.org_id, kept),
                    )).fetchone()
                if span["pages"] != span["maximum"]:
                    raise ValueError("api_business_candidate_page_gap")
                for number in range(1, span["pages"] + 1):
                    async with self.pool.connection() as conn:
                        page = await (await conn.execute(
                            "select rows from business_api_business_candidate_pages "
                            "where set_id=%s and org_id=%s and source_id=%s and page_no=%s",
                            (set_id, user.org_id, kept, number),
                        )).fetchone()
                    if not page:
                        raise ValueError("api_business_candidate_page_gap")
                    await self.append(replacement, kept, page["rows"], user=user)
            await self.fail(set_id, user=user)
            return replacement
        except BaseException:
            await self.fail(replacement, user=user)
            raise

    async def seal(self, set_id: str, *, user, receipts: dict, snapshots: dict) -> dict:
        """Require six complete source receipts, including explicit empty roles."""
        require_enabled()
        _authorize(user)
        if set(receipts) != BUSINESS_SOURCES or set(snapshots) != BUSINESS_SOURCES:
            raise ValueError("api_business_candidate_sources_incomplete")
        if any(not isinstance(value, str) or len(value) != 64
               or any(char not in "0123456789abcdef" for char in value)
               for value in snapshots.values()):
            raise ValueError("api_business_candidate_snapshot_invalid")
        async with self.pool.connection() as conn:
            async with conn.transaction():
                current = await (await conn.execute(
                    "select state,manifest,content_root from business_api_business_candidate_sets "
                    "where set_id=%s and org_id=%s for update", (set_id, user.org_id),
                )).fetchone()
                if not current or current["state"] != "collecting":
                    raise ValueError("api_business_candidate_set_not_collecting")
                manifest = {}
                seen_budgets = set()
                for source in sorted(BUSINESS_SOURCES):
                    info = receipts[source]
                    held = isinstance(info, dict) and info.get("mode") == HOLD_MODE
                    if (not isinstance(info, dict) or info.get("complete") is not (not held)
                            or any(type(info.get(key)) is not int or info[key] < 0
                                   for key in ("pages_expected", "pages_received",
                                               "provider_count", "received_count", "mapped_count"))
                            or (not held and info["pages_expected"] < 1)
                            or info["pages_expected"] != info["pages_received"]
                            or info["provider_count"] != info["received_count"]
                            or info["mapped_count"] > info["received_count"]
                            or not isinstance(info.get("mapped_hash"), str)
                            or not _HASH.fullmatch(info["mapped_hash"])
                            or not isinstance(info.get("schema_before"), str)
                            or not _HASH.fullmatch(info["schema_before"])
                            or info["schema_before"] != info.get("schema_after")
                            or not isinstance(info.get("capture_hash"), str)
                            or not _HASH.fullmatch(info["capture_hash"])):
                        raise ValueError("api_business_candidate_receipt_incomplete")
                    if info.get("mode") not in (None, HOLD_MODE):
                        raise ValueError("api_business_candidate_receipt_mode_invalid")
                    if held:
                        if info.get("hold_reason") not in {
                            "sfh_budget_capture_incomplete", "sfh_budget_qualification_failed",
                        }:
                            raise ValueError("api_held_role_reason_invalid")
                        if any(info[key] != 0 for key in (
                            "pages_expected", "pages_received", "provider_count",
                            "received_count", "mapped_count",
                        )) or info["mapped_hash"] != digest([]):
                            raise ValueError("api_held_role_is_not_empty_capture")
                        proof = {key: info[key] for key in (
                            "mode", "held_from_batch", "held_member_count",
                            "held_member_hash", "held_schema_hash",
                        )}
                        async with conn.cursor() as cur:
                            await prove_held_role(
                                cur, org_id=user.org_id, source=source, expected=proof,
                            )
                            await cur.execute(
                                "select provider_key from business_api_entity_bindings "
                                "where org_id=%s and source_active "
                                "and source_origin->>'source'=%s",
                                (user.org_id, source),
                            )
                            for member in await cur.fetchall():
                                if member["provider_key"] in seen_budgets:
                                    raise ValueError("api_business_duplicate_source_identity")
                                seen_budgets.add(member["provider_key"])
                    pages, count, page_root, page_counts = 0, 0, hashlib.sha256(), []
                    mapped = hashlib.sha256(b"[")
                    seen = set()
                    async with conn.cursor(name="business_seal_" + source) as cur:
                        await cur.execute(
                            "select page_no,rows,row_count,payload_bytes,payload_hash from "
                            "business_api_business_candidate_pages where set_id=%s and source_id=%s "
                            "order by page_no", (set_id, source),
                        )
                        async for page in cur:
                            pages += 1
                            if page["page_no"] != pages or page["row_count"] != len(page["rows"]):
                                raise ValueError("api_business_candidate_page_gap")
                            page_counts.append(page["row_count"])
                            page_root.update(encoded([page["page_no"], page["row_count"],
                                                      page["payload_hash"]]))
                            for candidate in page["rows"]:
                                _candidate(source, candidate)
                                identity = digest(candidate["identity"])
                                if identity in seen or (source in {"sfh_budget", "budget_directory"}
                                                        and identity in seen_budgets):
                                    raise ValueError("api_business_duplicate_source_identity")
                                seen.add(identity)
                                if source in {"sfh_budget", "budget_directory"}:
                                    seen_budgets.add(identity)
                                if count:
                                    mapped.update(b",")
                                mapped.update(encoded(candidate))
                                count += 1
                    mapped.update(b"]")
                    if count != info["mapped_count"] or mapped.hexdigest() != info.get("mapped_hash"):
                        raise ValueError("api_business_candidate_mapped_changed")
                    manifest[source] = {"pages": pages, "mapped_count": count,
                                        "page_counts": page_counts,
                                        "mapped_hash": mapped.hexdigest(),
                                        "page_root": page_root.hexdigest(),
                                        "provider_count": info["provider_count"],
                                        "snapshot": snapshots[source],
                                        "receipt": {key: info[key] for key in (
                                            "complete", "pages_expected", "pages_received",
                                            "provider_count", "received_count", "mapped_count",
                                            "mapped_hash", "schema_before", "schema_after",
                                            "capture_hash", *(
                                                ("mode", "held_from_batch", "held_member_count",
                                                 "held_member_hash", "held_schema_hash",
                                                 "hold_reason") if held else ()
                                            ))}}
                root = digest(manifest)
                await conn.execute(
                    "update business_api_business_candidate_sets set state='sealed',"
                    "manifest=%s,content_root=%s where set_id=%s and state='collecting'",
                    (Jsonb(manifest), root, set_id),
                )
                return {"set_id": set_id, "content_root": root, "manifest": manifest}

    async def head(self, set_id: str, *, user) -> dict:
        """Small immutable source receipt for publication, never page bodies."""
        _authorize(user)
        async with self.pool.connection() as conn:
            row = await (await conn.execute(
                "select state,manifest,content_root,owner_claim from "
                "business_api_business_candidate_sets where set_id=%s and org_id=%s",
                (set_id, user.org_id),
            )).fetchone()
        if (not row or row["state"] != "sealed"
                or digest(row["manifest"]) != row["content_root"]
                or set(row["manifest"]) != BUSINESS_SOURCES):
            raise ValueError("api_business_candidate_set_unsealed_or_changed")
        return {"set_id": set_id, "content_root": row["content_root"],
                "manifest": row["manifest"], "owner_claim": row["owner_claim"]}

    async def iter_source(self, set_id: str, source: str, *, user):
        """Read one durable page at a time; never construct a whole batch list."""
        _authorize(user)
        if source not in BUSINESS_SOURCES:
            raise ValueError("api_business_candidate_source_invalid")
        head = await self.head(set_id, user=user)
        async with self.pool.connection() as conn:
            proof = head["manifest"][source]
            root, mapped, count, page_no = hashlib.sha256(), hashlib.sha256(b"["), 0, 0
            while page_no < proof["pages"]:
                page = await (await conn.execute(
                    "select page_no,rows,row_count,payload_hash from "
                    "business_api_business_candidate_pages where set_id=%s and source_id=%s "
                    "and page_no=%s", (set_id, source, page_no + 1),
                )).fetchone()
                if not page or page["page_no"] != page_no + 1:
                    raise ValueError("api_business_candidate_page_gap")
                page_no += 1
                if (page["row_count"] != len(page["rows"])
                        or page["row_count"] != proof["page_counts"][page_no - 1]):
                    raise ValueError("api_business_candidate_page_changed")
                root.update(encoded([page_no, page["row_count"], page["payload_hash"]]))
                for candidate in page["rows"]:
                    _candidate(source, candidate)
                    if count:
                        mapped.update(b",")
                    mapped.update(encoded(candidate))
                    count += 1
                    yield candidate
            mapped.update(b"]")
            if (count != proof["mapped_count"] or root.hexdigest() != proof["page_root"]
                    or mapped.hexdigest() != proof["mapped_hash"]):
                raise ValueError("api_business_candidate_page_changed")

    async def candidate_at(self, set_id: str, source: str, index: int, *, user,
                           proof=None, page_cache=None) -> dict:
        """Resolve an audited origin without loading its whole historical set."""
        if source not in BUSINESS_SOURCES or type(index) is not int or index < 0:
            raise ValueError("api_business_candidate_origin_invalid")
        head = proof if proof is not None else await self.head(set_id, user=user)
        if head["set_id"] != set_id or digest(head["manifest"]) != head["content_root"]:
            raise ValueError("api_business_candidate_set_changed")
        if index >= head["manifest"][source]["mapped_count"]:
            raise ValueError("api_business_candidate_origin_missing")
        before = 0
        page_no = None
        for number, count in enumerate(head["manifest"][source]["page_counts"], start=1):
            if index < before + count:
                page_no = number
                break
            before += count
        if page_no is None:
            raise ValueError("api_business_candidate_origin_missing")
        offset = index - before
        cache_key = (set_id, source, page_no)
        page = (page_cache.get("page") if page_cache is not None
                and page_cache.get("key") == cache_key else None)
        if page is None:
            async with self.pool.connection() as conn:
                page = await (await conn.execute(
                    "select rows,row_count from business_api_business_candidate_pages "
                    "where set_id=%s and org_id=%s and source_id=%s and page_no=%s",
                    (set_id, user.org_id, source, page_no),
                )).fetchone()
            if page_cache is not None:
                page_cache.clear()
                page_cache.update(key=cache_key, page=page)
        if not page or page["row_count"] != len(page["rows"]) or offset >= page["row_count"]:
            raise ValueError("api_business_candidate_origin_missing")
        candidate = page["rows"][offset]
        _candidate(source, candidate)
        return candidate

    async def fail(self, set_id: str, *, user) -> None:
        _authorize(user)
        async with self.pool.connection() as conn:
            await conn.execute(
                "update business_api_business_candidate_sets set state='failed' "
                "where set_id=%s and org_id=%s and state='collecting'", (set_id, user.org_id),
            )

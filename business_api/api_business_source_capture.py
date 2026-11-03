"""Source-only receipts for the four budget/contract roles.

Every provider member is retained as an immutable reference to a verified
server-side sealed capture. This publication advances only its source head;
financial entities and revisions are deliberately untouched.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter

from psycopg.types.json import Jsonb

from .api_nightly_schedule import _authorize
from .api_source_staging import digest, encoded, require_enabled
from .dependency_scopes import lock_global_scope

PROTOCOL = "api.business.source.capture.v1"
ROLES = frozenset({"sfh_budget", "budget_directory", "sfh_contracts", "adu_contracts"})
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_REASONS = {
    "sfh_budget": {
        "qualified": {"qualified"},
        "excluded": {"paused", "excluded_alternate"},
        "unresolved": {"summary_total_unproved", "financial_profile_unqualified",
                       "project_identity_unqualified", "amount_unreadable"},
    },
    "budget_directory": {
        "qualified": {"qualified"},
        "excluded": {"paused", "excluded_alternate", "non_budget_sheet_proved",
                     "source_index_record"},
        "unresolved": {"formal_sheet_unreviewed", "project_identity_unqualified",
                       "financial_profile_unqualified", "amount_unreadable"},
    },
    "sfh_contracts": {
        "qualified": {"qualified"},
        "excluded": {"not_awarded", "empty_template", "historical", "paused"},
        "unresolved": {"award_pair_unqualified", "cost_code_unqualified",
                       "vendor_identity_unqualified", "project_unassigned",
                       "duplicate_financial_grain", "financial_grain_unqualified",
                       "source_parse_unqualified"},
    },
    "adu_contracts": {
        "qualified": {"qualified"},
        "excluded": {"not_awarded", "empty_template", "historical", "paused"},
        "unresolved": {"bid_price_unqualified", "vendor_identity_unqualified",
                       "project_unassigned", "duplicate_financial_grain",
                       "financial_grain_unqualified", "source_parse_unqualified"},
    },
}
_MAX_MEMBERS = 20_000
_MAX_BYTES = 8 * 1024 * 1024


def _sha(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def packet_from_verified_capture(*, run_id, source_id, sealed_run_id,
                                 sealed_sha256, source_version, capture_hash,
                                 schema_hash, expected_pages, expected_members,
                                 pages, decisions, expected_head=None):
    """Bind shared qualification decisions to every verified raw member.

    The trusted caller verifies the sealed file SHA and pagination before
    passing complete source pages. Raw row bodies are hashed and discarded;
    neither packet nor database receipt contains them. ``decisions`` is keyed
    by the digest of the stable provider identity, with no default disposition.
    """
    if (type(expected_pages) is not int or expected_pages < 1
            or type(expected_members) is not int or expected_members < 0
            or not isinstance(decisions, dict)):
        raise ValueError("api_business_capture_original_receipt_invalid")
    members, page_receipts, seen = [], [], set()
    for page_no, page in enumerate(pages, start=1):
        if (not isinstance(page, dict) or set(page) != {"page_no", "items"}
                or page["page_no"] != page_no or not isinstance(page["items"], list)):
            raise ValueError("api_business_capture_original_page_invalid")
        page_refs = []
        for item in page["items"]:
            if (not isinstance(item, dict)
                    or set(item) != {"provider_identity", "raw_record"}):
                raise ValueError("api_business_capture_original_member_invalid")
            identity = item["provider_identity"]
            key = digest(identity)
            if key in seen or key not in decisions:
                raise ValueError("api_business_capture_decision_missing_or_duplicate")
            seen.add(key)
            decision = decisions[key]
            if not isinstance(decision, dict) or set(decision) != {
                    "state", "reason", "candidate_hash"}:
                raise ValueError("api_business_capture_decision_invalid")
            raw_hash = digest(item["raw_record"])
            page_refs.append([identity, raw_hash])
            members.append({"provider_identity": identity, "page_no": page_no,
                            "raw_hash": raw_hash, **decision})
        page_receipts.append({"page_no": page_no, "member_count": len(page_refs),
                              "member_hash": digest(page_refs)})
        if len(members) > _MAX_MEMBERS or page_no > expected_pages:
            raise ValueError("api_business_capture_original_count_changed")
    if (len(page_receipts) != expected_pages or len(members) != expected_members
            or seen != set(decisions)):
        raise ValueError("api_business_capture_original_count_changed")
    body = {
        "protocol": PROTOCOL, "run_id": run_id, "source_id": source_id,
        "sealed_run_id": sealed_run_id, "sealed_sha256": sealed_sha256,
        "source_version": source_version,
        "capture_receipt": {
            "complete": True, "pages_expected": expected_pages,
            "pages_received": len(page_receipts),
            "provider_count": expected_members, "received_count": len(members),
            "capture_hash": capture_hash, "schema_hash": schema_hash,
            "pages": page_receipts,
        },
        "expected_head": expected_head, "members": members,
    }
    packet = body | {"packet_sha256": digest(body)}
    validate_capture_packet(packet)
    return packet


def validate_capture_packet(packet):
    """Bind a full, independently verified capture to all member decisions.

    The caller must have checked the sealed capture SHA and original pagination;
    this function prevents reclassification, omission and mismatched references
    after that check. Raw row bodies never enter the packet or receipt.
    """
    if (not isinstance(packet, dict) or set(packet) != {
        "protocol", "run_id", "source_id", "sealed_run_id", "sealed_sha256",
        "source_version", "capture_receipt", "expected_head", "members",
        "packet_sha256",
    } or packet["protocol"] != PROTOCOL or packet["source_id"] not in ROLES
            or not isinstance(packet["sealed_run_id"], str)
            or not 1 <= len(packet["sealed_run_id"]) <= 128
            or not _sha(packet["sealed_sha256"])
            or not _sha(packet["source_version"])):
        raise ValueError("api_business_capture_packet_invalid")
    try:
        uuid.UUID(packet["run_id"])
    except (TypeError, ValueError, AttributeError):
        raise ValueError("api_business_capture_run_invalid") from None
    receipt = packet["capture_receipt"]
    if (not isinstance(receipt, dict) or set(receipt) != {
        "complete", "pages_expected", "pages_received", "provider_count",
        "received_count", "capture_hash", "schema_hash", "pages",
    } or receipt["complete"] is not True
            or any(type(receipt[key]) is not int or receipt[key] < 0 for key in (
                "pages_expected", "pages_received", "provider_count", "received_count"))
            or receipt["pages_expected"] < 1
            or receipt["pages_expected"] != receipt["pages_received"]
            or receipt["provider_count"] != receipt["received_count"]
            or not _sha(receipt["capture_hash"])
            or not _sha(receipt["schema_hash"])
            or not isinstance(receipt["pages"], list)
            or len(receipt["pages"]) != receipt["pages_received"]):
        raise ValueError("api_business_capture_incomplete")
    expected = packet["expected_head"]
    if expected is not None and (not isinstance(expected, dict)
            or set(expected) != {"revision", "source_version", "candidate_hash", "batch_id"}
            or type(expected["revision"]) is not int or expected["revision"] < 1
            or not _sha(expected["source_version"])
            or not _sha(expected["candidate_hash"])
            or not isinstance(expected["batch_id"], str)):
        raise ValueError("api_business_capture_expected_head_invalid")
    members = packet["members"]
    if (not isinstance(members, list) or len(members) != receipt["provider_count"]
            or len(members) > _MAX_MEMBERS or len(encoded(packet)) > _MAX_BYTES):
        raise ValueError("api_business_capture_member_count_invalid")
    seen, counts, page_members = set(), Counter(), {}
    for member in members:
        if (not isinstance(member, dict) or set(member) != {
                "provider_identity", "page_no", "raw_hash", "state", "reason",
                "candidate_hash"}
                or not isinstance(member["provider_identity"], list)
                or not member["provider_identity"]
                or any(not isinstance(part, str) or not part or len(part) > 256
                       for part in member["provider_identity"])
                or type(member["page_no"]) is not int
                or not 1 <= member["page_no"] <= receipt["pages_received"]
                or not _sha(member["raw_hash"])
                or member["state"] not in _REASONS[packet["source_id"]]
                or member["reason"] not in _REASONS[packet["source_id"]][member["state"]]
                or (member["state"] == "qualified") != _sha(member["candidate_hash"])):
            raise ValueError("api_business_capture_member_invalid")
        identity = digest(member["provider_identity"])
        if identity in seen:
            raise ValueError("api_business_capture_duplicate_identity")
        seen.add(identity)
        counts[member["state"]] += 1
        page_members.setdefault(member["page_no"], []).append(
            [member["provider_identity"], member["raw_hash"]])
    for page_no, page in enumerate(receipt["pages"], start=1):
        rows = page_members.get(page_no, [])
        if (not isinstance(page, dict)
                or set(page) != {"page_no", "member_count", "member_hash"}
                or type(page["page_no"]) is not int or page["page_no"] != page_no
                or type(page["member_count"]) is not int
                or page["member_count"] != len(rows)
                or not _sha(page["member_hash"])
                or page["member_hash"] != digest(rows)):
            raise ValueError("api_business_capture_page_members_changed")
    body = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if packet["packet_sha256"] != digest(body):
        raise ValueError("api_business_capture_packet_changed")
    return {
        "source_id": packet["source_id"], "source_version": packet["source_version"],
        "capture_hash": receipt["capture_hash"], "sealed_sha256": packet["sealed_sha256"],
        "member_root": digest(members), "counts": {
            state: counts[state] for state in ("qualified", "excluded", "unresolved")},
        "financial_state": "not_ready",
    }


def _head(row):
    return None if row is None else {
        "revision": int(row["revision"]), "source_version": row["source_version"],
        "candidate_hash": row["candidate_hash"], "batch_id": str(row["batch_id"]),
    }


async def require_no_unresolved_capture(cur, receipts, *, org_id):
    """Fence full finance against an unresolved head for the same capture.

    A full batch must use the current captured source version, then prove zero
    unresolved members. An old prepared batch cannot become current merely
    because a newer source-only head was published.
    """
    if not isinstance(receipts, dict):
        raise ValueError("api_business_capture_receipts_invalid")
    await cur.execute("select to_regclass('business_api_scoped_source_heads') as relation")
    if (await cur.fetchone())["relation"] is None:
        return  # Legacy full-batch schema predates source-scoped publication.
    await cur.execute(
        "select h.source_id,h.scope_key,b.result from business_api_scoped_source_heads h "
        "join business_api_atomic_batches b on b.batch_id=h.batch_id "
        "and b.org_id=h.org_id where h.org_id=%s and h.source_id=any(%s) "
        "and b.state='published'",
        (org_id, sorted(ROLES)),
    )
    for row in await cur.fetchall():
        if row["scope_key"] != digest(["full", row["source_id"]]):
            continue
        result = row["result"]
        source_receipt = receipts.get(row["source_id"])
        if (not isinstance(result, dict) or not isinstance(source_receipt, dict)
                or not _sha(result.get("capture_hash"))
                or not _sha(source_receipt.get("capture_hash"))
                or not isinstance(result.get("counts"), dict)
                or type(result["counts"].get("unresolved")) is not int):
            raise ValueError("api_business_capture_financial_fence_unproven")
        if result["capture_hash"] != source_receipt["capture_hash"]:
            raise ValueError("api_business_capture_financial_source_changed")
        if result["counts"]["unresolved"]:
            raise ValueError("api_business_capture_financial_not_ready")


class ApiBusinessSourceCapturePublication:
    """Atomic source head and immutable member receipt; no financial writes."""

    def __init__(self, repository):
        self.repo = repository

    async def publish(self, packet, *, user, claim=None, receipt=None,
                      mark_published=None, dependency_versions=None):
        _authorize(user)
        require_enabled()
        summary = validate_capture_packet(packet)
        source = packet["source_id"]
        nightly = claim is not None
        if nightly:
            if (claim.source_id != source or packet["run_id"] != claim.claim_id
                    or not isinstance(receipt, dict)
                    or receipt.get("source_id") != source
                    or receipt.get("claim_id") != claim.claim_id
                    or receipt.get("batch_id") != packet["run_id"]
                    or receipt.get("source_hash") != packet["source_version"]
                    or mark_published is None
                    or not isinstance(dependency_versions, dict)):
                raise ValueError("api_business_capture_nightly_claim_changed")
        elif any(item is not None for item in
                 (receipt, mark_published, dependency_versions)):
            raise ValueError("api_business_capture_nightly_claim_incomplete")
        scope = digest(["full", source])
        batch_id = packet["run_id"]
        candidate_hash = digest([summary["member_root"], summary["capture_hash"],
                                 summary["financial_state"]])
        async with self.repo._pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await lock_global_scope(cur, org_id=user.org_id)
                    if nightly:
                        from .api_business_source_nightly_binding import dependency_versions_for
                        current = await dependency_versions_for(cur, source, user.org_id)
                        if current != dependency_versions:
                            raise ValueError("api_master_inputs_changed")
                        if receipt["dependency_hash"] != digest({
                                "base_version": digest(packet["expected_head"]),
                                "dependency_versions": dependency_versions}):
                            raise ValueError("api_business_capture_nightly_receipt_changed")
                    await cur.execute(
                        "select prepared_payload,request_hash,state,result from "
                        "business_api_atomic_batches where batch_id=%s and org_id=%s "
                        "and user_id=%s for update",
                        (batch_id, user.org_id, user.user_id),
                    )
                    previous = await cur.fetchone()
                    if previous:
                        if nightly:
                            # A historical standalone receipt is not a nightly
                            # slot commit, even if its packet bytes match.
                            raise ValueError("api_business_capture_nightly_batch_reused")
                        if (previous["request_hash"] != packet["packet_sha256"]
                                or previous["prepared_payload"] != packet
                                or previous["state"] != "published"):
                            raise ValueError("api_business_capture_batch_changed")
                        return previous["result"]
                    await cur.execute(
                        "select revision,source_version,candidate_hash,batch_id from "
                        "business_api_scoped_source_heads where org_id=%s and source_id=%s "
                        "and scope_key=%s for update", (user.org_id, source, scope),
                    )
                    head = _head(await cur.fetchone())
                    if head != packet["expected_head"]:
                        raise ValueError("api_business_capture_head_changed")
                    # A new run id cannot turn the same captured bytes from
                    # unresolved into qualified, even after another capture
                    # temporarily became the head. A genuinely new capture
                    # may be evaluated under the current shared rules.
                    await cur.execute(
                        "select result from business_api_atomic_batches "
                        "where org_id=%s and state='published' "
                        "and result->>'source_id'=%s "
                        "and result->>'capture_hash'=%s",
                        (user.org_id, source, summary["capture_hash"]),
                    )
                    for prior in await cur.fetchall():
                        prior_result = prior["result"]
                        if (not isinstance(prior_result, dict)
                                or not _sha(prior_result.get("member_root"))):
                            raise ValueError("api_business_capture_previous_unproven")
                        if prior_result["member_root"] != summary["member_root"]:
                            raise ValueError("api_business_capture_same_input_reclassified")
                    changed = head is None or (head["source_version"] != summary["source_version"]
                                               or head["candidate_hash"] != candidate_hash)
                    # The scoped head has a non-deferrable FK to this batch.
                    # Insert a prepared record first, then advance the head and
                    # seal the result in the very same database transaction.
                    await cur.execute(
                        "insert into business_api_atomic_batches"
                        "(batch_id,org_id,user_id,request_hash,prepared_payload,state) "
                        "values(%s,%s,%s,%s,%s,'prepared')",
                        (batch_id, user.org_id, user.user_id, packet["packet_sha256"],
                         Jsonb(packet)),
                    )
                    if changed:
                        revision = 1 if head is None else head["revision"] + 1
                        await cur.execute(
                            "insert into business_api_scoped_source_heads"
                            "(org_id,source_id,scope_key,source_version,candidate_hash,batch_id,revision) "
                            "values(%s,%s,%s,%s,%s,%s,%s) on conflict(org_id,source_id,scope_key) "
                            "do update set source_version=excluded.source_version,"
                            "candidate_hash=excluded.candidate_hash,batch_id=excluded.batch_id,"
                            "revision=excluded.revision,updated_at=clock_timestamp()",
                            (user.org_id, source, scope, summary["source_version"],
                             candidate_hash, batch_id, revision),
                        )
                        head = {"revision": revision, "source_version": summary["source_version"],
                                "candidate_hash": candidate_hash, "batch_id": batch_id}
                    result = {"batch_id": batch_id, "source_head": head, "changed": changed,
                              **summary}
                    await cur.execute(
                        "update business_api_atomic_batches set state='published',result=%s "
                        "where batch_id=%s and org_id=%s and state='prepared'",
                        (Jsonb(result), batch_id, user.org_id),
                    )
                    if nightly:
                        await mark_published(cur, claim, user=user, receipt=receipt)
                    return result

    async def readback(self, batch_id, *, user):
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select prepared_payload,request_hash,state,result from "
                    "business_api_atomic_batches where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id),
                )
                row = await cur.fetchone()
                if (not row or row["state"] != "published"
                        or digest({key: value for key, value in row["prepared_payload"].items()
                                   if key != "packet_sha256"}) != row["request_hash"]):
                    raise ValueError("api_business_capture_batch_unproven")
                summary = validate_capture_packet(row["prepared_payload"])
                if any(row["result"].get(key) != value for key, value in summary.items()):
                    raise ValueError("api_business_capture_result_changed")
                source = summary["source_id"]
                candidate_hash = digest([summary["member_root"], summary["capture_hash"],
                                         summary["financial_state"]])
                recorded_head = row["result"].get("source_head")
                if (not isinstance(recorded_head, dict)
                        or row["result"].get("batch_id") != batch_id
                        or type(row["result"].get("changed")) is not bool
                        or type(recorded_head.get("revision")) is not int
                        or recorded_head["revision"] < 1
                        or recorded_head.get("source_version") != summary["source_version"]
                        or recorded_head.get("candidate_hash") != candidate_hash):
                    raise ValueError("api_business_capture_result_changed")
                await cur.execute(
                    "select revision,source_version,candidate_hash,batch_id from "
                    "business_api_scoped_source_heads where org_id=%s and source_id=%s "
                    "and scope_key=%s", (user.org_id, source, digest(["full", source])),
                )
                head = _head(await cur.fetchone())
                # A newer source version may now own the head. The immutable
                # historical receipt remains readable for lost-reply recovery.
                return row["result"] | {"is_current": head == recorded_head}

    async def financial_status(self, source_id, *, user):
        """Expose pending source status without promoting an old rollup."""
        if user.org_id != "local" or not user.user_id:
            raise ValueError("api_business_capture_read_forbidden")
        if source_id not in ROLES:
            raise ValueError("api_business_capture_source_invalid")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select h.revision,h.source_version,h.candidate_hash,h.batch_id,"
                    "b.result from business_api_scoped_source_heads h "
                    "join business_api_atomic_batches b on b.batch_id=h.batch_id "
                    "and b.org_id=h.org_id where h.org_id=%s and h.source_id=%s "
                    "and h.scope_key=%s and b.state='published'",
                    (user.org_id, source_id, digest(["full", source_id])),
                )
                row = await cur.fetchone()
                if not row:
                    return {"source_head": None, "financial_state": "not_initialized",
                            "financial_is_current": False, "last_confirmed_revision": 0}
                result = row["result"]
                if (not isinstance(result, dict) or result.get("financial_state") != "not_ready"
                        or result.get("source_head") != _head(row)):
                    raise ValueError("api_business_capture_status_changed")
                await cur.execute(
                    "select coalesce(max(output_revision),0) as revision "
                    "from business_project_rollup_outputs"
                )
                last_confirmed = (await cur.fetchone())["revision"]
                return {"source_head": _head(row), "financial_state": "not_ready",
                        "financial_is_current": False,
                        "last_confirmed_revision": last_confirmed,
                        "counts": result["counts"]}

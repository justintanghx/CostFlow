"""Vendor-ID scoped atomic master update using the existing source transaction pattern.

All source selection and receipt validation is delegated to the trusted vendor
capture adapter. This module changes no finance result or other source head.
"""

from __future__ import annotations

import asyncio
import uuid

from psycopg.types.json import Json, Jsonb

from .api_atomic_publication import require_publication_enabled
from .api_entity_bindings import bind_source_entity, entity_values, seal_effective_entity
from .api_lark_business_qualifier import ApiLarkBusinessQualifier
from .api_leaf_preparation import input_fence
from .api_nightly_schedule import _authorize
from .api_paged_publication import _admit_inputs
from .api_source_staging import digest, encoded
from .api_vendor_direct_capture import (
    MAX_PACKET_BYTES,
    PROTOCOL,
    validate_vendor_packet,
)
from .api_vendor_direct_capture import (
    SOURCE as VENDOR_SOURCE,
)
from .dependency_scopes import lock_global_scope
from .file_imports import _apply_vendor_master


def _head(row):
    if row is None:
        return None
    return {"revision": row["revision"], "source_version": row["source_version"],
            "batch_id": str(row["batch_id"])}


def _verify_batch_scope(saved, expected_vendor_id):
    payload = saved["prepared_payload"]
    if (not isinstance(payload, dict) or payload.get("protocol") != PROTOCOL
            or payload.get("source_id") != VENDOR_SOURCE
            or payload.get("scope_key") != digest(expected_vendor_id)
            or digest(payload) != saved["request_hash"]):
        raise ValueError("api_vendor_batch_scope_changed")
    return payload


def _verify_claim_binding(payload, claim):
    """A scheduled batch may commit only with its original claim and slot."""
    bound = payload.get("claim_id")
    if ((bound is None) != (claim is None)
            or (claim is not None and bound != claim.claim_id)):
        raise ValueError("api_vendor_batch_claim_changed")

class ApiVendorSourcePublication:
    def __init__(self, repository):
        self.repo = repository

    async def _head(self, cur, user, scope_key, *, lock=False):
        await cur.execute(
            "select revision,source_version,batch_id,candidate_hash "
            "from business_api_scoped_source_heads "
            "where org_id=%s and source_id=%s and scope_key=%s" +
            (" for update" if lock else ""), (user.org_id, VENDOR_SOURCE, scope_key))
        return await cur.fetchone()

    async def readback(self, batch_id, *, user, expected_vendor_id):
        """Verify the committed head, origin and product master row."""
        _authorize(user)
        scope_key = digest(expected_vendor_id)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select state,result,prepared_payload,request_hash "
                    "from business_api_atomic_batches where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id))
                batch = await cur.fetchone()
                if (not batch or batch["state"] != "published"
                        or digest(batch["prepared_payload"]) != batch["request_hash"]
                        or batch["prepared_payload"].get("scope_key") != scope_key):
                    raise ValueError("api_master_readback_batch_changed")
                _verify_batch_scope(batch, expected_vendor_id)
                result = batch["result"]
                head = await self._head(cur, user, scope_key)
                if not head or _head(head) != result["source_head"]:
                    raise ValueError("api_master_readback_head_changed")
                candidate = batch["prepared_payload"]["business"][VENDOR_SOURCE][0]
                await cur.execute(
                    "select entity_id,source_origin from business_api_entity_bindings "
                    "where org_id=%s and entity_type=%s and provider_key=%s",
                    (user.org_id, VENDOR_SOURCE, digest(candidate["identity"])))
                binding = await cur.fetchone()
                origin = binding["source_origin"] if binding else None
                if (not binding or origin is None
                        or origin.get("batch_id") != result["source_head"]["batch_id"]
                        or origin.get("source") != VENDOR_SOURCE
                        or origin.get("hash") != digest(candidate)):
                    raise ValueError("api_master_readback_origin_changed")
                await cur.execute(
                    "select vendor_name,revision,is_deleted from cloud_vendor_master "
                    "where org_id=%s and vendor_id=%s",
                    (user.org_id, binding["entity_id"]))
                vendor = await cur.fetchone()
                if (not vendor or vendor["is_deleted"]
                        or vendor["vendor_name"] != result["vendor_name"]
                        or vendor["revision"] != result["vendor_revision"]):
                    raise ValueError("api_vendor_readback_changed")
                return {"batch_id": str(batch_id), "source_id": VENDOR_SOURCE,
                        "source_head": _head(head), "vendor_id": binding["entity_id"],
                        "vendor_name": vendor["vendor_name"],
                        "vendor_revision": vendor["revision"],
                        "financial_state": result["financial_state"],
                        "other_sources": "not_updated_this_batch"}

    async def current_head(self, *, user, expected_vendor_id):
        _authorize(user)
        scope_key = digest(expected_vendor_id)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                return _head(await self._head(cur, user, scope_key))

    async def prepare(self, packet, *, user, expected_vendor_id,
                      expected_head=None, claim_id=None):
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        body = validate_vendor_packet(packet, expected_vendor_id=expected_vendor_id)
        if expected_head is not None and (not isinstance(expected_head, dict)
                or set(expected_head) != {"revision", "source_version", "batch_id"}):
            raise ValueError("api_master_expected_head_invalid")
        if claim_id is not None:
            try:
                claim_id = str(uuid.UUID(claim_id))
            except (TypeError, ValueError, AttributeError):
                raise ValueError("api_master_claim_id_invalid") from None
        scope_key = digest(expected_vendor_id)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await _admit_inputs(cur, org_id=user.org_id)
                fence = await input_fence(cur)
                head = await self._head(cur, user, scope_key)
                if _head(head) != expected_head:
                    raise ValueError("api_master_source_head_changed")
                payload = {"protocol": PROTOCOL, "source_id": VENDOR_SOURCE,
                           "scope_key": scope_key, "expected_head": expected_head,
                           "claim_id": claim_id,
                           "input_fence": fence, "packet": packet,
                           # Existing published-source replay reads these keys.
                           "mapper": ApiLarkBusinessQualifier.version,
                           "business": {VENDOR_SOURCE: body["candidates"]},
                           "business_receipts": {VENDOR_SOURCE: body["business_receipt"]}}
                if len(encoded(payload)) > MAX_PACKET_BYTES:
                    raise ValueError("api_master_batch_byte_bound")
                batch_id = str(uuid.uuid4())
                await cur.execute(
                    "insert into business_api_atomic_batches"
                    "(batch_id,org_id,user_id,request_hash,prepared_payload) "
                    "values(%s,%s,%s,%s,%s)",
                    (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)))
                return batch_id

    async def prepare_for_claim(self, packet, *, claim, user, expected_vendor_id):
        """Adapter contract for the optional source-nightly worker."""
        if claim.source_id != VENDOR_SOURCE:
            raise ValueError("api_master_claim_source_changed")
        head = await self.current_head(user=user, expected_vendor_id=expected_vendor_id)
        batch_id = await self.prepare(
            packet, user=user, expected_vendor_id=expected_vendor_id,
            expected_head=head, claim_id=claim.claim_id)
        async with self.repo._pool.connection() as conn:
            row = await (await conn.execute(
                "select prepared_payload from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id))).fetchone()
        if not row:
            raise ValueError("api_master_prepared_batch_missing")
        return {"source_id": VENDOR_SOURCE, "claim_id": claim.claim_id,
                "batch_id": batch_id, "source_hash": packet["source_version"],
                "base_version": digest(head),
                "dependency_versions": {"input_fence": row["prepared_payload"]["input_fence"]}}

    async def publish_for_claim(self, *, claim, captured, receipt, user,
                                mark_published, expected_vendor_id):
        """Publish and mark the scheduler slot in the same database transaction."""
        if (not isinstance(captured, dict) or not isinstance(receipt, dict)
                or captured.get("source_id") != VENDOR_SOURCE
                or captured.get("claim_id") != claim.claim_id
                or captured.get("batch_id") != receipt.get("batch_id")):
            raise ValueError("api_master_claim_capture_changed")
        return await self.publish(captured["batch_id"], user=user,
                                  expected_vendor_id=expected_vendor_id,
                                  claim=claim, receipt=receipt,
                                  mark_published=mark_published)

    async def publish(self, batch_id, *, user, expected_vendor_id,
                      claim=None, receipt=None, mark_published=None):
        _authorize(user)
        if (claim is None) != (receipt is None) or (claim is None) != (mark_published is None):
            raise ValueError("api_master_schedule_arguments_incomplete")
        async with self.repo._pool.connection() as conn:
            saved = await (await conn.execute(
                "select state,result,prepared_payload,request_hash from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id))).fetchone()
        if not saved:
            raise ValueError("api_master_batch_not_found")
        _verify_claim_binding(_verify_batch_scope(saved, expected_vendor_id), claim)
        if saved["state"] == "published":
            return saved["result"]
        require_publication_enabled(allow_deferred=True)
        try:
            async with asyncio.timeout(45):
                async with self.repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("set local lock_timeout='5s'")
                        await cur.execute("set local statement_timeout='30s'")
                        await _admit_inputs(cur, org_id=user.org_id)
                        await cur.execute(
                            "select * from business_api_atomic_batches "
                            "where batch_id=%s and org_id=%s and user_id=%s for update",
                            (batch_id, user.org_id, user.user_id))
                        saved = await cur.fetchone()
                        if not saved:
                            raise ValueError("api_master_batch_not_found")
                        _verify_claim_binding(_verify_batch_scope(saved, expected_vendor_id), claim)
                        if saved["state"] == "published":
                            return saved["result"]
                        payload = saved["prepared_payload"]
                        if (payload.get("protocol") != PROTOCOL
                                or digest(payload) != saved["request_hash"]
                                or payload.get("scope_key") != digest(expected_vendor_id)
                                or payload.get("source_id") != VENDOR_SOURCE):
                            raise ValueError("api_master_batch_changed")
                        packet = payload["packet"]
                        body = validate_vendor_packet(packet, expected_vendor_id=expected_vendor_id)
                        if claim is not None:
                            dependency_hash = digest({
                                "base_version": digest(payload["expected_head"]),
                                "dependency_versions": {"input_fence": payload["input_fence"]}})
                            if (payload["claim_id"] != claim.claim_id
                                    or claim.source_id != VENDOR_SOURCE
                                    or receipt.get("source_id") != VENDOR_SOURCE
                                    or receipt.get("claim_id") != claim.claim_id
                                    or receipt.get("batch_id") != str(batch_id)
                                    or receipt.get("source_hash") != packet["source_version"]
                                    or receipt.get("dependency_hash") != dependency_hash):
                                raise ValueError("api_master_schedule_receipt_changed")
                        if payload["business"] != {VENDOR_SOURCE: body["candidates"]}:
                            raise ValueError("api_master_candidate_payload_changed")
                        if payload["business_receipts"] != {VENDOR_SOURCE: body["business_receipt"]}:
                            raise ValueError("api_master_receipt_payload_changed")
                        if await input_fence(cur) != payload["input_fence"]:
                            raise ValueError("api_master_input_fence_changed")
                        # lock_global_scope itself advances the global dependency
                        # revision. Compare the prepared input fence first while
                        # _admit_inputs already holds the exclusive writer gate.
                        await lock_global_scope(cur, org_id=user.org_id)
                        head = await self._head(cur, user, payload["scope_key"], lock=True)
                        if _head(head) != payload["expected_head"]:
                            raise ValueError("api_master_source_head_changed")
                        candidate = body["candidates"][0]
                        candidate_hash = digest(candidate)
                        if head and head["source_version"] == packet["source_version"]:
                            if head["candidate_hash"] != candidate_hash:
                                raise ValueError("api_master_source_version_conflict")
                            await cur.execute(
                                "select entity_id from business_api_entity_bindings "
                                "where org_id=%s and entity_type=%s and provider_key=%s",
                                (user.org_id, VENDOR_SOURCE, digest(candidate["identity"])))
                            binding = await cur.fetchone()
                            if not binding:
                                raise ValueError("api_master_source_head_binding_missing")
                            current = await entity_values(cur, VENDOR_SOURCE, binding["entity_id"])
                            if not current or current["is_deleted"]:
                                raise ValueError("api_vendor_source_head_entity_missing")
                            result = {"batch_id": str(batch_id), "source_id": VENDOR_SOURCE,
                                      "scope_key": payload["scope_key"],
                                      "source_head": _head(head), "changed": False,
                                      "vendor_id": binding["entity_id"],
                                      "vendor_revision": current["revision"],
                                      "vendor_name": current["vendor_name"],
                                      "financial_state": "not_changed",
                                      "other_sources": "not_updated_this_batch"}
                        else:
                            if head:
                                # A previously published complete snapshot may
                                # not be made current again by a late request.
                                # An intentional revert needs a new captured
                                # source version and its own review/claim.
                                await cur.execute(
                                    "select exists(select 1 from business_api_atomic_batches "
                                    "where org_id=%s and state='published' "
                                    "and prepared_payload->>'protocol'=%s "
                                    "and prepared_payload->>'source_id'=%s "
                                    "and prepared_payload->>'scope_key'=%s "
                                    "and prepared_payload->'packet'->>'source_version'=%s) as seen",
                                    (user.org_id, PROTOCOL, VENDOR_SOURCE,
                                     payload["scope_key"], packet["source_version"]),
                                )
                                if (await cur.fetchone())["seen"]:
                                    raise ValueError("api_vendor_source_version_replay")
                            # This first vertical slice owns only master data. An
                            # existing financial model requires its separate full
                            # dependency recalculation path.
                            await cur.execute(
                                "select exists(select 1 from source_transactions) "
                                "or exists(select 1 from cloud_project_budget_versions) "
                                "or exists(select 1 from cloud_contract_ledger) as present")
                            if (await cur.fetchone())["present"]:
                                raise ValueError("api_master_financial_dependency_requires_full_publication")
                            entity_id, values, different = await bind_source_entity(
                                cur, kind=VENDOR_SOURCE, identity=candidate["identity"],
                                values=candidate["values"])
                            if different:
                                row = dict(values)
                                row["vendor_id"] = entity_id
                                await _apply_vendor_master(cur, [row],
                                                           bound_ids=(entity_id,))
                            await seal_effective_entity(cur, VENDOR_SOURCE, entity_id, expected=values)
                            current = await entity_values(cur, VENDOR_SOURCE, entity_id)
                            if not current or current["is_deleted"]:
                                raise ValueError("api_master_readback_missing")
                            await cur.execute(
                                "update business_api_entity_bindings set source_origin=%s "
                                "where org_id='local' and entity_type=%s and provider_key=%s",
                                (Jsonb({"batch_id": str(batch_id), "source": VENDOR_SOURCE,
                                        "index": 0, "hash": candidate_hash}),
                                 VENDOR_SOURCE, digest(candidate["identity"])))
                            revision = 1 if head is None else head["revision"] + 1
                            await cur.execute(
                                "insert into business_api_scoped_source_heads"
                                "(org_id,source_id,scope_key,source_version,candidate_hash,batch_id,revision) "
                                "values(%s,%s,%s,%s,%s,%s,%s) "
                                "on conflict(org_id,source_id,scope_key) do update set "
                                "source_version=excluded.source_version,candidate_hash=excluded.candidate_hash,"
                                "batch_id=excluded.batch_id,revision=excluded.revision,updated_at=clock_timestamp()",
                                (user.org_id, VENDOR_SOURCE, payload["scope_key"],
                                 packet["source_version"], candidate_hash, batch_id, revision))
                            result = {"batch_id": str(batch_id), "source_id": VENDOR_SOURCE,
                                      "scope_key": payload["scope_key"],
                                      "source_head": {"revision": revision,
                                                      "source_version": packet["source_version"],
                                                      "batch_id": str(batch_id)},
                                      "vendor_id": entity_id,
                                      "vendor_revision": current["revision"],
                                      "vendor_name": current["vendor_name"],
                                      "changed": different,
                                      "financial_state": "not_initialized",
                                      "other_sources": "not_updated_this_batch",
                                      "capture_run_id": packet["run_id"],
                                      "full_source_rows": body["complete_receipt"]["rows"] - 1,
                                      "published_scope_rows": 1}
                        await cur.execute(
                            "update business_api_atomic_batches set state='published',result=%s "
                            "where batch_id=%s", (Jsonb(result), batch_id))
                        if mark_published is not None:
                            await mark_published(cur, claim, user=user, receipt=receipt)
                        return result
        except Exception:
            # COMMIT can succeed even when its acknowledgement is lost.
            async with self.repo._pool.connection() as conn:
                committed = await (await conn.execute(
                    "select state,result,prepared_payload,request_hash from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id))).fetchone()
            if committed and committed["state"] == "published":
                _verify_batch_scope(committed, expected_vendor_id)
                return committed["result"]
            raise


class VendorMasterSourceWorkerAdapter:
    """Use an injected trusted capture; does not start a clock or provider client."""

    def __init__(self, repository, *, user, expected_vendor_id, fetch_packet):
        self.publication = ApiVendorSourcePublication(repository)
        self.user = user
        self.expected_vendor_id = expected_vendor_id
        self.fetch_packet = fetch_packet

    async def collect(self, claim):
        packet = await self.fetch_packet(claim)
        return await self.publication.prepare_for_claim(
            packet, claim=claim, user=self.user,
            expected_vendor_id=self.expected_vendor_id)

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if user != self.user:
            raise ValueError("api_vendor_worker_user_changed")
        return await self.publication.publish_for_claim(
            claim=claim, captured=captured, receipt=receipt, user=user,
            mark_published=mark_published,
            expected_vendor_id=self.expected_vendor_id)

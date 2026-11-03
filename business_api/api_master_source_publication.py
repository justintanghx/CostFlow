"""One project-master source update using the existing binding and writer.

This is an explicit, bounded master-data publication. It does not claim that
the other business or FLOW sources have been refreshed or initialize finance.
"""

from __future__ import annotations

import asyncio
import re
import uuid

from psycopg.types.json import Json, Jsonb

from costflow.integrations.lark_business_mapping import name_key

from .api_atomic_publication import require_publication_enabled
from .api_entity_bindings import bind_source_entity, entity_values, seal_effective_entity
from .api_leaf_preparation import input_fence
from .api_lark_business_qualifier import ApiLarkBusinessQualifier
from .api_nightly_schedule import _authorize
from .api_paged_publication import _admit_inputs
from .api_source_staging import digest, encoded
from .dependency_scopes import lock_global_scope
from .file_imports import _apply_project_master


PROTOCOL = "api.source.scoped.master.v1"
SOURCE = "project_master"
MAX_PACKET_BYTES = 256 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_LINK = re.compile(r"(?:https?://|(?:www|ftp)\.|(?:mailto|file|lark):)", re.I)
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")


def _sha(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _head(row):
    if row is None:
        return None
    return {"revision": row["revision"], "source_version": row["source_version"],
            "batch_id": str(row["batch_id"])}


def validate_master_packet(packet, *, expected_project_name):
    """Return a canonical single-candidate payload with an exact export shape."""
    if not isinstance(packet, dict) or set(packet) != {
        "protocol", "run_id", "source_id", "scope", "source_version",
        "complete_receipt", "business_receipt", "candidates", "packet_sha256",
    } or packet["protocol"] != PROTOCOL or packet["source_id"] != SOURCE:
        raise ValueError("api_master_packet_shape_invalid")
    if len(encoded(packet)) > MAX_PACKET_BYTES:
        raise ValueError("api_master_packet_byte_bound")
    try:
        uuid.UUID(packet["run_id"])
    except (TypeError, ValueError, AttributeError):
        raise ValueError("api_master_run_id_invalid") from None
    body = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if packet["packet_sha256"] != digest(body):
        raise ValueError("api_master_packet_hash_changed")
    scope = packet["scope"]
    if (not isinstance(scope, dict) or set(scope) != {"kind", "target_name"}
            or scope["kind"] != "approved_project"
            or not isinstance(scope["target_name"], str)
            or not isinstance(expected_project_name, str)
            or name_key(scope["target_name"]) != name_key(expected_project_name)
            or len(scope["target_name"].encode("utf-8")) > 512
            or _LINK.search(scope["target_name"]) or _EMAIL.search(scope["target_name"])):
        raise ValueError("api_master_scope_unapproved")
    if not _sha(packet["source_version"]):
        raise ValueError("api_master_source_version_invalid")
    full, receipt = packet["complete_receipt"], packet["business_receipt"]
    if (not isinstance(full, dict) or set(full) != {
            "kind", "rows", "columns", "candidates", "pages", "semantic_hash",
            "revision_present", "complete"}
            or full["kind"] != "master_sheet" or full["complete"] is not True
            or any(type(full[key]) is not int or full[key] < 1
                   for key in ("rows", "columns", "candidates", "pages"))
            or full["rows"] < 2 or full["candidates"] > full["rows"] - 1
            or not _sha(full["semantic_hash"])
            or type(full["revision_present"]) is not bool):
        raise ValueError("api_master_complete_receipt_invalid")
    rows = packet["candidates"]
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("api_master_candidate_count_invalid")
    candidate = rows[0]
    if (not isinstance(candidate, dict) or set(candidate) != {"identity", "values"}
            or not isinstance(candidate["identity"], list)
            or len(candidate["identity"]) != 5
            or any(not isinstance(part, str) or not _ID.fullmatch(part)
                   for part in candidate["identity"][:4])
            or candidate["identity"][1] != "international"
            or not isinstance(candidate["values"], dict)
            or set(candidate["values"]) != {"project_name", "project_number"}
            or candidate["values"]["project_number"] != ""
            or not isinstance(candidate["values"]["project_name"], str)
            or name_key(candidate["values"]["project_name"]) != name_key(expected_project_name)
            or candidate["identity"][4] != "name:" + name_key(candidate["values"]["project_name"])
            or _LINK.search(candidate["values"]["project_name"])
            or _EMAIL.search(candidate["values"]["project_name"])):
        raise ValueError("api_master_candidate_invalid")
    if (not isinstance(receipt, dict) or set(receipt) != {
            "complete", "pages_expected", "pages_received", "provider_count",
            "received_count", "mapped_count", "mapped_hash", "schema_before",
            "schema_after", "capture_hash"}
            or receipt["complete"] is not True
            or any(type(receipt[key]) is not int for key in (
                "pages_expected", "pages_received", "provider_count",
                "received_count", "mapped_count"))
            or receipt["pages_expected"] != full["pages"]
            or receipt["pages_received"] != full["pages"]
            or receipt["provider_count"] != full["rows"] - 1
            or receipt["received_count"] != full["rows"] - 1
            or receipt["mapped_count"] != 1
            or receipt["mapped_hash"] != digest(rows)
            or any(receipt[key] != packet["source_version"] for key in (
                "schema_before", "schema_after", "capture_hash"))):
        raise ValueError("api_master_business_receipt_invalid")
    return body


class ApiMasterSourcePublication:
    def __init__(self, repository):
        self.repo = repository

    async def _head(self, cur, user, scope_key, *, lock=False):
        await cur.execute(
            "select revision,source_version,batch_id,candidate_hash "
            "from business_api_scoped_source_heads "
            "where org_id=%s and source_id=%s and scope_key=%s" +
            (" for update" if lock else ""), (user.org_id, SOURCE, scope_key))
        return await cur.fetchone()

    async def readback(self, batch_id, *, user, expected_project_name):
        """Verify the committed head, origin and product master row."""
        _authorize(user)
        scope_key = digest(name_key(expected_project_name))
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
                result = batch["result"]
                head = await self._head(cur, user, scope_key)
                if not head or _head(head) != result["source_head"]:
                    raise ValueError("api_master_readback_head_changed")
                candidate = batch["prepared_payload"]["business"][SOURCE][0]
                await cur.execute(
                    "select entity_id,source_origin from business_api_entity_bindings "
                    "where org_id=%s and entity_type=%s and provider_key=%s",
                    (user.org_id, SOURCE, digest(candidate["identity"])))
                binding = await cur.fetchone()
                origin = binding["source_origin"] if binding else None
                if (not binding or origin is None
                        or origin.get("batch_id") != result["source_head"]["batch_id"]
                        or origin.get("source") != SOURCE
                        or origin.get("hash") != digest(candidate)):
                    raise ValueError("api_master_readback_origin_changed")
                await cur.execute(
                    "select project_name,revision,is_deleted from cloud_project_master "
                    "where org_id=%s and project_id=%s",
                    (user.org_id, binding["entity_id"]))
                project = await cur.fetchone()
                if (not project or project["is_deleted"]
                        or project["project_name"] != result["project_name"]
                        or project["revision"] != result["project_revision"]):
                    raise ValueError("api_master_readback_project_changed")
                return {"batch_id": str(batch_id), "source_id": SOURCE,
                        "source_head": _head(head), "project_id": binding["entity_id"],
                        "project_name": project["project_name"],
                        "project_revision": project["revision"],
                        "financial_state": result["financial_state"],
                        "other_sources": "not_updated_this_batch"}

    async def current_head(self, *, user, expected_project_name):
        _authorize(user)
        scope_key = digest(name_key(expected_project_name))
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                return _head(await self._head(cur, user, scope_key))

    async def prepare(self, packet, *, user, expected_project_name,
                      expected_head=None, claim_id=None):
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        body = validate_master_packet(packet, expected_project_name=expected_project_name)
        if expected_head is not None and (not isinstance(expected_head, dict)
                or set(expected_head) != {"revision", "source_version", "batch_id"}):
            raise ValueError("api_master_expected_head_invalid")
        if claim_id is not None:
            try:
                claim_id = str(uuid.UUID(claim_id))
            except (TypeError, ValueError, AttributeError):
                raise ValueError("api_master_claim_id_invalid") from None
        scope_key = digest(name_key(expected_project_name))
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await _admit_inputs(cur, org_id=user.org_id)
                fence = await input_fence(cur)
                head = await self._head(cur, user, scope_key)
                if _head(head) != expected_head:
                    raise ValueError("api_master_source_head_changed")
                payload = {"protocol": PROTOCOL, "source_id": SOURCE,
                           "scope_key": scope_key, "expected_head": expected_head,
                           "claim_id": claim_id,
                           "input_fence": fence, "packet": packet,
                           # Existing published-source replay reads these keys.
                           "mapper": ApiLarkBusinessQualifier.version,
                           "business": {SOURCE: body["candidates"]},
                           "business_receipts": {SOURCE: body["business_receipt"]}}
                if len(encoded(payload)) > MAX_PACKET_BYTES:
                    raise ValueError("api_master_batch_byte_bound")
                batch_id = str(uuid.uuid4())
                await cur.execute(
                    "insert into business_api_atomic_batches"
                    "(batch_id,org_id,user_id,request_hash,prepared_payload) "
                    "values(%s,%s,%s,%s,%s)",
                    (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)))
                return batch_id

    async def prepare_for_claim(self, packet, *, claim, user, expected_project_name):
        """Adapter contract for the optional source-nightly worker."""
        if claim.source_id != SOURCE:
            raise ValueError("api_master_claim_source_changed")
        head = await self.current_head(user=user, expected_project_name=expected_project_name)
        batch_id = await self.prepare(
            packet, user=user, expected_project_name=expected_project_name,
            expected_head=head, claim_id=claim.claim_id)
        async with self.repo._pool.connection() as conn:
            row = await (await conn.execute(
                "select prepared_payload from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id))).fetchone()
        if not row:
            raise ValueError("api_master_prepared_batch_missing")
        return {"source_id": SOURCE, "claim_id": claim.claim_id,
                "batch_id": batch_id, "source_hash": packet["source_version"],
                "base_version": digest(head),
                "dependency_versions": {"input_fence": row["prepared_payload"]["input_fence"]}}

    async def publish_for_claim(self, *, claim, captured, receipt, user,
                                mark_published, expected_project_name):
        """Publish and mark the scheduler slot in the same database transaction."""
        if (not isinstance(captured, dict) or not isinstance(receipt, dict)
                or captured.get("source_id") != SOURCE
                or captured.get("claim_id") != claim.claim_id
                or captured.get("batch_id") != receipt.get("batch_id")):
            raise ValueError("api_master_claim_capture_changed")
        return await self.publish(captured["batch_id"], user=user,
                                  expected_project_name=expected_project_name,
                                  claim=claim, receipt=receipt,
                                  mark_published=mark_published)

    async def publish(self, batch_id, *, user, expected_project_name,
                      claim=None, receipt=None, mark_published=None):
        _authorize(user)
        if (claim is None) != (receipt is None) or (claim is None) != (mark_published is None):
            raise ValueError("api_master_schedule_arguments_incomplete")
        async with self.repo._pool.connection() as conn:
            saved = await (await conn.execute(
                "select state,result from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id))).fetchone()
        if not saved:
            raise ValueError("api_master_batch_not_found")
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
                        if saved["state"] == "published":
                            return saved["result"]
                        payload = saved["prepared_payload"]
                        if (payload.get("protocol") != PROTOCOL
                                or digest(payload) != saved["request_hash"]
                                or payload.get("scope_key") != digest(name_key(expected_project_name))
                                or payload.get("source_id") != SOURCE):
                            raise ValueError("api_master_batch_changed")
                        packet = payload["packet"]
                        body = validate_master_packet(packet, expected_project_name=expected_project_name)
                        if claim is not None:
                            dependency_hash = digest({
                                "base_version": digest(payload["expected_head"]),
                                "dependency_versions": {"input_fence": payload["input_fence"]}})
                            if (payload["claim_id"] != claim.claim_id
                                    or claim.source_id != SOURCE
                                    or receipt.get("source_id") != SOURCE
                                    or receipt.get("claim_id") != claim.claim_id
                                    or receipt.get("batch_id") != str(batch_id)
                                    or receipt.get("source_hash") != packet["source_version"]
                                    or receipt.get("dependency_hash") != dependency_hash):
                                raise ValueError("api_master_schedule_receipt_changed")
                        if payload["business"] != {SOURCE: body["candidates"]}:
                            raise ValueError("api_master_candidate_payload_changed")
                        if payload["business_receipts"] != {SOURCE: body["business_receipt"]}:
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
                                (user.org_id, SOURCE, digest(candidate["identity"])))
                            binding = await cur.fetchone()
                            if not binding:
                                raise ValueError("api_master_source_head_binding_missing")
                            current = await entity_values(cur, SOURCE, binding["entity_id"])
                            if not current or current["is_deleted"]:
                                raise ValueError("api_master_source_head_project_missing")
                            result = {"batch_id": str(batch_id), "source_id": SOURCE,
                                      "scope_key": payload["scope_key"],
                                      "source_head": _head(head), "changed": False,
                                      "project_id": binding["entity_id"],
                                      "project_revision": current["revision"],
                                      "project_name": current["project_name"],
                                      "financial_state": "not_changed",
                                      "other_sources": "not_updated_this_batch"}
                        else:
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
                                cur, kind=SOURCE, identity=candidate["identity"],
                                values=candidate["values"])
                            if different:
                                await cur.execute(
                                    "select aliases from business_api_entity_bindings "
                                    "where org_id='local' and entity_type=%s and entity_id=%s",
                                    (SOURCE, entity_id))
                                row = dict(values)
                                row["_api_name_aliases"] = (await cur.fetchone())["aliases"]
                                await _apply_project_master(cur, [row], bound_ids=(entity_id,))
                            await seal_effective_entity(cur, SOURCE, entity_id, expected=values)
                            current = await entity_values(cur, SOURCE, entity_id)
                            if not current or current["is_deleted"]:
                                raise ValueError("api_master_readback_missing")
                            await cur.execute(
                                "update business_api_entity_bindings set source_origin=%s "
                                "where org_id='local' and entity_type=%s and provider_key=%s",
                                (Jsonb({"batch_id": str(batch_id), "source": SOURCE,
                                        "index": 0, "hash": candidate_hash}),
                                 SOURCE, digest(candidate["identity"])))
                            revision = 1 if head is None else head["revision"] + 1
                            await cur.execute(
                                "insert into business_api_scoped_source_heads"
                                "(org_id,source_id,scope_key,source_version,candidate_hash,batch_id,revision) "
                                "values(%s,%s,%s,%s,%s,%s,%s) "
                                "on conflict(org_id,source_id,scope_key) do update set "
                                "source_version=excluded.source_version,candidate_hash=excluded.candidate_hash,"
                                "batch_id=excluded.batch_id,revision=excluded.revision,updated_at=clock_timestamp()",
                                (user.org_id, SOURCE, payload["scope_key"],
                                 packet["source_version"], candidate_hash, batch_id, revision))
                            result = {"batch_id": str(batch_id), "source_id": SOURCE,
                                      "scope_key": payload["scope_key"],
                                      "source_head": {"revision": revision,
                                                      "source_version": packet["source_version"],
                                                      "batch_id": str(batch_id)},
                                      "project_id": entity_id,
                                      "project_revision": current["revision"],
                                      "project_name": current["project_name"],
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
                    "select state,result from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id))).fetchone()
            if committed and committed["state"] == "published":
                return committed["result"]
            raise


class ProjectMasterSourceWorkerAdapter:
    """Wire an injected read-only capture to the opt-in source worker.

    `fetch_packet` is the approved one-project collector boundary. This class
    does not start a schedule, remote process, or database role by itself.
    """

    def __init__(self, repository, *, user, expected_project_name, fetch_packet):
        self.publication = ApiMasterSourcePublication(repository)
        self.user = user
        self.expected_project_name = expected_project_name
        self.fetch_packet = fetch_packet

    async def collect(self, claim):
        packet = await self.fetch_packet(claim)
        return await self.publication.prepare_for_claim(
            packet, claim=claim, user=self.user,
            expected_project_name=self.expected_project_name)

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if user != self.user:
            raise ValueError("api_master_worker_user_changed")
        return await self.publication.publish_for_claim(
            claim=claim, captured=captured, receipt=receipt, user=user,
            mark_published=mark_published,
            expected_project_name=self.expected_project_name)

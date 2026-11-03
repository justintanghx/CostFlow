"""One complete vendor-directory version, one PostgreSQL publication transaction.

Only the trusted collector may hand a complete capture to the page stager. The
ordinary six-business-source publication and qualification remain untouched.
"""
from __future__ import annotations

import asyncio
import os
import uuid

from psycopg.types.json import Json, Jsonb

from .api_atomic_publication import require_publication_enabled
from .api_entity_bindings import bind_source_entity, entity_values, seal_effective_entity
from .api_leaf_preparation import input_fence
from .api_nightly_schedule import _authorize
from .api_paged_publication import _admit_inputs
from .api_source_staging import digest
from .api_vendor_direct_capture import SOURCE
from .api_vendor_directory_capture import PROTOCOL, validate_directory_capture
from .api_vendor_directory_pages import VendorDirectoryPages
from .api_vendor_source_publication import _head, _verify_claim_binding
from .dependency_scopes import lock_global_scope
from .file_imports import _apply_project_master, _apply_vendor_master

SCOPE_KEY = digest([SOURCE, "complete_directory"])


class ApiVendorDirectoryPublication:
    def __init__(self, repository, *, source=SOURCE, protocol=PROTOCOL,
                 validate=validate_directory_capture, max_members=5000):
        # The existing vendor entry remains the default. The project directory
        # uses the same page/transaction/freshness implementation with its own
        # source and table; neither source can update the other's head.
        if source not in {"vendor_master", "project_master"}:
            raise ValueError("api_directory_source_invalid")
        self.repo = repository
        self.source = source
        self.protocol = protocol
        self.validate = validate
        self.scope_key = digest([source, "complete_directory"])
        self.freshness_table = {
            "vendor_master": "business_api_vendor_directory_freshness",
            "project_master": "business_api_project_directory_freshness",
        }[source]
        self.pages = VendorDirectoryPages(repository._pool, source=source,
                                          validate=validate, max_members=max_members)

    async def _head(self, cur, user, *, lock=False):
        await cur.execute(
            "select revision,source_version,batch_id,candidate_hash "
            "from business_api_scoped_source_heads "
            "where org_id=%s and source_id=%s and scope_key=%s" +
            (" for update" if lock else ""), (user.org_id, self.source, self.scope_key))
        return await cur.fetchone()

    async def current_head(self, *, user):
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                return _head(await self._head(cur, user))

    async def _financial_revision(self, cur):
        await cur.execute(
            "select revision from business_projection_revisions "
            "where projection_key='project_rollup'")
        row = await cur.fetchone()
        return row["revision"] if row else 0

    async def _freshness(self, cur, user):
        head = await self._head(cur, user)
        await cur.execute(
            "select source_batch_id,source_version,source_revision,state,"
            "last_confirmed_financial_revision,ready_financial_revision "
            f"from {self.freshness_table} "
            "where org_id=%s and scope_key=%s", (user.org_id, self.scope_key))
        row = await cur.fetchone()
        if head is None and row is None:
            return {"source_head": None, "financial_state": "not_initialized",
                    "last_confirmed_financial_revision": 0,
                    "ready_financial_revision": None,
                    "displayed_financial_revision": 0,
                    "financial_is_current": False}
        if (not head or not row or row["source_batch_id"] != head["batch_id"]
                or row["source_version"] != head["source_version"]
                or row["source_revision"] != head["revision"]):
            raise ValueError("api_vendor_directory_financial_fence_changed")
        current_revision = await self._financial_revision(cur)
        return {"source_head": _head(head), "financial_state": row["state"],
                "last_confirmed_financial_revision":
                    row["last_confirmed_financial_revision"],
                "ready_financial_revision": row["ready_financial_revision"],
                "displayed_financial_revision": (row["ready_financial_revision"]
                    if row["state"] == "ready" else row["last_confirmed_financial_revision"]),
                "financial_is_current": (row["state"] == "ready"
                    and current_revision > 0
                    and row["ready_financial_revision"] == current_revision)}

    async def financial_status(self, *, user):
        """A read API can show the old output with an explicit stale flag."""
        # Read-model users must see staleness; the schedule/publication admin
        # restriction belongs only on mutation methods.
        if user.org_id != "local" or not user.user_id:
            raise ValueError("api_vendor_directory_read_forbidden")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                return await self._freshness(cur, user)

    async def _recalculate(self, cur, batch_id, user):
        """Reuse the existing impact graph and persisted output job handlers."""
        from .api_atomic_publication import ApiAtomicPublication

        worker = ApiAtomicPublication(self.repo)
        if (self.source == "vendor_master" and os.environ.get(
                "BUSINESS_API_VENDOR_RETAINED_PAYMENT_PROJECTION_ENABLED") == "1"):
            await self._project_retained_payment(cur, user, worker)
        await worker._queue_business(
            cur, str(batch_id), {self.source}, user,
            include_global_dependencies=False)
        await worker._run_jobs(cur, [str(batch_id)])

    async def _project_retained_payment(self, cur, user, worker):
        """Reuse source-bound FLOW jobs inside the existing reconciliation transaction.

        The caller already holds the global publication guard. No capture,
        source receipt/head, amount override, or financial marker is written.
        """
        await cur.execute(
            "select h.*,b.user_id as source_actor,b.state,b.prepared_payload,b.request_hash,b.result,"
            "m.source_batch_id as import_batch,m.revision as manifest_revision,"
            "m.content_hash as manifest_hash,m.row_count as manifest_count "
            "from business_api_payment_source_heads h "
            "join business_api_atomic_batches b on b.batch_id=h.batch_id and b.org_id=h.org_id "
            "join business_source_snapshot_manifests m on m.source_key='payment_lark' "
            "where h.org_id=%s and h.source_id='payment' and b.user_id=%s for update of h",
            (user.org_id, "api-source-nightly:payment"))
        saved = await cur.fetchone()
        payload = (saved or {}).get("prepared_payload") or {}
        result = (saved or {}).get("result") or {}
        if (not saved or saved["source_actor"] != "api-source-nightly:payment"
                or saved["state"] != "published"
                or payload.get("protocol") != "api.source.scoped.payment.v1"
                or payload.get("source_only") is not True
                or digest(payload) != saved["request_hash"]
                or result.get("source_id") != "payment"
                or str(result.get("batch_id")) != str(saved["batch_id"])
                or result.get("source_version") != saved["source_version"]
                or result.get("dependency_hash") != saved["dependency_hash"]
                or result.get("source_content_hash") != saved["source_content_hash"]
                or saved["source_content_hash"] != saved["manifest_hash"]
                or result.get("source_revision") != saved["source_revision"]
                or saved["source_revision"] != saved["manifest_revision"]
                or result.get("source_rows") != saved["manifest_count"]
                or result.get("financial_state") != "not_ready"
                or result.get("financial_revision") != saved["financial_revision"]
                or not saved["import_batch"]):
            raise ValueError("api_vendor_retained_payment_unready")
        run_id = (payload.get("run") or {}).get("run_id")
        if not run_id:
            raise ValueError("api_vendor_retained_payment_unready")
        await cur.execute(
            "select imported.source_batch_id from source_import_batches imported "
            "join business_mutations audit on audit.operation_id=%s "
            "and audit.entity_type='source_rows' and audit.entity_id='payment_lark' "
            "and audit.user_id=%s and audit.payload->'response'->>'source_batch_id'="
            "imported.source_batch_id where imported.source_key='payment_lark' "
            "and imported.raw_json->>'run_id'=%s limit 2",
            ("api:" + str(run_id), saved["source_actor"], str(run_id)))
        imports = await cur.fetchall()
        if (len(imports) != 1
                or imports[0]["source_batch_id"] != saved["import_batch"]):
            raise ValueError("api_vendor_retained_payment_unready")
        await cur.execute(
            "select count(*) as total,count(*) filter(where lower(btrim(status))='rejected') as rejected "
            "from source_transactions where org_id=%s and source_key='payment_lark' "
            "and coalesce(is_deleted,0)=0", (user.org_id,))
        counts = await cur.fetchone()
        if (counts["total"] != saved["manifest_count"]
                or counts["rejected"] != result.get("rejected_rows")):
            raise ValueError("api_vendor_retained_payment_unready")
        output_sql = ("select output_revision,leaf_rows from business_flow_projection_outputs "
                      "where source_key='payment_lark' and source_batch_id=%s "
                      "order by output_revision desc limit 1")
        await cur.execute(output_sql, (saved["import_batch"],))
        output = await cur.fetchone()
        if output:
            if (type(output["output_revision"]) is not int or output["output_revision"] <= 0
                    or type(output["leaf_rows"]) is not int or output["leaf_rows"] < 0):
                raise ValueError("api_vendor_retained_payment_output_missing")
            return output
        operation = str(uuid.uuid5(uuid.NAMESPACE_URL, digest([
            "retained_payment_flow", user.org_id, str(saved["batch_id"]),
            saved["import_batch"], saved["source_revision"], saved["source_content_hash"]])))
        await cur.execute("select exists(select 1 from business_mutations where audit_id=%s) as exists",
                          (operation,))
        if (await cur.fetchone())["exists"]:
            raise ValueError("api_vendor_retained_payment_outcome_unknown")
        await worker._queue_business(
            cur, operation, {"source_rows"}, user, include_global_dependencies=False,
            flow_only=True, source_binding=("payment_lark", saved["import_batch"]))
        await worker._run_jobs(cur, [operation])
        await cur.execute(output_sql, (saved["import_batch"],))
        output = await cur.fetchone()
        if (not output or output["output_revision"] <= 0
                or type(output["leaf_rows"]) is not int or output["leaf_rows"] < 0):
            raise ValueError("api_vendor_retained_payment_output_missing")
        return output

    async def reconcile_financial(self, batch_id, *, user):
        """Install recalculated outputs and the ready marker in one transaction.

        A failed handler rolls back this transaction only. The source head and
        last confirmed financial output remain committed and readable.
        """
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        async with asyncio.timeout(600):
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("set local lock_timeout='5s'")
                    await cur.execute("set local statement_timeout='540s'")
                    await _admit_inputs(cur, org_id=user.org_id)
                    await lock_global_scope(cur, org_id=user.org_id)
                    head = await self._head(cur, user, lock=True)
                    await cur.execute(
                        "select source_batch_id,source_version,source_revision,state,"
                        "last_confirmed_financial_revision,ready_financial_revision "
                        f"from {self.freshness_table} "
                        "where org_id=%s and scope_key=%s for update",
                        (user.org_id, self.scope_key))
                    freshness = await cur.fetchone()
                    if (not head or not freshness
                            or str(head["batch_id"]) != str(batch_id)
                            or freshness["source_batch_id"] != head["batch_id"]
                            or freshness["source_version"] != head["source_version"]
                            or freshness["source_revision"] != head["revision"]):
                        raise ValueError("api_vendor_directory_recalculation_source_changed")
                    current_revision = await self._financial_revision(cur)
                    if (freshness["state"] == "ready" and current_revision > 0
                            and freshness["ready_financial_revision"] == current_revision):
                        return await self._freshness(cur, user)
                    operation_id = batch_id
                    if freshness["state"] == "ready":
                        # The source batch already owns a completed mutation.
                        # A new input revision needs its own bounded job graph;
                        # retries after rollback use the same operation identity.
                        operation_id = uuid.uuid5(uuid.NAMESPACE_URL, digest([
                            "directory_financial_reconciliation", user.org_id,
                            self.source, self.scope_key, str(batch_id),
                            head["revision"], current_revision]))
                    await cur.execute(
                        "select coalesce(max(output_revision),0) as revision "
                        "from business_project_rollup_outputs")
                    before = max((await cur.fetchone())["revision"], current_revision)
                    await self._recalculate(cur, operation_id, user)
                    await cur.execute(
                        "select revision from business_projection_revisions "
                        "where projection_key='project_rollup'")
                    revision = await cur.fetchone()
                    if (not revision or revision["revision"] <= before):
                        raise ValueError("api_vendor_directory_recalculation_not_published")
                    await cur.execute(
                        "select exists(select 1 from business_project_rollup_outputs "
                        "where output_revision=%s) as present", (revision["revision"],))
                    if not (await cur.fetchone())["present"]:
                        raise ValueError("api_vendor_directory_recalculation_output_missing")
                    await cur.execute(
                        f"update {self.freshness_table} "
                        "set state='ready',ready_financial_revision=%s,"
                        "last_confirmed_financial_revision=%s,updated_at=clock_timestamp() "
                        "where org_id=%s and scope_key=%s and source_batch_id=%s",
                        (revision["revision"], revision["revision"],
                         user.org_id, self.scope_key, batch_id))
                    if cur.rowcount != 1:
                        raise ValueError("api_vendor_directory_recalculation_source_changed")
                    return await self._freshness(cur, user)

    async def resume_pending_financial(self, *, user):
        """Recover a pending calculation from durable state after restart."""
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            row = await (await conn.execute(
                "select source_batch_id,state from "
                f"{self.freshness_table} "
                "where org_id=%s and scope_key=%s",
                (user.org_id, self.scope_key))).fetchone()
        if not row:
            raise ValueError(f"api_{self.source.split('_')[0]}_directory_source_not_initialized")
        if row["state"] == "ready":
            # Project and Vendor share the rollup revision. Automatically
            # rebuilding ready markers would make them invalidate each other.
            return await self.financial_status(user=user)
        return await self.reconcile_financial(row["source_batch_id"], user=user)

    async def stage(self, packet, *, user, owner_claim, page_rows=250):
        self.validate(packet)
        return await self.pages.stage(packet, user=user, owner_claim=owner_claim,
                                      page_rows=page_rows)

    async def prepare(self, packet, staged, *, user, expected_head=None, claim_id=None):
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        info = self.validate(packet)
        if expected_head is not None and (not isinstance(expected_head, dict)
                or set(expected_head) != {"revision", "source_version", "batch_id"}):
            raise ValueError("api_vendor_directory_head_invalid")
        if claim_id is not None:
            try:
                claim_id = str(uuid.UUID(str(claim_id)))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("api_vendor_directory_claim_invalid") from None
        if (not isinstance(staged, dict)
                or not isinstance(staged.get("set_id"), str)
                or not isinstance(staged.get("content_root"), str)
                or not isinstance(staged.get("owner_claim"), str)):
            raise ValueError("api_vendor_directory_stage_invalid")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await _admit_inputs(cur, org_id=user.org_id)
                fence = await input_fence(cur)
                head = await self._head(cur, user)
                if _head(head) != expected_head:
                    raise ValueError("api_vendor_directory_head_changed")
                manifest, rows = await self.pages.verified(
                    cur, staged["set_id"], staged["content_root"], user=user)
                await cur.execute(
                    "select owner_claim from business_api_business_candidate_sets "
                    "where set_id=%s and org_id=%s", (staged["set_id"], user.org_id))
                owner = await cur.fetchone()
                if (manifest["source_version"] != info["source_version"]
                        or manifest["capture_hash"] != packet["packet_sha256"]
                        or manifest["mapped_hash"] != info["mapped_hash"]
                        or manifest["member_hash"] != info["member_hash"]
                        or rows != packet["candidates"]
                        or not owner or owner["owner_claim"] != staged["owner_claim"]):
                    raise ValueError("api_vendor_directory_stage_changed")
                payload = {"protocol": self.protocol, "source_id": self.source,
                           "scope_key": self.scope_key, "set_id": staged["set_id"],
                           "content_root": staged["content_root"],
                           "source_version": info["source_version"],
                           "mapped_hash": info["mapped_hash"],
                           "member_hash": info["member_hash"],
                           "member_count": info["member_count"],
                           "capture_run_id": packet["run_id"],
                           "expected_head": expected_head, "claim_id": claim_id,
                           "input_fence": fence}
                batch_id = str(uuid.uuid4())
                await cur.execute(
                    "insert into business_api_atomic_batches"
                    "(batch_id,org_id,user_id,request_hash,prepared_payload) "
                    "values(%s,%s,%s,%s,%s)",
                    (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)))
                return batch_id

    async def prepare_for_claim(self, packet, staged, *, claim, user):
        if claim.source_id != self.source:
            raise ValueError("api_vendor_directory_claim_source_changed")
        if staged.get("owner_claim") != str(claim.claim_id):
            raise ValueError("api_vendor_directory_claim_pages_changed")
        head = await self.current_head(user=user)
        batch_id = await self.prepare(packet, staged, user=user,
                                      expected_head=head, claim_id=claim.claim_id)
        async with self.repo._pool.connection() as conn:
            row = await (await conn.execute(
                "select prepared_payload from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id))).fetchone()
        payload = row["prepared_payload"]
        return {"source_id": self.source, "claim_id": claim.claim_id,
                "batch_id": batch_id, "source_hash": payload["source_version"],
                "base_version": digest(head),
                "dependency_versions": {"input_fence": payload["input_fence"]}}

    async def publish_for_claim(self, *, claim, captured, receipt, user, mark_published):
        if (not isinstance(captured, dict) or not isinstance(receipt, dict)
                or captured.get("source_id") != self.source
                or captured.get("claim_id") != claim.claim_id
                or captured.get("batch_id") != receipt.get("batch_id")):
            raise ValueError("api_vendor_directory_claim_capture_changed")
        return await self.publish(captured["batch_id"], user=user, claim=claim,
                                  receipt=receipt, mark_published=mark_published)

    async def publish(self, batch_id, *, user, claim=None, receipt=None,
                      mark_published=None):
        _authorize(user)
        if (claim is None) != (receipt is None) or (claim is None) != (mark_published is None):
            raise ValueError("api_vendor_directory_schedule_arguments_incomplete")
        async with self.repo._pool.connection() as conn:
            saved = await (await conn.execute(
                "select state,result,prepared_payload,request_hash "
                "from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id))).fetchone()
        if not saved:
            raise ValueError("api_vendor_directory_batch_missing")
        payload = self._payload(saved, claim)
        if saved["state"] == "published":
            return saved["result"]
        require_publication_enabled(allow_deferred=True)
        try:
            async with asyncio.timeout(300):
                async with self.repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("set local lock_timeout='5s'")
                        await cur.execute("set local statement_timeout='240s'")
                        await _admit_inputs(cur, org_id=user.org_id)
                        await cur.execute(
                            "select * from business_api_atomic_batches "
                            "where batch_id=%s and org_id=%s and user_id=%s for update",
                            (batch_id, user.org_id, user.user_id))
                        saved = await cur.fetchone()
                        if not saved:
                            raise ValueError("api_vendor_directory_batch_missing")
                        payload = self._payload(saved, claim)
                        if saved["state"] == "published":
                            return saved["result"]
                        if claim is not None:
                            dep_hash = digest({"base_version": digest(payload["expected_head"]),
                                               "dependency_versions": {"input_fence": payload["input_fence"]}})
                            if (claim.source_id != self.source or receipt.get("source_id") != self.source
                                    or receipt.get("claim_id") != claim.claim_id
                                    or receipt.get("batch_id") != str(batch_id)
                                    or receipt.get("source_hash") != payload["source_version"]
                                    or receipt.get("dependency_hash") != dep_hash):
                                raise ValueError("api_vendor_directory_schedule_receipt_changed")
                        if await input_fence(cur) != payload["input_fence"]:
                            raise ValueError("api_vendor_directory_input_fence_changed")
                        await lock_global_scope(cur, org_id=user.org_id)
                        head = await self._head(cur, user, lock=True)
                        if _head(head) != payload["expected_head"]:
                            raise ValueError("api_vendor_directory_head_changed")
                        manifest, rows = await self.pages.verified(
                            cur, payload["set_id"], payload["content_root"], user=user)
                        if (manifest["source_version"] != payload["source_version"]
                                or manifest["mapped_hash"] != payload["mapped_hash"]
                                or manifest["member_hash"] != payload["member_hash"]
                                or len(rows) != payload["member_count"]):
                            raise ValueError("api_vendor_directory_manifest_changed")
                        if head and head["source_version"] == payload["source_version"]:
                            if head["candidate_hash"] != payload["mapped_hash"]:
                                raise ValueError("api_vendor_directory_version_conflict")
                            await self._validate_unchanged(cur, user, head, rows)
                            result = {"batch_id": str(batch_id), "source_id": self.source,
                                      "source_head": _head(head), "changed": False,
                                      "member_count": len(rows),
                                      "member_hash": payload["member_hash"],
                                      "financial_state": "not_changed"}
                        else:
                            result = await self._apply(cur, user, batch_id, payload,
                                                       head, rows)
                        await cur.execute(
                            "update business_api_atomic_batches set state='published',result=%s "
                            "where batch_id=%s", (Jsonb(result), batch_id))
                        if mark_published is not None:
                            await mark_published(cur, claim, user=user, receipt=receipt)
                        return result
        except Exception:
            # A lost COMMIT acknowledgement must resolve only this exact batch.
            async with self.repo._pool.connection() as conn:
                committed = await (await conn.execute(
                    "select state,result,prepared_payload,request_hash "
                    "from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id))).fetchone()
            if committed and committed["state"] == "published":
                self._payload(committed, claim)
                return committed["result"]
            raise

    def _payload(self, saved, claim, *, verify_claim=True):
        payload = saved["prepared_payload"]
        if (not isinstance(payload, dict) or payload.get("protocol") != self.protocol
                or payload.get("source_id") != self.source
                or payload.get("scope_key") != self.scope_key
                or digest(payload) != saved["request_hash"]):
            raise ValueError("api_vendor_directory_batch_changed")
        if verify_claim:
            _verify_claim_binding(payload, claim)
        return payload

    async def _apply(self, cur, user, batch_id, payload, head, rows):
        if head:
            await cur.execute(
                "select exists(select 1 from business_api_atomic_batches "
                "where org_id=%s and state='published' "
                "and prepared_payload->>'protocol'=%s "
                "and prepared_payload->>'scope_key'=%s "
                "and prepared_payload->>'source_version'=%s) as seen",
                (user.org_id, self.protocol, self.scope_key, payload["source_version"]))
            if (await cur.fetchone())["seen"]:
                raise ValueError("api_vendor_directory_old_version_replay")
        # A source update may finish while calculation is unavailable. Pin the
        # last confirmed output and expose it as stale until a later, separate
        # recalculation transaction successfully installs a new revision.
        await cur.execute(
            "select last_confirmed_financial_revision from "
            f"{self.freshness_table} "
            "where org_id=%s and scope_key=%s for update",
            (user.org_id, self.scope_key))
        prior_freshness = await cur.fetchone()
        if prior_freshness:
            last_confirmed = prior_freshness["last_confirmed_financial_revision"]
        else:
            await cur.execute(
                "select coalesce(max(output_revision),0) as revision "
                "from business_project_rollup_outputs")
            last_confirmed = (await cur.fetchone())["revision"]
        financial_state = "pending" if last_confirmed else "not_initialized"
        await cur.execute(
            "select provider_key from business_api_entity_bindings "
            "where org_id=%s and entity_type=%s and source_active "
            "and source_origin->>'directory_scope'=%s",
            (user.org_id, self.source, self.scope_key))
        previous = {item["provider_key"] for item in await cur.fetchall()}
        new_keys = {digest(row["identity"]) for row in rows}
        missing = sorted(previous - new_keys)
        if self.source == "project_master" and missing and new_keys - previous:
            # A name-only sheet cannot prove whether removed/added names are
            # a rename or different projects. Keep the prior directory intact
            # until stable provider identity or an explicit binding resolves it.
            raise ValueError("api_project_directory_identity_review_required")
        writes, bound_ids, bindings = [], [], []
        for index, candidate in enumerate(rows):
            entity_id, values, different = await bind_source_entity(
                cur, kind=self.source, identity=candidate["identity"],
                values=candidate["values"])
            if different:
                if self.source == "project_master":
                    await cur.execute(
                        "select aliases from business_api_entity_bindings "
                        "where org_id=%s and entity_type=%s and entity_id=%s",
                        (user.org_id, self.source, entity_id))
                    row = dict(values)
                    row["_api_name_aliases"] = (await cur.fetchone())["aliases"]
                else:
                    row = dict(values) | {"vendor_id": entity_id}
                writes.append(row)
                bound_ids.append(entity_id)
            bindings.append((index, candidate, entity_id, values))
        if writes:
            await self._apply_members(cur, writes, bound_ids=tuple(bound_ids))
        elif self.source == "project_master":
            # A directory may already exist from the scoped source path while
            # older flow rows still carry unresolved provisional names.
            from .provisional_projects import refresh_project_name_ownership

            await refresh_project_name_ownership(cur)
        changed_ids = set(bound_ids)
        for index, candidate, entity_id, values in bindings:
            if self.source == "vendor_master":
                # A human name override can leave all effective fields unchanged.
                # Merge aliases for the exact binding without rewriting those
                # fields, manual ownership, raw input or downstream attribution.
                await cur.execute(
                    "update cloud_vendor_master v set recognition_aliases=("
                    "select jsonb_agg(distinct value order by value) from "
                    "jsonb_array_elements_text(coalesce(v.recognition_aliases,"
                    "'[]'::jsonb) || b.aliases)),revision=v.revision+1,"
                    "updated_at=clock_timestamp() from business_api_entity_bindings b "
                    "where b.org_id=%s and b.entity_type='vendor_master' "
                    "and b.provider_key=%s and b.entity_id=v.vendor_id "
                    "and v.org_id=b.org_id and coalesce(v.is_deleted,0)=0 "
                    "and not (coalesce(v.recognition_aliases,'[]'::jsonb) @> b.aliases) "
                    "returning v.revision",
                    (user.org_id, digest(candidate["identity"])))
                alias_change = await cur.fetchone()
                if alias_change:
                    changed_ids.add(entity_id)
                    await cur.execute(
                        "insert into business_revisions(entity_key,revision,entity_type,"
                        "entity_id,revision_scope,updated_at) "
                        "values(%s,%s,'vendor_master',%s,'row',now()) "
                        "on conflict(entity_key) do update set revision=excluded.revision,"
                        "entity_type=excluded.entity_type,entity_id=excluded.entity_id,"
                        "revision_scope=excluded.revision_scope,updated_at=excluded.updated_at",
                        ("vendor_master:" + entity_id, alias_change["revision"], entity_id))
            await seal_effective_entity(cur, self.source, entity_id, expected=values)
            await cur.execute(
                "update business_api_entity_bindings set source_origin=%s::jsonb || "
                "case when source_origin ? 'identity_upgrade' then "
                "jsonb_build_object('identity_upgrade',source_origin->'identity_upgrade') "
                "else '{}'::jsonb end "
                "where org_id=%s and entity_type=%s and provider_key=%s",
                (Jsonb({"batch_id": str(batch_id), "source": self.source,
                        "directory_scope": self.scope_key, "index": index,
                        "hash": digest(candidate)}),
                 user.org_id, self.source, digest(candidate["identity"])))
        revision = 1 if head is None else head["revision"] + 1
        await cur.execute(
            "insert into business_api_scoped_source_heads"
            "(org_id,source_id,scope_key,source_version,candidate_hash,batch_id,revision) "
            "values(%s,%s,%s,%s,%s,%s,%s) "
            "on conflict(org_id,source_id,scope_key) do update set "
            "source_version=excluded.source_version,candidate_hash=excluded.candidate_hash,"
            "batch_id=excluded.batch_id,revision=excluded.revision,updated_at=clock_timestamp()",
            (user.org_id, self.source, self.scope_key, payload["source_version"],
             payload["mapped_hash"], batch_id, revision))
        await cur.execute(
            f"insert into {self.freshness_table}"
            "(org_id,scope_key,source_batch_id,source_version,source_revision,"
            "state,last_confirmed_financial_revision,ready_financial_revision) "
            "values(%s,%s,%s,%s,%s,%s,%s,null) "
            "on conflict(org_id,scope_key) do update set "
            "source_batch_id=excluded.source_batch_id,"
            "source_version=excluded.source_version,"
            "source_revision=excluded.source_revision,state=excluded.state,"
            "last_confirmed_financial_revision=excluded.last_confirmed_financial_revision,"
            "ready_financial_revision=null,updated_at=clock_timestamp()",
            (user.org_id, self.scope_key, batch_id, payload["source_version"],
             revision, financial_state, last_confirmed))
        return {"batch_id": str(batch_id), "source_id": self.source,
                "source_head": {"revision": revision,
                                "source_version": payload["source_version"],
                                "batch_id": str(batch_id)},
                "changed": bool(changed_ids or missing), "written_members": len(changed_ids),
                "member_count": len(rows), "member_hash": payload["member_hash"],
                # Missing source members are retained; this durable diagnostic
                # marks absence without deleting human-owned business data.
                "retained_missing_member_keys": missing,
                "retained_missing_count": len(missing),
                "financial_state": financial_state,
                "last_confirmed_financial_revision": last_confirmed,
                "other_sources": "not_updated_this_batch"}

    async def _apply_members(self, cur, rows, *, bound_ids):
        if self.source == "project_master":
            from .provisional_projects import refresh_project_name_ownership

            count = await _apply_project_master(cur, rows, bound_ids=bound_ids)
            # Source rows remain intact; resolve their provisional name
            # reservations against the new standard directory rows in
            # the same source transaction, before financial recalculation.
            await refresh_project_name_ownership(cur)
            return count
        return await _apply_vendor_master(cur, rows, bound_ids=bound_ids)

    async def readback(self, batch_id, *, user):
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select state,result,prepared_payload,request_hash "
                    "from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id))
                saved = await cur.fetchone()
                if not saved or saved["state"] != "published":
                    raise ValueError("api_vendor_directory_readback_batch_missing")
                payload = self._payload(saved, None, verify_claim=False)
                head = await self._head(cur, user)
                result = saved["result"]
                if not head or _head(head) != result["source_head"]:
                    raise ValueError("api_vendor_directory_readback_head_changed")
                manifest, rows = await self.pages.verified(
                    cur, payload["set_id"], payload["content_root"], user=user)
                if (manifest["member_hash"] != result["member_hash"]
                        or len(rows) != result["member_count"]):
                    raise ValueError("api_vendor_directory_readback_members_changed")
                for index, row in enumerate(rows):
                    await cur.execute(
                        "select entity_id,source_origin,aliases from business_api_entity_bindings "
                        "where org_id=%s and entity_type=%s and provider_key=%s",
                        (user.org_id, self.source, digest(row["identity"])))
                    bound = await cur.fetchone()
                    if (not bound or bound["source_origin"].get("batch_id") !=
                            result["source_head"]["batch_id"]
                            or bound["source_origin"].get("index") != index
                            or bound["source_origin"].get("hash") != digest(row)):
                        raise ValueError("api_vendor_directory_readback_origin_changed")
                    current = await entity_values(cur, self.source, bound["entity_id"])
                    if not current or current["is_deleted"]:
                        raise ValueError("api_vendor_directory_readback_member_missing")
                    if self.source == "vendor_master":
                        await cur.execute(
                            "select coalesce(recognition_aliases,'[]'::jsonb) @> %s::jsonb "
                            "as aliases_retained from cloud_vendor_master "
                            "where org_id=%s and vendor_id=%s",
                            (Jsonb(bound["aliases"]), user.org_id, bound["entity_id"]))
                        aliases = await cur.fetchone()
                        if not aliases or not aliases["aliases_retained"]:
                            raise ValueError("api_vendor_directory_readback_aliases_changed")
                financial = await self._freshness(cur, user)
                extra = await self._readback_metadata(cur, user, saved, rows)
                return {"batch_id": str(batch_id), "source_head": _head(head),
                        "member_count": len(rows), "member_hash": manifest["member_hash"],
                        "retained_missing_count": result.get("retained_missing_count", 0),
                        **extra,
                        **{key: financial[key] for key in (
                            "financial_state", "last_confirmed_financial_revision",
                            "ready_financial_revision", "displayed_financial_revision",
                            "financial_is_current")}}


    async def _validate_unchanged(self, cur, user, head, rows):
        return None

    async def _readback_metadata(self, cur, user, saved, rows):
        return {}


class VendorDirectoryWorkerAdapter:
    """Optional default-off worker boundary with an injected trusted capture."""

    def __init__(self, repository, *, user, fetch_packet):
        self.publication = ApiVendorDirectoryPublication(repository)
        self.user = user
        self.fetch_packet = fetch_packet

    async def collect(self, claim):
        if claim.source_id != SOURCE:
            raise ValueError("api_vendor_directory_claim_source_changed")
        packet = await self.fetch_packet(claim)
        staged = await self.publication.stage(
            packet, user=self.user, owner_claim=str(claim.claim_id))
        return await self.publication.prepare_for_claim(
            packet, staged, claim=claim, user=self.user)

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if user != self.user:
            raise ValueError("api_vendor_directory_worker_user_changed")
        return await self.publication.publish_for_claim(
            claim=claim, captured=captured, receipt=receipt, user=user,
            mark_published=mark_published)

    async def reconcile_pending(self):
        """May run on a later worker tick; never replays the Lark capture."""
        return await self.publication.resume_pending_financial(user=self.user)

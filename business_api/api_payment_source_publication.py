"""Bounded Payment-only publication over retained, already-published inputs.

The existing source delta writer and compute handlers own reconciliation,
manual overrides and financial arithmetic. This class only binds one complete
Payment capture to a published baseline, then runs those writers and the
source-nightly receipt inside a single database transaction.
"""

from __future__ import annotations

import asyncio
import re
import uuid

from psycopg.types.json import Json, Jsonb

from .api_atomic_publication import (
    ApiAtomicPublication,
    require_publication_enabled,
)
from .api_leaf_preparation import authority_hash, authority_rows, input_fence, prepare_leaves
from .api_nightly_schedule import _authorize
from .api_paged_publication import ApiPagedPublication, _admit_inputs
from .api_paged_sources import install_source
from .api_source_staging import ApiSourceStaging, digest, encoded
from .api_source_nightly_worker import SourceQualificationError, SourceRetryableError
from .dependency_scopes import lock_global_scope

PROTOCOL = "api.source.scoped.payment.v1"
SOURCE = "payment"
KEY = "payment_lark"
MAX_PAYLOAD_BYTES = 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")


def _sha(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _head(row):
    if row is None:
        return None
    return {"revision": row["revision"], "source_version": row["source_version"],
            "batch_id": str(row["batch_id"]),
            "dependency_hash": row["dependency_hash"]}


class ApiPaymentSourcePublication:
    def __init__(self, repository):
        self.repo = repository

    async def _head(self, cur, user, *, lock=False):
        await cur.execute(
            "select revision,source_version,batch_id,dependency_hash,"
            "source_content_hash,source_revision,financial_revision "
            "from business_api_payment_source_heads where org_id=%s and source_id=%s"
            + (" for update" if lock else ""), (user.org_id, SOURCE),
        )
        return await cur.fetchone()

    async def _source_only_dependencies(self, cur, user):
        """Pin source authority without claiming a current financial result."""
        authority = await authority_rows(cur)
        if not authority["projects"] or not authority["codes"]:
            raise SourceQualificationError("api_payment_source_authority_unready")
        await cur.execute(
            "select revision,content_hash,row_count,source_batch_id from "
            "business_source_snapshot_manifests where source_key='speed_lark'",
        )
        speed = await cur.fetchone()
        if (not speed or type(speed["revision"]) is not int
                or speed["revision"] < 1 or not _sha(speed["content_hash"])
                or not speed["source_batch_id"]):
            raise SourceQualificationError("api_payment_speed_source_unready")
        return {"product_authority": authority_hash(authority),
                "speed_revision": str(speed["revision"]),
                "speed_hash": speed["content_hash"],
                "speed_batch_id": speed["source_batch_id"],
                "financial_state": "not_ready"}

    async def _dependencies(self, cur, user):
        """Pin current published product authority and retained Speed version.

        The product authority/fence reflects already-published master, budget
        and contract inputs; it never asks the collector to reread those roles.
        An uninitialized financial head or unfinished compute work is not a
        usable dependency version.
        """
        await cur.execute(
            "select revision from business_projection_revisions "
            "where projection_key='project_rollup'",
        )
        financial = await cur.fetchone()
        if not financial or type(financial["revision"]) is not int or financial["revision"] < 1:
            raise SourceQualificationError("api_payment_dependency_unready")
        await cur.execute(
            "select created_at from business_project_rollup_outputs "
            "where output_revision=%s", (financial["revision"],),
        )
        rollup = await cur.fetchone()
        if not rollup or rollup["created_at"] is None:
            raise SourceQualificationError("api_payment_dependency_unready")
        await cur.execute(
            "select exists(select 1 from business_compute_jobs where status in "
            "('queued','running','failed') and created_at > "
            "(select max(created_at) from business_project_rollup_outputs) "
            "and job_type in "
            "('rebuild_project_resolution','rebuild_vendor_resolution',"
            "'recalculate_contract_rollups','recalculate_project_rollups')) as pending",
        )
        if (await cur.fetchone())["pending"]:
            raise SourceQualificationError("api_payment_dependency_unready")
        authority = await authority_rows(cur)
        if not authority["projects"] or not authority["codes"]:
            raise SourceQualificationError("api_payment_dependency_unready")
        await cur.execute(
            "select revision,content_hash,row_count,source_batch_id "
            "from business_source_snapshot_manifests "
            "where source_key='speed_lark'",
        )
        speed = await cur.fetchone()
        if (not speed or type(speed["revision"]) is not int or speed["revision"] < 1
                or type(speed["row_count"]) is not int or speed["row_count"] < 1
                or not _sha(speed["content_hash"])
                or not speed["source_batch_id"]):
            raise SourceQualificationError("api_payment_dependency_unready")
        # A Speed source receipt alone does not mean its flow and financial
        # outputs were rebuilt. Bind to the exact current source batch, then
        # require the current rollup to postdate every published flow output.
        await cur.execute(
            "select output_revision,created_at from business_flow_projection_outputs "
            "where source_key='speed_lark' and source_batch_id=%s "
            "order by output_revision desc limit 1", (speed["source_batch_id"],),
        )
        speed_flow = await cur.fetchone()
        await cur.execute(
            "select output_revision,created_at from business_flow_projection_outputs "
            "order by output_revision desc limit 1",
        )
        latest_flow = await cur.fetchone()
        if (not speed_flow or not latest_flow
                or speed_flow["created_at"] is None
                or latest_flow["created_at"] is None
                or rollup["created_at"] < speed_flow["created_at"]
                or rollup["created_at"] < latest_flow["created_at"]):
            raise SourceQualificationError("api_payment_dependency_unready")
        # A directory source can advance after an old financial rollup. Its
        # published head and readiness marker must refer to the same version.
        await cur.execute(
            "select f.ready_financial_revision from business_api_project_directory_freshness f "
            "join business_api_scoped_source_heads h on h.org_id=f.org_id "
            "and h.scope_key=f.scope_key and h.source_id='project_master' "
            "and h.batch_id=f.source_batch_id and h.revision=f.source_revision "
            "where f.org_id=%s and f.state='ready' "
            "and f.ready_financial_revision=%s",
            (user.org_id, financial["revision"]),
        )
        project_ready = await cur.fetchone()
        if not project_ready:
            raise SourceQualificationError("api_payment_dependency_unready")
        return {"product_authority": authority_hash(authority),
                "financial_revision": str(financial["revision"]),
                "speed_revision": str(speed["revision"]),
                "speed_hash": speed["content_hash"],
                "speed_batch_id": speed["source_batch_id"],
                "speed_flow_revision": str(speed_flow["output_revision"])}

    async def prepare_for_claim(self, capture, *, claim, user, source_only=False):
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        if (claim.source_id != SOURCE or not isinstance(capture, dict)
                or not isinstance(capture.get("run"), dict)
                or capture["run"].get("source_key") != KEY
                or not _sha(capture.get("source_hash"))):
            raise ValueError("api_payment_capture_invalid")
        run = capture["run"]
        stage = ApiSourceStaging(self.repo)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                row, _ = await stage._load(
                    cur, run, user=user, session_id=run["session_id"], active=True)
                if (row["state"] != "captured"
                        or set(row["manifest"]) != {SOURCE}
                        or row["manifest"][SOURCE]["semantic_hash"] != capture["source_hash"]
                        or row["normalized_manifest"].get("content_hash") != run["mapped_hash"]):
                    raise ValueError("api_payment_capture_changed")
                authority = await authority_rows(cur)
        # The retained paged preparation keeps full Payment row bodies in the
        # capture tables. The old SourceDeltaCommitRequest has an 8 MiB total
        # limit and is not suitable for an unfiltered 5,136-row source.
        try:
            if run["mapped_count"] == 0:
                raise SourceQualificationError("api_payment_source_empty")
            candidate = await prepare_leaves(
                stage, run, user=user, session_id=run["session_id"],
                authority=authority,
            )
            if candidate["sources"] != run["mapped_count"]:
                raise ValueError("api_payment_prepared_rows_changed")
            run = {**run, "candidate": candidate}
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await _admit_inputs(cur, org_id=user.org_id)
                    fence = await input_fence(cur)
                    dependencies = await (
                        self._source_only_dependencies(cur, user) if source_only
                        else self._dependencies(cur, user))
                    if candidate["input_fence"] != fence:
                        raise SourceRetryableError("inputs_changed")
                    if candidate["authority_hash"] != dependencies["product_authority"]:
                        raise SourceRetryableError("inputs_changed")
                    head = _head(await self._head(cur, user))
                    payload = {"protocol": PROTOCOL, "source_id": SOURCE,
                               "claim_id": claim.claim_id, "run": run,
                               "source_only": bool(source_only),
                               "source_version": capture["source_hash"],
                               "expected_head": head, "input_fence": fence,
                               "dependency_versions": dependencies}
                    if len(encoded(payload)) > MAX_PAYLOAD_BYTES:
                        raise ValueError("api_payment_batch_byte_bound")
                    batch_id = str(uuid.uuid4())
                    await cur.execute(
                        "insert into business_api_atomic_batches"
                        "(batch_id,org_id,user_id,request_hash,prepared_payload) "
                        "values(%s,%s,%s,%s,%s)",
                        (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)),
                    )
        except BaseException:
            try:
                await stage.stop(run, user=user, session_id=run["session_id"], action="failed")
            except (ValueError, RuntimeError):
                pass  # The original preparation or dependency failure wins.
            raise
        return {"source_id": SOURCE, "claim_id": claim.claim_id,
                "batch_id": batch_id, "source_hash": capture["source_hash"],
                "base_version": digest(head),
                "dependency_versions": {**dependencies, "input_fence": fence}}

    async def publish_for_claim(self, *, claim, captured, receipt, user, mark_published):
        from .api_storage_admission import complete_published_capture_storage

        _authorize(user)
        if (claim.source_id != SOURCE or not isinstance(captured, dict)
                or not isinstance(receipt, dict)
                or captured.get("source_id") != SOURCE
                or captured.get("claim_id") != claim.claim_id
                or captured.get("batch_id") != receipt.get("batch_id")):
            raise ValueError("api_payment_schedule_capture_changed")
        batch_id = captured["batch_id"]
        async with self.repo._pool.connection() as conn:
            saved = await (await conn.execute(
                "select state,result from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s",
                (batch_id, user.org_id, user.user_id),
            )).fetchone()
            if saved and saved["state"] == "published":
                async with conn.cursor() as cur:
                    await complete_published_capture_storage(
                        cur, batch_id=batch_id, org_id=user.org_id, user_id=user.user_id)
                return saved["result"]
        if not saved:
            raise ValueError("api_payment_batch_not_found")
        require_publication_enabled(allow_deferred=True)
        try:
            async with asyncio.timeout(110):
                async with self.repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("set local lock_timeout='5s'")
                        await cur.execute("set local statement_timeout='90s'")
                        await _admit_inputs(cur, org_id=user.org_id)
                        await cur.execute(
                            "select state,prepared_payload,request_hash,result "
                            "from business_api_atomic_batches where batch_id=%s "
                            "and org_id=%s and user_id=%s for update",
                            (batch_id, user.org_id, user.user_id),
                        )
                        saved = await cur.fetchone()
                        if saved["state"] == "published":
                            await complete_published_capture_storage(
                                cur, batch_id=batch_id, org_id=user.org_id, user_id=user.user_id)
                            return saved["result"]
                        payload = saved["prepared_payload"]
                        if (payload.get("protocol") != PROTOCOL
                                or digest(payload) != saved["request_hash"]
                                or payload["claim_id"] != claim.claim_id
                                or receipt.get("source_hash") != payload["source_version"]
                                or receipt.get("dependency_hash") != digest({
                                    "base_version": digest(payload["expected_head"]),
                                    "dependency_versions": {
                                        **payload["dependency_versions"],
                                        "input_fence": payload["input_fence"],
                                    },
                                })):
                            raise ValueError("api_payment_schedule_receipt_changed")
                        dependencies = await (
                            self._source_only_dependencies(cur, user)
                            if payload.get("source_only") is True
                            else self._dependencies(cur, user))
                        if (await input_fence(cur) != payload["input_fence"]
                                or dependencies != payload["dependency_versions"]
                                or _head(await self._head(cur, user, lock=True))
                                != payload["expected_head"]):
                            raise SourceRetryableError("inputs_changed")
                        await ApiPagedPublication(self.repo)._verify(
                            cur,
                            {"flows": {KEY: payload["run"]},
                             "input_fence": payload["input_fence"],
                             "authority_hash": payload["run"]["candidate"]["authority_hash"]},
                            user,
                        )
                        await lock_global_scope(cur, org_id=user.org_id)
                        stage = ApiSourceStaging(self.repo)
                        context, audit_id, source_batch_id, changed = await install_source(
                            cur, stage, payload["run"], payload["run"]["candidate"],
                            user=user,
                        )
                        if changed and payload.get("source_only") is not True:
                            worker = ApiAtomicPublication(self.repo)
                            await worker._queue_business(cur, batch_id, {"source_rows"}, user)
                            await worker._run_jobs(cur, [batch_id])
                        await stage.refresh.finish(
                            cur, context, user=user,
                            session_id=payload["run"]["session_id"],
                            audit_id=audit_id, source_batch_id=source_batch_id,
                        )
                        if payload.get("source_only") is True:
                            previous = await self._head(cur, user)
                            financial_revision = (
                                int(previous["financial_revision"]) if previous else 0)
                            financial_state = "not_ready"
                        else:
                            await cur.execute(
                                "select revision from business_projection_revisions "
                                "where projection_key='project_rollup'",
                            )
                            financial = await cur.fetchone()
                            if not financial:
                                raise ValueError("api_payment_financial_not_ready")
                            await cur.execute(
                                "select exists(select 1 from business_project_rollup_outputs "
                                "where output_revision=%s) as present",
                                (financial["revision"],),
                            )
                            if not (await cur.fetchone())["present"]:
                                raise ValueError("api_payment_financial_not_ready")
                            financial_revision = financial["revision"]
                            financial_state = "ready"
                        await cur.execute(
                            "select revision,content_hash,row_count from "
                            "business_source_snapshot_manifests where source_key=%s",
                            (KEY,),
                        )
                        source = await cur.fetchone()
                        if (not source or not isinstance(source["revision"], int)
                                or not _sha(source["content_hash"])):
                            raise ValueError("api_payment_source_readback_changed")
                        await cur.execute(
                            "select count(*) as total,count(*) filter "
                            "(where lower(btrim(status))='rejected') as rejected "
                            "from source_transactions where source_key=%s "
                            "and coalesce(is_deleted,0)=0", (KEY,),
                        )
                        statuses = await cur.fetchone()
                        if statuses["total"] != source["row_count"]:
                            raise ValueError("api_payment_source_readback_changed")
                        previous = payload["expected_head"]
                        revision = 1 if previous is None else previous["revision"] + 1
                        dependency_hash = digest(payload["dependency_versions"])
                        await cur.execute(
                            "insert into business_api_payment_source_heads"
                            "(org_id,source_id,source_version,dependency_hash,"
                            "source_content_hash,source_revision,financial_revision,batch_id,revision) "
                            "values(%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict(org_id,source_id) "
                            "do update set source_version=excluded.source_version,"
                            "dependency_hash=excluded.dependency_hash,"
                            "source_content_hash=excluded.source_content_hash,"
                            "source_revision=excluded.source_revision,"
                            "financial_revision=excluded.financial_revision,"
                            "batch_id=excluded.batch_id,revision=excluded.revision,"
                            "updated_at=clock_timestamp()",
                            (user.org_id, SOURCE, payload["source_version"], dependency_hash,
                             source["content_hash"], source["revision"],
                             financial_revision, batch_id, revision),
                        )
                        result = {"batch_id": batch_id, "source_id": SOURCE,
                                  "source_version": payload["source_version"],
                                  "source_revision": source["revision"],
                                  "source_content_hash": source["content_hash"],
                                  "source_rows": source["row_count"],
                                  "rejected_rows": statuses["rejected"],
                                  "financial_revision": financial_revision,
                                  "financial_state": financial_state,
                                  "dependency_hash": dependency_hash,
                                  "changed": bool(changed),
                                  "other_sources": "retained_published_versions"}
                        await cur.execute(
                            "update business_api_atomic_batches set state='published',"
                            "result=%s where batch_id=%s", (Jsonb(result), batch_id))
                        await mark_published(cur, claim, user=user, receipt=receipt)
                        await complete_published_capture_storage(
                            cur, batch_id=batch_id, org_id=user.org_id, user_id=user.user_id)
                        return result
        except Exception:
            # Only an exact committed batch can rescue a lost acknowledgement.
            async with self.repo._pool.connection() as conn:
                committed = await (await conn.execute(
                    "select state,result from business_api_atomic_batches "
                    "where batch_id=%s and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id),
                )).fetchone()
            if committed and committed["state"] == "published":
                return committed["result"]
            raise

    async def readback(self, batch_id, *, user):
        """Read the committed Payment head, source snapshot and financial head."""
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select state,result,prepared_payload,request_hash "
                    "from business_api_atomic_batches where batch_id=%s "
                    "and org_id=%s and user_id=%s",
                    (batch_id, user.org_id, user.user_id),
                )
                batch = await cur.fetchone()
                head = await self._head(cur, user)
                if (not batch or batch["state"] != "published" or not head
                        or digest(batch["prepared_payload"]) != batch["request_hash"]
                        or str(head["batch_id"]) != str(batch_id)
                        or head["source_version"] != batch["result"]["source_version"]
                        or head["source_content_hash"] != batch["result"]["source_content_hash"]
                        or head["financial_revision"] != batch["result"]["financial_revision"]):
                    raise ValueError("api_payment_readback_changed")
                await cur.execute(
                    "select revision,content_hash,row_count from "
                    "business_source_snapshot_manifests where source_key=%s", (KEY,),
                )
                source = await cur.fetchone()
                if (not source or source["revision"] != head["source_revision"]
                        or source["content_hash"] != head["source_content_hash"]
                        or source["row_count"] != batch["result"]["source_rows"]):
                    raise ValueError("api_payment_readback_source_changed")
                await cur.execute(
                    "select count(*) as total,count(*) filter "
                    "(where lower(btrim(status))='rejected') as rejected "
                    "from source_transactions where source_key=%s "
                    "and coalesce(is_deleted,0)=0", (KEY,),
                )
                statuses = await cur.fetchone()
                if (statuses["total"] != source["row_count"]
                        or statuses["rejected"] != batch["result"]["rejected_rows"]):
                    raise ValueError("api_payment_readback_source_changed")
                if batch["result"]["financial_state"] == "ready":
                    await cur.execute(
                        "select exists(select 1 from business_project_rollup_outputs "
                        "where output_revision=%s) as present",
                        (head["financial_revision"],),
                    )
                    if not (await cur.fetchone())["present"]:
                        raise ValueError("api_payment_readback_financial_changed")
                elif (batch["result"]["financial_state"] != "not_ready"
                      or batch["prepared_payload"].get("source_only") is not True):
                    raise ValueError("api_payment_readback_financial_changed")
                return batch["result"]


class PaymentSourceWorkerAdapter:
    """Inject existing read transport; no timer or account is created here."""

    def __init__(self, repository, *, user, fetch_capture, source_only=False):
        self.user = user
        self.fetch_capture = fetch_capture
        self.source_only = bool(source_only)
        self.publication = ApiPaymentSourcePublication(repository)

    async def collect(self, claim):
        capture = await self.fetch_capture(claim)
        return await self.publication.prepare_for_claim(
            capture, claim=claim, user=self.user,
            source_only=self.source_only)

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if user != self.user:
            raise ValueError("api_payment_worker_user_changed")
        return await self.publication.publish_for_claim(
            claim=claim, captured=captured, receipt=receipt, user=user,
            mark_published=mark_published)

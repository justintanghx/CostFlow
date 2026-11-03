"""Complete Speed source publication through the retained atomic source lane.

Initial publication leaves finance not ready. A scheduled refresh over a ready
finance head uses the existing compute handlers in the same transaction.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from psycopg.types.json import Json, Jsonb

from .api_atomic_publication import (
    BUSINESS_SOURCES,
    ApiAtomicPublication,
    require_publication_enabled,
)
from .api_leaf_preparation import authority_hash, authority_rows, input_fence, prepare_leaves
from .api_nightly_schedule import _authorize
from .api_paged_publication import ApiPagedPublication, _admit_inputs
from .api_paged_sources import install_source
from .api_source_staging import ApiSourceStaging, digest, encoded
from .dependency_scopes import lock_global_scope, lock_source_import_inputs
from .hot_read_snapshot import require_hot_promotion
from .lark_flow_capture import prepare_captured_speed, _SpeedCaptureStaging

SOURCE = "speed_lark"
ROLES = frozenset({"speed_1", "speed_2", "speed_3"})
PROTOCOL = "api.speed.initial-source.v1"
MAX_DESCRIPTOR_BYTES = 1024 * 1024
LOGGER = logging.getLogger(__name__)


class SpeedBootstrapUnready(ValueError):
    """The source or its prerequisite authority cannot be safely published."""


def _financial_state(revision, missing_amount_count):
    """A published source with blank money cannot certify financial totals."""
    if (type(missing_amount_count) is not int or missing_amount_count < 0):
        raise SpeedBootstrapUnready("speed_missing_amount_count_invalid")
    return "ready" if revision and missing_amount_count == 0 else "not_ready"


async def _receipt_source_batch(cur, payload, result, *, user_id):
    """Bind even a legacy result to its immutable run/import audit."""
    run_id = (payload.get("run") or {}).get("run_id")
    if not run_id:
        raise SpeedBootstrapUnready("speed_source_batch_identity_missing")
    await cur.execute(
        "select imported.source_batch_id from source_import_batches imported "
        "join business_mutations audit on audit.operation_id=%s "
        "and audit.entity_type='source_rows' and audit.entity_id=%s "
        "and audit.user_id=%s and audit.payload->'response'->>'source_batch_id'="
        "imported.source_batch_id where imported.source_key=%s "
        "and imported.raw_json->>'run_id'=%s limit 2",
        ("api:" + str(run_id), SOURCE, user_id, SOURCE, str(run_id)),
    )
    rows = await cur.fetchall()
    if len(rows) != 1 or not rows[0]["source_batch_id"]:
        raise SpeedBootstrapUnready("speed_source_batch_identity_ambiguous")
    source_batch_id = rows[0]["source_batch_id"]
    if result.get("source_batch_id") not in (None, source_batch_id):
        raise SpeedBootstrapUnready("speed_source_batch_identity_changed")
    return source_batch_id


async def _empty_finance(cur):
    await cur.execute("select revision from business_projection_revisions "
                      "where projection_key='project_rollup'")
    row = await cur.fetchone()
    await cur.execute("select exists(select 1 from business_project_rollup_outputs) as present")
    output = await cur.fetchone()
    if (row and int(row["revision"]) != 0) or output["present"]:
        raise SpeedBootstrapUnready("speed_initial_source_requires_empty_finance")


async def _scheduled_finance_revision(cur):
    """A later Speed slot may recompute; an inconsistent finance head may not."""
    await cur.execute("select revision from business_projection_revisions "
                      "where projection_key='project_rollup'")
    row = await cur.fetchone()
    revision = 0 if row is None else int(row["revision"])
    if revision == 0:
        await cur.execute("select exists(select 1 from business_project_rollup_outputs) "
                          "as present")
    else:
        await cur.execute("select exists(select 1 from business_project_rollup_outputs "
                          "where output_revision=%s) as present", (revision,))
    present = (await cur.fetchone())["present"]
    if (revision == 0 and present) or (revision > 0 and not present):
        raise SpeedBootstrapUnready("speed_financial_head_inconsistent")
    if revision > 0:
        await cur.execute(
            "select exists(select 1 from business_compute_jobs where status in "
            "('queued','running','failed') and created_at > "
            "(select max(created_at) from business_project_rollup_outputs) "
            "and job_type in "
            "('rebuild_project_resolution','rebuild_vendor_resolution',"
            "'recalculate_contract_rollups','recalculate_project_rollups')) as pending")
        if (await cur.fetchone())["pending"]:
            raise SpeedBootstrapUnready("speed_financial_work_pending")
    return revision


async def _source_head(cur):
    await cur.execute("select revision,content_hash,row_count from "
                      "business_source_snapshot_manifests where source_key=%s", (SOURCE,))
    row = await cur.fetchone()
    return dict(row) if row else None


async def _active_speed_amounts(cur, *, org_id):
    """Count final effective rows after install/withdrawals in this transaction."""
    await cur.execute(
        "select count(*) as flow_count, "
        "count(*) filter(where nullif(btrim(amount),'') is null) "
        "as missing_amount_count from source_transactions "
        "where org_id=%s and source_key=%s and coalesce(is_deleted,0)=0",
        (org_id, SOURCE),
    )
    status = await cur.fetchone()
    if (status is None or type(status["flow_count"]) is not int
            or type(status["missing_amount_count"]) is not int
            or not 0 <= status["missing_amount_count"] <= status["flow_count"]):
        raise SpeedBootstrapUnready("speed_amount_status_invalid")
    return status


def _claim_binding(claim):
    if getattr(claim, "source_id", None) != SOURCE:
        raise SpeedBootstrapUnready("speed_schedule_scope_changed")
    binding = {"source_id": SOURCE, "claim_id": claim.claim_id,
               "slot_date": claim.slot_date.isoformat(),
               "generation": claim.generation,
               "config_revision": claim.config_revision}
    if getattr(claim, "test_run_id", None) is not None:
        binding["test_run_id"] = claim.test_run_id
        binding["request_hash"] = claim.request_hash
    return binding


def _expected_receipt(payload):
    binding = payload["schedule"]
    return {"source_id": SOURCE, "slot_date": binding["slot_date"],
            "claim_id": binding["claim_id"], "batch_id": payload["batch_id"],
            "source_hash": payload["source_hash"],
            "dependency_hash": digest({
                "base_version": digest(payload["expected_head"]),
                "dependency_versions": payload["dependency_versions"],
            })}


def _complete_manifest(row, run, mapped):
    if (row["state"] != "captured" or set(row["manifest"]) != ROLES
            or mapped.get("state") != "mapped" or mapped.get("count", 0) < 1
            or mapped.get("replay_origin") is not None):
        raise SpeedBootstrapUnready("speed_three_table_capture_incomplete")
    return digest({source: row["manifest"][source]["semantic_hash"]
                   for source in sorted(ROLES)})


class ApiSpeedSourceBootstrap:
    def __init__(self, repository):
        self.repo = repository

    async def prepare(self, run, *, user, session_id, claim=None):
        """Seal all three Speed tables and a compact, bounded publication plan."""
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        require_hot_promotion()
        if run.get("source_key") != SOURCE or run.get("session_id", session_id) != session_id:
            raise SpeedBootstrapUnready("speed_run_scope_changed")
        run = {**run, "session_id": session_id}
        stage = _SpeedCaptureStaging(self.repo)
        if await stage.captured_sources(run, user=user, session_id=session_id) != ROLES:
            raise SpeedBootstrapUnready("speed_three_table_capture_incomplete")
        mapped = await prepare_captured_speed(
            self.repo, run, user=user, session_id=session_id, stage=stage)
        missing_amount_count = mapped.get("missing_amount_count", 0)
        if (type(missing_amount_count) is not int or missing_amount_count < 0
                or missing_amount_count > mapped.get("count", 0)):
            raise SpeedBootstrapUnready("speed_missing_amount_count_invalid")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                row, _ = await stage._load(cur, run, user=user,
                                           session_id=session_id, active=True)
                source_hash = _complete_manifest(row, run, mapped)
                await _admit_inputs(cur, org_id=user.org_id)
                if claim is None:
                    await _empty_finance(cur)
                else:
                    financial_revision = await _scheduled_finance_revision(cur)
                    expected_head = await _source_head(cur)
                authority = await authority_rows(cur)
                fence = await input_fence(cur)
        candidate = await prepare_leaves(stage, run, user=user, session_id=session_id,
                                         authority=authority, retained_source_keys=(SOURCE,))
        # The shared preparation reports retained rows separately. Its source
        # count must match this capture without treating retained rows as new.
        if (candidate["sources"] != mapped["count"] or candidate["input_fence"] != fence
                or candidate["authority_hash"] != authority_hash(authority)):
            raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
        payload = {"protocol": PROTOCOL, "run": {**run, "candidate": candidate},
                   "source_hash": source_hash, "input_fence": fence,
                   "authority_hash": candidate["authority_hash"],
                   "missing_amount_count": missing_amount_count,
                   "flow_projection_required": True}
        if claim is not None:
            payload["schedule"] = _claim_binding(claim)
            payload["expected_head"] = expected_head
            payload["financial_revision"] = financial_revision
            payload["dependency_versions"] = {
                "input_fence": fence,
                "authority_hash": candidate["authority_hash"],
                "financial_revision": str(financial_revision),
            }
        batch_id = str(uuid.uuid4())
        if claim is not None:
            payload["batch_id"] = batch_id
        if len(encoded(payload)) > MAX_DESCRIPTOR_BYTES:
            raise SpeedBootstrapUnready("speed_descriptor_byte_bound")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                if claim is None:
                    await _empty_finance(cur)
                elif (await _scheduled_finance_revision(cur) != financial_revision
                      or await _source_head(cur) != expected_head):
                    raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
                if await input_fence(cur) != fence:
                    raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
                await cur.execute("insert into business_api_atomic_batches"
                                  "(batch_id,org_id,user_id,request_hash,prepared_payload) "
                                  "values(%s,%s,%s,%s,%s)",
                                  (batch_id, user.org_id, user.user_id, digest(payload), Json(payload)))
        result = {"batch_id": batch_id, "source_hash": source_hash,
                  "input_fence": fence,
                  "missing_amount_count": missing_amount_count,
                  # Preparation has not installed retained rows yet. Only the
                  # final source transaction can assert financial readiness.
                  "financial_state": "not_ready"}
        if claim is not None:
            result.update({"source_id": SOURCE, "claim_id": claim.claim_id,
                           "base_version": digest(expected_head),
                           "dependency_versions": payload["dependency_versions"]})
        return result

    async def publish(self, batch_id, *, user, claim=None, receipt=None,
                      mark_published=None):
        try:
            return await self._publish_transaction(
                batch_id, user=user, claim=claim, receipt=receipt,
                mark_published=mark_published)
        except Exception:
            if claim is not None:
                # A failed transaction leaves the capture lease active. The
                # source worker retries with a new claim, so retire only this
                # claim's unpublished run after the transaction has rolled back.
                try:
                    async with self.repo._pool.connection() as conn:
                        saved = await (await conn.execute(
                            "select state,prepared_payload,request_hash from "
                            "business_api_atomic_batches where batch_id=%s "
                            "and org_id=%s and user_id=%s",
                            (batch_id, user.org_id, user.user_id),
                        )).fetchone()
                    if (saved and saved["state"] != "published"
                            and digest(saved["prepared_payload"]) == saved["request_hash"]
                            and saved["prepared_payload"].get("schedule")
                            == _claim_binding(claim)):
                        run = saved["prepared_payload"]["run"]
                        await ApiSourceStaging(self.repo).stop(
                            run, user=user, session_id=run["session_id"], action="failed")
                except Exception as cleanup_error:
                    LOGGER.warning("speed_failed_run_cleanup_error type=%s",
                                   type(cleanup_error).__name__)
            raise

    async def _publish_transaction(self, batch_id, *, user, claim=None,
                                   receipt=None, mark_published=None):
        """Install one complete Speed version and its optional clock receipt."""
        from .api_storage_admission import complete_published_capture_storage

        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        require_hot_promotion()
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await _admit_inputs(cur, org_id=user.org_id)
                await cur.execute("select state,prepared_payload,request_hash,result "
                                  "from business_api_atomic_batches where batch_id=%s "
                                  "and org_id=%s and user_id=%s for update",
                                  (batch_id, user.org_id, user.user_id))
                saved = await cur.fetchone()
                if not saved:
                    raise SpeedBootstrapUnready("speed_batch_not_found")
                payload = saved["prepared_payload"]
                if payload.get("protocol") != PROTOCOL or digest(payload) != saved["request_hash"]:
                    raise SpeedBootstrapUnready("speed_batch_changed")
                if claim is None:
                    if payload.get("schedule") is not None:
                        raise SpeedBootstrapUnready("speed_schedule_scope_changed")
                elif (payload.get("schedule") != _claim_binding(claim)
                      or receipt != _expected_receipt(payload)
                      or mark_published is None):
                    raise SpeedBootstrapUnready("speed_schedule_receipt_changed")
                if saved["state"] == "published":
                    if claim is not None:
                        await mark_published(cur, claim, user=user, receipt=receipt)
                    await complete_published_capture_storage(
                        cur, batch_id=batch_id, org_id=user.org_id, user_id=user.user_id)
                    return saved["result"]
                # Hold the shared gate before comparing the prepared fence.
                # lock_global_scope itself advances the global revision, so
                # taking it before this comparison would stale every batch.
                await lock_source_import_inputs(cur, org_id=user.org_id)
                if claim is None:
                    await _empty_finance(cur)
                elif await _scheduled_finance_revision(cur) != payload["financial_revision"]:
                    raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
                if await input_fence(cur) != payload["input_fence"]:
                    raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
                if authority_hash(await authority_rows(cur)) != payload["authority_hash"]:
                    raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
                await ApiPagedPublication(self.repo)._verify(
                    cur, {"flows": {SOURCE: payload["run"]},
                          "input_fence": payload["input_fence"],
                          "authority_hash": payload["authority_hash"]}, user)
                if claim is not None and await _source_head(cur) != payload["expected_head"]:
                    raise SpeedBootstrapUnready("speed_prepared_inputs_changed")
                missing_amount_count = payload.get("missing_amount_count", 0)
                if (type(missing_amount_count) is not int or missing_amount_count < 0
                        or missing_amount_count > payload["run"]["candidate"]["sources"]):
                    raise SpeedBootstrapUnready("speed_missing_amount_count_invalid")
                await lock_global_scope(cur, org_id=user.org_id)
                stage = ApiSourceStaging(self.repo)
                context, audit_id, source_batch_id, changed = await install_source(
                    cur, stage, payload["run"], payload["run"]["candidate"], user=user)
                final_amounts = await _active_speed_amounts(cur, org_id=user.org_id)
                expected_rows = (payload["run"]["candidate"]["sources"]
                                 + payload["run"]["candidate"]["retained_sources"])
                if final_amounts["flow_count"] != expected_rows:
                    raise SpeedBootstrapUnready("speed_source_readback_changed")
                if (changed and final_amounts["missing_amount_count"] > 0
                        and payload.get("flow_projection_required") is True):
                    # A blank amount is still a real flow. Publish its leaves
                    # against this exact source batch, while retaining the
                    # old financial output and explicit not_ready state.
                    worker = ApiAtomicPublication(self.repo)
                    await worker._queue_business(
                        cur, batch_id, {"source_rows"}, user,
                        include_global_dependencies=False, flow_only=True,
                        source_binding=(SOURCE, source_batch_id),
                    )
                    await worker._run_jobs(cur, [batch_id])
                elif (claim is not None and payload["financial_revision"] > 0
                        and changed and final_amounts["missing_amount_count"] == 0):
                    worker = ApiAtomicPublication(self.repo)
                    await worker._queue_business(
                        cur, batch_id, {"source_rows"}, user,
                        source_binding=(SOURCE, source_batch_id),
                    )
                    await worker._run_jobs(cur, [batch_id])
                await stage.refresh.finish(cur, context, user=user,
                                           session_id=payload["run"]["session_id"],
                                           audit_id=audit_id, source_batch_id=source_batch_id)
                await cur.execute("select revision,content_hash,row_count from "
                                  "business_source_snapshot_manifests where source_key=%s", (SOURCE,))
                manifest = await cur.fetchone()
                if not manifest or manifest["row_count"] != expected_rows:
                    raise SpeedBootstrapUnready("speed_source_readback_changed")
                financial_revision = 0
                if claim is not None and payload["financial_revision"] > 0:
                    financial_revision = await _scheduled_finance_revision(cur)
                    if financial_revision < payload["financial_revision"]:
                        raise SpeedBootstrapUnready("speed_financial_head_inconsistent")
                result = {"batch_id": batch_id, "source_key": SOURCE,
                          "source_batch_id": source_batch_id,
                          "source_hash": payload["source_hash"],
                          "revision": manifest["revision"],
                          "content_hash": manifest["content_hash"],
                          "rows": manifest["row_count"], "changed": bool(changed),
                          "missing_amount_count": final_amounts["missing_amount_count"],
                          "financial_state": _financial_state(
                              financial_revision, final_amounts["missing_amount_count"]),
                          "financial_revision": financial_revision}
                await cur.execute("update business_api_atomic_batches set state='published',"
                                  "result=%s where batch_id=%s", (Jsonb(result), batch_id))
                if claim is not None:
                    await mark_published(cur, claim, user=user, receipt=receipt)
                await complete_published_capture_storage(
                    cur, batch_id=batch_id, org_id=user.org_id, user_id=user.user_id)
                return result

    async def readback(self, batch_id, *, user):
        """Confirm the exact installed source version without claiming finance."""
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select state,result,prepared_payload,request_hash from "
                                  "business_api_atomic_batches where batch_id=%s "
                                  "and org_id=%s and user_id=%s",
                                  (batch_id, user.org_id, user.user_id))
                batch = await cur.fetchone()
                if (not batch or batch["state"] != "published"
                        or digest(batch["prepared_payload"]) != batch["request_hash"]
                        or batch["prepared_payload"].get("protocol") != PROTOCOL):
                    raise SpeedBootstrapUnready("speed_batch_readback_changed")
                await cur.execute("select revision,content_hash,row_count,source_batch_id from "
                                  "business_source_snapshot_manifests where source_key=%s", (SOURCE,))
                manifest = await cur.fetchone()
                result = batch["result"]
                receipt_batch = await _receipt_source_batch(
                    cur, batch["prepared_payload"], result, user_id=user.user_id)
                final_amounts = await _active_speed_amounts(cur, org_id=user.org_id)
                if (not manifest or manifest["revision"] != result["revision"]
                        or manifest["content_hash"] != result["content_hash"]
                        or manifest["row_count"] != result["rows"]
                        or manifest["source_batch_id"] != receipt_batch
                        or final_amounts["flow_count"] != result["rows"]
                        or result.get("missing_amount_count", 0)
                        != final_amounts["missing_amount_count"]
                        or result["financial_state"] not in {"not_ready", "ready"}):
                    raise SpeedBootstrapUnready("speed_source_readback_changed")
                if (result["financial_state"] == "ready"
                        and result.get("missing_amount_count", 0)):
                    raise SpeedBootstrapUnready("speed_financial_head_inconsistent")
                if result["financial_state"] == "ready":
                    await cur.execute("select exists(select 1 from business_project_rollup_outputs "
                                      "where output_revision=%s) as present",
                                      (result["financial_revision"],))
                    if not (await cur.fetchone())["present"]:
                        raise SpeedBootstrapUnready("speed_financial_head_inconsistent")
                return result

    async def project_published_source_only(self, batch_id, *, user):
        """Recover readable FLOW leaves for one already committed Speed batch.

        This does not edit the source receipt, advance a financial rollup, or
        change the source's not_ready financial state. An uncertain prior job
        must be investigated by its persisted identity rather than replayed.
        """
        _authorize(user)
        require_publication_enabled(allow_deferred=True)
        async with asyncio.timeout(600):
            async with self.repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("set local lock_timeout='5s'")
                    await cur.execute("set local statement_timeout='540s'")
                    await _admit_inputs(cur, org_id=user.org_id)
                    await cur.execute(
                        "select state,result,prepared_payload,request_hash from "
                        "business_api_atomic_batches where batch_id=%s and org_id=%s "
                        "and user_id=%s for update", (batch_id, user.org_id, user.user_id),
                    )
                    saved = await cur.fetchone()
                    if (not saved or saved["state"] != "published"
                            or saved["prepared_payload"].get("protocol") != PROTOCOL
                            or digest(saved["prepared_payload"]) != saved["request_hash"]
                            or saved["result"].get("source_key") != SOURCE
                            or saved["result"].get("financial_state") != "not_ready"):
                        raise SpeedBootstrapUnready("speed_flow_repair_source_invalid")
                    receipt_batch = await _receipt_source_batch(
                        cur, saved["prepared_payload"], saved["result"],
                        user_id=user.user_id)
                    await cur.execute(
                        "select revision,content_hash,row_count,source_batch_id from "
                        "business_source_snapshot_manifests where source_key=%s",
                        (SOURCE,),
                    )
                    head = await cur.fetchone()
                    result = saved["result"]
                    if (not head or not head["source_batch_id"]
                            or head["source_batch_id"] != receipt_batch
                            or head["revision"] != result["revision"]
                            or head["content_hash"] != result["content_hash"]
                            or head["row_count"] != result["rows"]):
                        raise SpeedBootstrapUnready("speed_flow_repair_head_changed")
                    await cur.execute(
                        "select output_revision,leaf_rows from business_flow_projection_outputs "
                        "where source_key=%s and source_batch_id=%s "
                        "order by output_revision desc limit 1",
                        (SOURCE, head["source_batch_id"]),
                    )
                    output = await cur.fetchone()
                    if output:
                        return {"source_batch_id": head["source_batch_id"],
                                "flow_revision": output["output_revision"],
                                "leaf_rows": output["leaf_rows"],
                                "financial_state": "not_ready"}
                    # Readback above is a no-op. Only a missing projection may
                    # advance the global scope; then recheck the source head
                    # under that fence before creating any jobs.
                    await lock_global_scope(cur, org_id=user.org_id)
                    await cur.execute(
                        "select revision,content_hash,row_count,source_batch_id from "
                        "business_source_snapshot_manifests where source_key=%s",
                        (SOURCE,),
                    )
                    if await cur.fetchone() != head:
                        raise SpeedBootstrapUnready("speed_flow_repair_head_changed")
                    await cur.execute(
                        "select exists(select 1 from business_mutations where audit_id=%s) "
                        "as exists", (batch_id,),
                    )
                    if (await cur.fetchone())["exists"]:
                        raise SpeedBootstrapUnready("speed_flow_repair_outcome_unknown")
                    worker = ApiAtomicPublication(self.repo)
                    await worker._queue_business(
                        cur, batch_id, {"source_rows"}, user,
                        include_global_dependencies=False, flow_only=True,
                        source_binding=(SOURCE, head["source_batch_id"]),
                    )
                    await worker._run_jobs(cur, [batch_id])
                    await cur.execute(
                        "select output_revision,leaf_rows from business_flow_projection_outputs "
                        "where source_key=%s and source_batch_id=%s "
                        "order by output_revision desc limit 1",
                        (SOURCE, head["source_batch_id"]),
                    )
                    output = await cur.fetchone()
                    if not output or output["output_revision"] <= 0:
                        raise SpeedBootstrapUnready("speed_flow_repair_output_missing")
                    return {"source_batch_id": head["source_batch_id"],
                            "flow_revision": output["output_revision"],
                            "leaf_rows": output["leaf_rows"],
                            "financial_state": "not_ready"}

    async def amount_summary(self, expected: dict, *, user):
        """Read current effective USD amounts for a verified source version.

        This is an aggregate diagnostic. It never promotes financial state or
        substitutes for a complete source/page reconciliation.
        """
        _authorize(user)
        if expected.get("source_key") != SOURCE:
            raise SpeedBootstrapUnready("speed_source_readback_changed")
        async with self.repo._pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute("set transaction isolation level repeatable read read only")
                    await cur.execute(
                        "select revision,content_hash,row_count from "
                        "business_source_snapshot_manifests where source_key=%s", (SOURCE,))
                    head = await cur.fetchone()
                    if (not head or head["revision"] != expected["revision"]
                            or head["content_hash"] != expected["content_hash"]
                            or head["row_count"] != expected["rows"]):
                        raise SpeedBootstrapUnready("speed_source_readback_changed")
                    await cur.execute(
                        "select count(*) as flow_count, "
                        "count(*) filter(where nullif(btrim(amount),'') is null) "
                        "as missing_amount_count, "
                        "count(*) filter(where nullif(btrim(amount),'') is not null "
                        "and btrim(amount) !~ '^[-]?[0-9]+([.][0-9]+)?$') "
                        "as invalid_amount_count, "
                        "coalesce(sum(case when btrim(amount) ~ "
                        "'^[-]?[0-9]+([.][0-9]+)?$' then btrim(amount)::numeric end),0) "
                        "as amount_sum_usd from source_transactions "
                        "where org_id=%s and source_key=%s and coalesce(is_deleted,0)=0",
                        (user.org_id, SOURCE),
                    )
                    totals = await cur.fetchone()
                    if (totals["flow_count"] != expected["rows"]
                            or totals["missing_amount_count"]
                            != expected["missing_amount_count"]
                            or totals["invalid_amount_count"]):
                        raise SpeedBootstrapUnready("speed_amount_summary_changed")
                    return {"flow_count": totals["flow_count"],
                            "missing_amount_count": totals["missing_amount_count"],
                            "amount_sum_usd": str(totals["amount_sum_usd"])}

    async def rollup_readiness(self, *, user):
        """Read required real inputs; never infer publication from capture receipts."""
        _authorize(user)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select revision,row_count from business_source_snapshot_manifests "
                                  "where source_key=%s", (SOURCE,))
                speed = await cur.fetchone()
                amount_status = await _active_speed_amounts(cur, org_id=user.org_id)
                authority = await authority_rows(cur)
                missing = []
                if not speed or speed["revision"] < 1 or speed["row_count"] < 1:
                    missing.append("speed_published_version")
                if (speed and amount_status["flow_count"] != speed["row_count"]):
                    missing.append("speed_source_count_changed")
                if amount_status["missing_amount_count"]:
                    missing.append("speed_amount_missing")
                if not authority["projects"]:
                    missing.append("project_authority")
                if not authority["codes"]:
                    missing.append("cost_code_authority")
                await cur.execute("select prepared_payload,request_hash from "
                                  "business_api_atomic_batches where org_id=%s "
                                  "and state='published' and "
                                  "prepared_payload->'business_receipts' is not null "
                                  "order by created_at desc limit 1",
                                  (user.org_id,))
                batch = await cur.fetchone()
                if (not batch or digest(batch["prepared_payload"]) != batch["request_hash"]
                        or batch["prepared_payload"].get("protocol")
                        != "api.paged.publication.v1"
                        or set(batch["prepared_payload"].get("business_receipts") or ())
                        != BUSINESS_SOURCES):
                    # Business row presence and capture receipts alone cannot
                    # establish all six published role versions.
                    missing.append("published_business_role_versions")
                return {"state": "not_ready" if missing else "ready_for_bootstrap",
                        "missing": missing,
                        "flow_count": amount_status["flow_count"],
                        "missing_amount_count": amount_status["missing_amount_count"]}

    async def queue_rollup_bootstrap(self, *, user):
        """Queue the existing projection repair chain once real inputs are proven.

        Completion and readback remain the standard compute worker's contract;
        this method never reports the rollup ready merely because work queued.
        """
        status = await self.rollup_readiness(user=user)
        if status["missing"]:
            return status
        from .compute_projection_jobs import ensure_required_projection_bootstrap_jobs

        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                queued = await ensure_required_projection_bootstrap_jobs(cur)
        return {"state": "queued", "jobs": list(queued)}

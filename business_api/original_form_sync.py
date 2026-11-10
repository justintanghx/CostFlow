"""Default-off continuation of existing source rows on the original scheduler."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import time
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import InterfaceError, OperationalError
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from costflow.services.original_form_batches import (
    original_form_chunk_size,
    require_original_form_receipt,
)

from .api_source_nightly_schedule import (
    ApiSourceNightlySchedule,
    SourceClaim,
    require_original_import_config_authority,
)
from .api_source_nightly_worker import ApiSourceNightlyWorker, SourceQualificationError, _receipt
from .api_source_staging import digest
from .original_form_authorization import PROTOCOL, RUNTIME_FEATURE, SOURCES, ScheduledOriginalForms
from .original_form_refresh import refresh_original_forms
from .original_form_source_state import progress_source_proof, read_source_state, receipt_state
from .source_contract_authorization import require_schedule_binding


class OriginalFormImportAdapter:
    def __init__(self, repository, schedule, source_id, impact_graph):
        require_schedule_binding(schedule, repository)
        if source_id not in SOURCES or repository.source_refresh is None:
            raise ValueError("scheduled_original_form_binding_invalid")
        self.repository, self.schedule, self.source_id = repository, schedule, source_id
        self.source_key, self.impact_graph = SOURCES[source_id], impact_graph
        self.user = None
        self.last_compute = {"status": "not_loaded", "jobs": []}

    async def resolve_actor(self):
        self.user = await self.schedule.configured_import_actor(self.source_id)
        return self.user

    async def active(self, cur, claim, *, job_types=()):
        if self.user is None:
            raise ValueError("scheduled_original_form_actor_unavailable")
        return await self.schedule.require_backend_import_authorization(self.source_id,
            user=self.user, claim=claim, cursor=cur, job_types=job_types)

    async def save(self, cur, claim, progress):
        await self.active(cur, claim)
        await cur.execute("update business_api_source_schedule_slots set progress=%s "
            "where org_id=%s and source_id=%s and run_id=%s and claim_id=%s and generation=%s",
            (Jsonb(progress), self.user.org_id, self.source_id, claim.run_id, claim.claim_id, claim.generation))
        if cur.rowcount != 1:
            raise ValueError("scheduled_original_form_claim_changed")

    async def plan(self, claim):
        from .dependency_scopes import lock_source_import_inputs

        async with self.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await lock_source_import_inputs(cur, org_id=self.user.org_id)
                await self.active(cur, claim)
                slot = await self.schedule._locked_claim(cur, claim, self.user.org_id)
                progress = dict(slot.get("progress") or {})
                if not progress or set(progress) == {"source_import"}:
                    proof, identities, _remainder = await read_source_state(cur, self.source_key, self.user.org_id)
                    scope = {"user_id": self.user.user_id, "source_key": self.source_key,
                        "run_id": claim.run_id, "config_revision": claim.config_revision,
                        "record_keys": [row["record_key"] for row in identities], "source_proof": proof,
                        "base_revision": proof["revision"]}
                    progress.update(protocol=PROTOCOL, scope=scope, scope_hash=digest(scope),
                                    chunks=[], opening=None, capture_id="")
                    await self.save(cur, claim, progress)
                scope = progress.get("scope") or {}
                if (progress.get("protocol") != PROTOCOL or digest(scope) != progress.get("scope_hash")
                        or scope.get("user_id") != self.user.user_id or scope.get("run_id") != claim.run_id
                        or scope.get("source_key") != self.source_key or scope.get("config_revision") != claim.config_revision):
                    raise SourceQualificationError("scheduled_original_form_source_changed")
                expected = progress_source_proof(progress)
                if progress["chunks"]:
                    last = progress["chunks"][-1]
                    actual = await self.owned_result(cur, claim, progress, run_id=last["run_id"])
                    if actual is None or actual["result"] != last["result"]:
                        raise ValueError("scheduled_original_form_receipt_changed")
                # A lost response may have committed before progress advanced.
                # Read the original owned mutation, never accept the new live
                # source revision merely because it is greater than the old one.
                if progress.get("opening") is not None:
                    actual = await self.owned_result(cur, claim, progress,
                        begin_key=progress["opening"]["begin_key"])
                    if actual is not None:
                        state = receipt_state(actual["result"])
                        if state["before"] != expected:
                            raise ValueError("scheduled_original_form_receipt_chain_changed")
                        expected = state["after"]
                # Planning cannot authorize a source write. Full compact OCC is
                # checked by the shared receipt admission and final publication;
                # do not rescan it merely to choose the next fixed-scope chunk.
                await cur.execute("select revision from business_revisions where entity_key=%s",
                                  ("source_rows:" + self.source_key,))
                revision = await cur.fetchone()
                if (int(revision["revision"]) if revision else 0) != expected["revision"]:
                    raise SourceQualificationError("scheduled_original_form_source_changed")
                completed = [key for chunk in progress["chunks"] for key in chunk["record_keys"]]
                if completed != scope["record_keys"][:len(completed)]:
                    raise SourceQualificationError("scheduled_original_form_progress_changed")
                if len(completed) < len(scope["record_keys"]) and progress.get("opening") is None:
                    index = len(progress["chunks"])
                    keys = scope["record_keys"][len(completed):len(completed) + original_form_chunk_size(self.source_key)]
                    progress["opening"] = {"index": index, "record_keys": keys, "attempt": 0,
                        "begin_key": self.begin_key(claim, index, 0)}
                    await self.save(cur, claim, progress)
                return progress

    @staticmethod
    def begin_key(claim, index, attempt):
        return "original-forms:" + str(uuid.uuid5(uuid.UUID(claim.run_id), f"{index}:{attempt}"))

    def capability(self, claim, progress):
        opening = progress["opening"]
        return ScheduledOriginalForms(self.schedule, claim, progress["scope_hash"], opening["index"],
                                      tuple(opening["record_keys"]), opening["begin_key"])

    async def owned_result(self, cur, claim, progress, *, run_id=None, begin_key=None):
        predicate, value = ("run_id=%s", run_id) if run_id is not None else ("begin_key=%s", begin_key)
        await cur.execute("select state from business_source_refresh_runs where org_id=%s "
            "and user_id=%s and source_key=%s and " + predicate,
            (self.user.org_id, self.user.user_id, self.source_key, value))
        saved = await cur.fetchone()
        if not saved or saved["state"]["status"] != "succeeded":
            return None
        lease = saved["state"]
        binding = lease.get("scheduled_authorization") or {}
        if (lease["user_id"] != self.user.user_id or lease["session_id"] != "" or lease["source_key"] != self.source_key
                or binding.get("protocol") != PROTOCOL or binding.get("source_id") != self.source_id
                or binding.get("run_id") != claim.run_id or binding.get("config_revision") != claim.config_revision
                or binding.get("scope_hash") != progress["scope_hash"]):
            raise ValueError("scheduled_original_form_receipt_changed")
        await cur.execute("select * from business_mutations where audit_id=%s and user_id=%s "
            "and entity_type='source_rows' and entity_id=%s and operation='import'",
            (lease["audit_id"], self.user.user_id, self.source_key))
        mutation = await cur.fetchone()
        if mutation is None:
            raise ValueError("scheduled_original_form_receipt_changed")
        result = (await self.repository._source_import_response_from_row(cur, mutation)).model_dump(mode="json")
        state = receipt_state(result)
        if (result["source_batch_id"] != lease["source_batch_id"] or state["run_id"] != lease["run_id"]
                or state["record_keys"] != binding.get("record_keys")
                or result["original_form_record_keys"] != state["record_keys"]):
            raise ValueError("scheduled_original_form_receipt_changed")
        if begin_key is not None and binding != self.capability(claim, progress).binding:
            raise ValueError("scheduled_original_form_receipt_changed")
        return {"result": result, "run_id": lease["run_id"], "capture_id": "", "replayed": True}

    async def committed_chunk(self, capability):
        """Resolve an uncertain reply from the original mutation, never replay it."""
        async with self.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await capability.require_authorized(self.repository.source_refresh, user=self.user,
                    session_id="", source_key=self.source_key, cursor=cur)
                await cur.execute("select state from business_source_refresh_runs where org_id=%s "
                    "and user_id=%s and source_key=%s and begin_key=%s",
                    (self.user.org_id, self.user.user_id, self.source_key, capability.begin_key))
                saved = await cur.fetchone()
        if not saved or saved["state"].get("scheduled_authorization") != capability.binding:
            return None
        run_id = saved["state"]["run_id"]
        result = await self.repository.source_delta_result(SimpleNamespace(source_key=self.source_key,
            idempotency_key="lark-refresh:" + run_id), user=self.user)
        if result is None:
            return None
        require_original_form_receipt(result.model_dump(), capability.record_keys)
        return {"result": result.model_dump(mode="json"), "run_id": run_id, "capture_id": "", "replayed": True}

    async def collect(self, claim):
        """Resume the same durable chunk before collecting or committing another."""
        while True:
            progress = await self.plan(claim)
            opening = progress["opening"]
            if opening is None:
                return self.captured(claim, progress)
            capability = self.capability(claim, progress)
            operation = str(uuid.uuid5(uuid.UUID(claim.run_id), opening["begin_key"]))
            try:
                # The shared service begins idempotently and reads a succeeded
                # receipt first. It never recollects an uncertain committed run.
                value = await refresh_original_forms(self.repository, user=self.user, session_id="",
                    source_key=self.source_key, record_keys=opening["record_keys"],
                    begin_key=opening["begin_key"], impact=self.impact_graph.resolve("import", "source_rows"),
                    operation_id=operation, diagnostics_id=operation, capture_id=progress["capture_id"],
                    scheduled_original_forms=capability)
            except (ConnectionError, OperationalError, InterfaceError):
                value = await self.committed_chunk(capability)
                if value is None:
                    raise
            except ValueError as exc:
                if str(exc) not in {"original_form_capture_expired", "original_form_capture_source_changed"}:
                    raise
                # Only a known failed, never committed attempt may receive a
                # fresh begin key. This is bounded; permission failures escape.
                async with self.repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await self.active(cur, claim)
                        await cur.execute("select state from business_source_refresh_runs where org_id=%s "
                            "and user_id=%s and source_key=%s and begin_key=%s",
                            (self.user.org_id, self.user.user_id, self.source_key, opening["begin_key"]))
                        saved = await cur.fetchone()
                        if not saved or saved["state"]["status"] != "failed" or opening["attempt"] >= 1:
                            raise
                        opening["attempt"] += 1
                        opening["begin_key"] = self.begin_key(claim, opening["index"], opening["attempt"])
                        progress["capture_id"] = ""
                        await self.save(cur, claim, progress)
                continue
            require_original_form_receipt(value["result"], opening["record_keys"])
            async with self.repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await capability.require_authorized(self.repository.source_refresh, user=self.user,
                        session_id="", source_key=self.source_key, cursor=cur)
                    lease = await self.repository.source_refresh._run(cur, self.user.org_id, self.source_key, value["run_id"])
                    if (lease.status != "succeeded" or lease.scheduled_authorization != capability.binding
                            or lease.source_batch_id != value["result"]["source_batch_id"]):
                        raise ValueError("scheduled_original_form_receipt_changed")
                    progress["chunks"].append({"index": opening["index"], "record_keys": opening["record_keys"],
                        "run_id": lease.run_id, "audit_id": lease.audit_id, "result": value["result"]})
                    progress.update(opening=None, capture_id=value.get("capture_id", ""))
                    await self.save(cur, claim, progress)

    def captured(self, claim, progress):
        return {"source_id": self.source_id, "claim_id": claim.claim_id, "batch_id": claim.run_id,
            "source_hash": digest(progress["chunks"]), "base_version": str(progress["scope"]["base_revision"]),
            "dependency_versions": {"scope_hash": progress["scope_hash"]}}

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        from .dependency_scopes import lock_source_import_inputs
        if (user != self.user or getattr(mark_published, "__self__", None) is not self.schedule
                or getattr(mark_published, "__func__", None) is not ApiSourceNightlySchedule.mark_published):
            raise ValueError("scheduled_original_form_publication_unbound")
        progress = await self.plan(claim)
        if progress["opening"] is not None or captured != self.captured(claim, progress) or receipt != _receipt(claim, captured):
            raise ValueError("scheduled_original_form_incomplete")
        async with self.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await lock_source_import_inputs(cur, org_id=user.org_id)
                await self.active(cur, claim)
                slot = await self.schedule._locked_claim(cur, claim, user.org_id)
                if slot["progress"] != progress:
                    raise ValueError("scheduled_original_form_progress_changed")
                proof, _identities, _remainder = await read_source_state(cur, self.source_key, user.org_id)
                if proof != progress_source_proof(progress):
                    raise SourceQualificationError("scheduled_original_form_source_changed")
                pending = [key for chunk in progress["chunks"]
                           for key in receipt_state(chunk["result"])["pending_binding_keys"]]
                progress["pending_binding_keys"] = sorted(pending)
                await self.save(cur, claim, progress)
                if pending:
                    return {"status": "pending", "pending_binding": len(pending)}
                await mark_published(cur, claim, user=user, receipt=receipt)
        return {"status": "published"}

    async def reconcile_pending(self):
        """Consume only persisted refresh receipts, under the same current actor."""
        from .compute_projection_jobs import run_compute_projection_jobs
        from .job_control import PostgresJobRuntimeControl

        async with self.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await self.active(cur, None)
                await cur.execute("select slot.* from business_api_source_schedule_slots slot "
                    "join business_api_source_schedule_configs config using(org_id,source_id) "
                    "where slot.org_id=%s and slot.source_id=%s and slot.config_revision=config.config_revision "
                    "and config.enabled and config.publish_enabled and exists (select 1 "
                    "from jsonb_array_elements(coalesce(slot.progress->'chunks','[]')) chunk, "
                    "jsonb_array_elements(chunk->'result'->'queued_jobs') queued "
                    "join business_compute_jobs job on job.job_id=queued->>'job_id' where job.status<>'succeeded') "
                    "order by slot.created_at limit 16", (self.user.org_id, self.source_id))
                slots = await cur.fetchall()
        self.last_compute = {"status": "succeeded", "jobs": []}
        for slot in slots:
            claim = SourceClaim(self.source_id, slot["slot_date"], slot["config_revision"], slot["generation"],
                                str(slot["claim_id"]), str(slot["run_id"]))
            for chunk in (slot.get("progress") or {}).get("chunks", []):
                result = chunk["result"]
                for queued in result["queued_jobs"]:
                    async def authorize(cur, job, chunk=chunk, result=result, queued=queued, claim=claim):
                        # A committed chunk remains a real job owner even if
                        # later capture failed. This cannot authorize new source
                        # writes: validate the current config and saved chunk,
                        # original mutation and job identity instead of inventing
                        # a live source claim or a session for completed work.
                        await self.active(cur, None)
                        if queued["job_type"] not in self.impact_graph.resolve("import", "source_rows").compute_jobs:
                            raise ValueError("scheduled_original_form_compute_owner_changed")
                        await cur.execute("select slot.progress from business_api_source_schedule_slots slot "
                            "join business_api_source_schedule_configs config using(org_id,source_id) "
                            "where slot.org_id=%s and slot.source_id=%s and slot.run_id=%s "
                            "and slot.config_revision=%s and config.config_revision=slot.config_revision "
                            "for update of slot", (self.user.org_id, self.source_id, claim.run_id, claim.config_revision))
                        owned = await cur.fetchone()
                        progress = owned["progress"] if owned else {}
                        scope = progress.get("scope") or {}
                        if (progress.get("protocol") != PROTOCOL or digest(scope) != progress.get("scope_hash")
                                or scope.get("user_id") != self.user.user_id or scope.get("run_id") != claim.run_id
                                or scope.get("source_key") != self.source_key or chunk not in progress.get("chunks", [])):
                            raise ValueError("scheduled_original_form_compute_owner_changed")
                        await cur.execute("select state from business_source_refresh_runs where run_id=%s and org_id=%s and user_id=%s",
                            (chunk["run_id"], self.user.org_id, self.user.user_id))
                        saved = await cur.fetchone()
                        binding = (saved["state"].get("scheduled_authorization") or {}) if saved else {}
                        if (not saved or saved["state"]["status"] != "succeeded"
                                or saved["state"]["audit_id"] != chunk["audit_id"]
                                or saved["state"]["source_batch_id"] != result["source_batch_id"]
                                or binding.get("protocol") != PROTOCOL or binding.get("source_id") != self.source_id
                                or binding.get("run_id") != claim.run_id or binding.get("config_revision") != claim.config_revision
                                or binding.get("scope_hash") != progress["scope_hash"]
                                or binding.get("record_keys") != chunk["record_keys"] or binding.get("index") != chunk["index"]
                                or job is not None and (job["job_id"] != queued["job_id"]
                                    or job["audit_id"] != chunk["audit_id"]
                                    or job["operation_id"] != result["operation_id"]
                                    or job["diagnostics_id"] != result["diagnostics_id"])):
                            raise ValueError("scheduled_original_form_compute_owner_changed")
                        await cur.execute("select * from business_mutations where audit_id=%s and user_id=%s "
                            "and entity_type='source_rows' and entity_id=%s and operation='import'",
                            (chunk["audit_id"], self.user.user_id, self.source_key))
                        mutation = await cur.fetchone()
                        if not mutation:
                            raise ValueError("scheduled_original_form_compute_owner_changed")
                        actual = await self.repository._source_import_response_from_row(cur, mutation)
                        if actual.model_dump(mode="json") != result:
                            raise ValueError("scheduled_original_form_compute_owner_changed")
                    saved_job = await self.repository.get_compute_job(queued["job_id"], user=self.user)
                    if saved_job.status in {"succeeded", "done"}:
                        continue
                    async with self.repository._pool.connection() as conn:
                        ran = await run_compute_projection_jobs(conn, max_jobs=1, target_job_ids=(queued["job_id"],),
                            worker_id="original-forms-" + self.source_id,
                            control=PostgresJobRuntimeControl(self.repository._pool), authorize_job=authorize)
                    self.last_compute["jobs"].append(ran.model_dump())
                    if ran.completed != 1:
                        self.last_compute["status"] = "pending"
                        break
        return self.last_compute


async def queue_original_form_followup(repository, cur, *, body, user, response):
    """Same source commit, same scheduler; no collector is run in the transaction."""
    if not response.business_changed or os.environ.get(RUNTIME_FEATURE, "0") != "1":
        return
    adapters = getattr(repository, "original_form_adapters", None)
    adapter = adapters.get(body.source_key) if type(adapters) is dict else None
    if type(adapter) is not OriginalFormImportAdapter or adapter.repository is not repository:
        return
    actor = await adapter.schedule.configured_import_actor(adapter.source_id, cursor=cur)
    if actor is None:
        return
    await adapter.schedule.require_backend_import_authorization(adapter.source_id, user=actor, cursor=cur)
    await cur.execute("select config_revision,time_zone from business_api_source_schedule_configs where org_id=%s and source_id=%s",
                      (user.org_id, adapter.source_id))
    config = await cur.fetchone()
    run_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "original-forms:" + response.source_batch_id))
    origin = {"source_batch_id": response.source_batch_id, "operation_id": response.operation_id,
              "source_key": body.source_key, "configured_by": actor.user_id}
    await cur.execute("insert into business_api_source_schedule_slots(org_id,source_id,run_id,slot_date,config_revision,"
        "state,generation,claim_id,lease_until,trigger_key,trigger_kind,request_hash,requested_by,actor_session_id,progress) "
        "values(%s,%s,%s,(clock_timestamp() at time zone %s)::date,%s,'ready',0,%s,clock_timestamp(),"
        "%s,'request',%s,%s,%s,%s) on conflict(org_id,source_id,trigger_key) do nothing",
        (user.org_id, adapter.source_id, run_id, config["time_zone"], config["config_revision"], str(uuid.uuid4()),
         "source-import:" + response.source_batch_id, digest(origin), user.user_id, body.actor_session_id,
         Jsonb({"source_import": origin})))


class OriginalFormScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time_zone: str
    local_time: time
    expected_config_revision: int = Field(ge=0, strict=True)
    protocol: Literal["source-config-original-forms-v1"]
    mode: Literal["refresh_existing_original_forms"]


def install_original_form_runtime(app, authenticate):
    if os.environ.get(RUNTIME_FEATURE, "0") != "1":
        return
    if any(os.environ.get(name, "0") != "1" for name in (
            "BUSINESS_API_LARK_API_SYNC_ENABLED", "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED",
            "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED")):
        raise RuntimeError("original_form_publication_gate_required")
    authorizer = app.state.scheduled_original_import_authorizer
    if getattr(authorizer, "__func__", None) is not ApiSourceNightlySchedule.require_backend_import_authorization:
        raise RuntimeError("original_form_schedule_unwired")
    schedule = authorizer.__self__
    repository = app.state.repository
    adapters = {SOURCES[sid]: OriginalFormImportAdapter(repository, schedule, sid, app.state.impact_graph) for sid in SOURCES}
    repository.original_form_adapters = adapters
    workers, tasks = {}, {}
    stop = asyncio.Event()
    for adapter in adapters.values():
        workers[adapter.source_id] = ApiSourceNightlyWorker(repository, user=None, source_id=adapter.source_id,
            schedule=schedule, collector=adapter.collect, publisher=adapter.publish,
            actor_resolver=adapter.resolve_actor, reconcile=adapter.reconcile_pending)

    async def start():
        if not await repository.source_refresh.available():
            raise RuntimeError("original_form_refresh_schema_unavailable")
        for sid, worker in workers.items():
            tasks[sid] = asyncio.create_task(worker.run(stop), name="api-original-forms-" + sid)

    async def shutdown():
        stop.set()
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)

    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    router = APIRouter(prefix="/api-sources/{source_id}/original-forms/nightly", tags=["original-form-schedule"])

    async def authority(source_id, request, user):
        if source_id not in workers:
            raise HTTPException(404, detail={"code": "original_form_source_invalid"})
        session = await require_original_import_config_authority(app, user=user, source_id=source_id,
            session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))
        return workers[source_id], adapters[SOURCES[source_id]], session

    @router.get("")
    async def status(source_id: str, request: Request, user=Depends(authenticate)):
        worker, adapter, _session = await authority(source_id, request, user)
        result = await schedule.status(source_id, user=user)
        result.update(worker_result=worker.last_result, compute=adapter.last_compute,
                      scope="existing_source_rows_only")
        return result

    @router.put("")
    async def configure(source_id: str, body: OriginalFormScheduleConfig, request: Request, user=Depends(authenticate)):
        _worker, _adapter, session = await authority(source_id, request, user)
        if body.enabled and (source_id not in tasks or tasks[source_id].done()):
            raise HTTPException(503, detail={"code": "original_form_worker_not_running"})
        try:
            await schedule.configure(source_id, user=user, enabled=body.enabled, time_zone=body.time_zone,
                local_time=body.local_time, expected_config_revision=body.expected_config_revision,
                bind_import_actor=True, actor_session_id=session)
        except ValueError as exc:
            raise HTTPException(409, detail={"code": "original_form_configuration_rejected"}) from exc
        return await schedule.status(source_id, user=user)

    app.include_router(router)

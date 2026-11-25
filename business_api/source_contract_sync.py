"""Default-off SFH upserts using the existing source worker and durable importer."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .api_source_nightly_schedule import (
    ApiSourceNightlySchedule,
    require_original_import_config_authority,
)
from .api_source_nightly_worker import (
    ApiSourceNightlyWorker,
    OriginalMasterImportAdapter,
    SourceQualificationError,
)
from .file_imports import ParsedImportFile
from .source_contract_authorization import (
    COMPUTE_JOBS,
    IMPORT_TYPE,
    RUNTIME_FEATURE,
    SOURCE_ID,
    ScheduledSourceContractImport,
    require_schedule_binding,
    source_binding,
)
from .source_contract_import import (
    PROTOCOL,
    SOURCE_KIND,
    capture_receipt_payload,
    parse_capture_manifest,
)


async def capture_source_contracts(_source_id):
    """Read the registered entire table, retaining complete pages and schema proof."""
    from costflow.integrations.lark_api_registry import registered_sources
    from costflow.integrations.lark_live_capture import LarkLiveCapture
    from costflow.integrations.lark_read_transport import LarkReadTransport

    if _source_id != SOURCE_ID:
        raise SourceQualificationError("source_contract_capture_target_invalid")
    source = next(s for s in registered_sources() if s.source_id == SOURCE_ID)
    records = []

    async def page(_number, _cursor, envelope, _receipt):
        records.extend({"record_id": r["record_id"], "fields": r["fields"]}
                       for r in envelope["data"]["items"])

    async with LarkReadTransport() as transport:
        _, schema, receipt, _ = await LarkLiveCapture(transport).base(source, page)
    manifest = {"schema": PROTOCOL, "mode": "upsert", "capture": {
        "schema": schema, "records": records, "capture": capture_receipt_payload(receipt)}}
    parse_capture_manifest(manifest)
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
    return {"payload": payload, "filename": "sfh-contracts.json",
            "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}


class SourceContractImportAdapter(OriginalMasterImportAdapter):
    """Reuse claim, preview, immutable upload, confirmation, receipt and job recovery."""

    def __init__(self, app):
        authorizer = app.state.scheduled_original_import_authorizer
        schedule = getattr(authorizer, "__self__", None)
        require_schedule_binding(schedule, app.state.repository)
        if getattr(authorizer, "__func__", None) is not ApiSourceNightlySchedule.require_backend_import_authorization:
            raise ValueError("source_contract_scheduled_authorization_denied")
        super().__init__(app.state.repository, user=None, source_id=SOURCE_ID,
            import_service=app.state.secure_import_service, session_checker=app.state.session_checker,
            actor_session_id="", capture_excel=capture_source_contracts,
            verify_preview=self._verify_preview, impact_graph=app.state.impact_graph,
            schedule=schedule, scheduled_authorizer=authorizer)

    def _verify_run(self, claim, row):
        from .secure_file_imports import _verify_durable_preview_binding
        request = super()._verify_run(claim, row)
        parsed = ParsedImportFile(**dict(row.get("parsed_state") or {}))
        _verify_durable_preview_binding(row, parsed=parsed)
        if (parsed.import_type != IMPORT_TYPE or parsed.entity_type != IMPORT_TYPE
                or parsed.source_kind != SOURCE_KIND or parsed.source_key != SOURCE_ID
                or parsed.source_metadata.get("mode") != "upsert" or parsed.rows_skipped
                or not parsed.rows or request.column_mapping is not None):
            raise SourceQualificationError("source_contract_scheduled_upsert_required")
        return request

    async def _verify_preview(self, *, claim, run, cursor=None):
        request = self._verify_run(claim, run)
        await self._active(claim=claim, request=request, cursor=cursor)
        report = run.get("preview_report") or {}
        if report.get("rows") != len(run["parsed_state"]["rows"]):
            raise SourceQualificationError("source_contract_preview_changed")
        return True

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if (getattr(mark_published, "__self__", None) is not self.schedule
                or getattr(mark_published, "__func__", None) is not ApiSourceNightlySchedule.mark_published):
            raise SourceQualificationError("source_contract_publication_binding_invalid")
        return await super().publish(claim=claim, captured=captured, receipt=receipt,
                                     user=user, mark_published=mark_published)

    def _apply_options(self, claim, request, run, parsed):
        return {"scheduled_contract_import": ScheduledSourceContractImport(
            self.schedule, request, claim, run.run_id, run.apply_claim_id)}

    def _impact(self, entity_type):
        if entity_type != IMPORT_TYPE:
            raise SourceQualificationError("source_contract_import_type_changed")
        return super()._impact(entity_type).model_copy(update={"compute_jobs": list(COMPUTE_JOBS)})

    @staticmethod
    def _job_ids(result, allowed_types):
        import re
        jobs = result.get("queued_jobs")
        if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
            raise SourceQualificationError("api_original_file_jobs_unverified")
        ids = tuple(job.get("job_id", "") for job in jobs)
        if (len(ids) != len(set(ids))
                or any(type(value) is not str or not re.fullmatch(r"[a-f0-9]{32}", value) for value in ids)
                or not {job.get("job_type") for job in jobs}.issubset(allowed_types)
                or result.get("business_changed") is False and jobs):
            raise SourceQualificationError("api_original_file_jobs_unverified")
        return ids


class ContractScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time_zone: str
    local_time: time
    expected_config_revision: int = Field(ge=0, strict=True)
    import_protocol: Literal["costflow.source-contract-import.v1"]
    mode: Literal["upsert"]


class ContractRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


def install_source_contract_runtime(app, authenticate):
    """Add SFH to the existing source scheduling infrastructure, without enabling it."""
    app.state.source_contract_worker = None
    app.state.source_contract_task = None
    if os.environ.get(RUNTIME_FEATURE, "0") != "1":
        return
    if any(os.environ.get(name, "0") != "1" for name in (
            "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED", "BUSINESS_API_LARK_API_SYNC_ENABLED",
            "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED")):
        raise RuntimeError("source_contract_publication_gate_required")
    adapter = SourceContractImportAdapter(app)
    worker = ApiSourceNightlyWorker(app.state.repository, user=None, source_id=SOURCE_ID,
        collector=adapter.collect, publisher=adapter.publish, schedule=adapter.schedule,
        actor_resolver=adapter.resolve_actor, reconcile=adapter.reconcile_pending)
    app.state.source_contract_worker = worker
    stop = asyncio.Event()

    async def start():
        if app.state.source_contract_task is not None:
            raise RuntimeError("source_contract_worker_already_started")
        from .source_schedule_schema import require_schema_ready

        async with app.state.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await require_schema_ready(cur)
        app.state.source_contract_task = asyncio.create_task(worker.run(stop), name="api-source-sfh-contracts")

    async def shutdown():
        stop.set()
        task = app.state.source_contract_task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    router = APIRouter(prefix="/api-sources/sfh-contracts/nightly", tags=["api-source-contracts"])

    async def active_session(request, user):
        return await require_original_import_config_authority(app, user=user, source_id=SOURCE_ID,
            session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))

    def require_running():
        task = app.state.source_contract_task
        if task is None or task.done():
            raise HTTPException(503, detail={"code": "source_contract_worker_not_running"})

    @router.get("")
    async def status(request: Request, user=Depends(authenticate)):
        await active_session(request, user)
        result = await worker.schedule.status(SOURCE_ID, user=user)
        task = app.state.source_contract_task
        result["worker_state"] = "not_started" if task is None else "stopped" if task.done() else "running"
        result["worker_result"] = worker.last_result
        result["compute"] = adapter.last_compute
        return result

    @router.put("")
    async def configure(body: ContractScheduleConfig, request: Request, user=Depends(authenticate)):
        session = await active_session(request, user)
        if body.enabled:
            require_running()
        try:
            await worker.schedule.configure(SOURCE_ID, user=user, enabled=body.enabled,
                time_zone=body.time_zone, local_time=body.local_time,
                expected_config_revision=body.expected_config_revision,
                bind_import_actor=True, actor_session_id=session)
        except ValueError as exc:
            raise HTTPException(409, detail={"code": "source_contract_configuration_rejected"}) from exc
        return await worker.schedule.status(SOURCE_ID, user=user)

    @router.post("/runs", status_code=202)
    async def request_update(body: ContractRunRequest, request: Request, user=Depends(authenticate)):
        session = await active_session(request, user)
        require_running()
        actor = await adapter.resolve_actor()
        if actor is None:
            raise HTTPException(409, detail={"code": "source_contract_not_configured"})
        await worker.schedule.require_backend_import_authorization(SOURCE_ID, user=actor)
        return await worker.schedule.request_update(SOURCE_ID, str(body.request_id), user=actor,
            requested_by=user, actor_session_id=session)

    @router.get("/runs/{request_id}")
    async def run_status(request_id: UUID, request: Request, user=Depends(authenticate)):
        await active_session(request, user)
        result = await worker.schedule.lookup_run(SOURCE_ID, str(request_id), user=user)
        if result is None:
            raise HTTPException(404, detail={"code": "api_source_run_not_found"})
        return result

    app.include_router(router)

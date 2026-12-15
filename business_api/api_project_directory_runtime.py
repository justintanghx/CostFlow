"""Default-off product entry for the complete project directory and its output jobs."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.errors import LockNotAvailable, QueryCanceled
from pydantic import BaseModel, ConfigDict, Field

from .api_project_directory_capture import capture_project_directory
from .api_project_directory_publication import ProjectDirectoryWorkerAdapter
from .api_source_nightly_worker import FEATURE, ApiSourceNightlyWorker, SourceRetryableError
from .api_source_nightly_schedule import (
    ApiSourceNightlySchedule, ORIGINAL_IMPORT_DENIED, require_original_import_config_authority,
)
from .postgres_repository import PostgresBusinessRepository

ENABLED = "BUSINESS_API_PROJECT_DIRECTORY_RUNTIME_ENABLED"
SOURCE = "project_master"
LOG = logging.getLogger(__name__)


class ProjectRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class ProjectScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time_zone: str
    local_time: time
    expected_config_revision: int | None = Field(default=None, ge=0, strict=True)


async def _run_enabled_tick(worker, adapter):
    """Retry durable financial work even when this tick's capture fails."""
    try:
        await worker.run_once()
    except asyncio.CancelledError:
        raise
    except (SourceRetryableError, LockNotAvailable, QueryCanceled, TimeoutError) as exc:
        LOG.warning("project_directory_source_tick_failed error_type=%s",
                    type(exc).__name__)
    if os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_SOURCE_ONLY", "0") == "1":
        return
    try:
        await adapter.reconcile_pending()
    except ValueError as exc:
        if str(exc) != "api_project_directory_source_not_initialized":
            raise



def _configured_initial_bindings():
    """Read only the hash-bound, operator-deployed bootstrap configuration."""
    import hashlib
    import json
    from pathlib import Path

    path = os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_INITIAL_BINDINGS_FILE", "")
    expected = os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_INITIAL_BINDINGS_SHA256", "")
    if not path and not expected:
        return None
    if (not path or len(expected) != 64
            or any(char not in "0123456789abcdef" for char in expected)):
        raise RuntimeError("api_project_directory_initial_binding_config_invalid")
    payload = Path(path).read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        raise RuntimeError("api_project_directory_initial_binding_config_changed")
    value = json.loads(payload)
    if (not isinstance(value, dict) or set(value) != {"source_version", "entries"}
            or not isinstance(value["source_version"], str)
            or not isinstance(value["entries"], list)):
        raise RuntimeError("api_project_directory_initial_binding_config_invalid")
    # Each source identity, target UID, revision and values is checked again by
    # the original preview and locked apply transaction; a different capture
    # never inherits these review decisions.
    return value

def install_project_directory_runtime(app, authenticate, *, packet_fetcher=None, initial_bindings=None):
    """Register authenticated status and two bounded ticks only when opted in."""
    app.state.project_directory_worker = None
    app.state.project_directory_task = None
    app.state.project_directory_shutdown = None
    if os.environ.get(ENABLED, "0") != "1":
        return
    if not isinstance(app.state.repository, PostgresBusinessRepository):
        raise RuntimeError("api_project_directory_postgres_required")
    if (os.environ.get(FEATURE, "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"):
        raise RuntimeError("api_project_directory_publication_gate_required")
    authorizer = getattr(app.state, "scheduled_original_import_authorizer", None)
    schedule = getattr(authorizer, "__self__", None)
    if (not isinstance(schedule, ApiSourceNightlySchedule)
            or getattr(authorizer, "__func__", None) is not ApiSourceNightlySchedule.require_backend_import_authorization
            or schedule.repository is not app.state.repository
            or schedule.pool is not app.state.repository._pool):
        raise RuntimeError("api_project_directory_current_identity_unwired")
    # Project-only installation must not depend on the vendor factory having run.
    # Reuse its fresh registered Wiki resolver without relaxing identity checks.
    from .api_source_nightly_worker import resolve_registered_master
    if schedule.registered_master_resolver is None:
        schedule.registered_master_resolver = resolve_registered_master
    if initial_bindings is None:
        initial_bindings = _configured_initial_bindings()

    async def registered_packet(claim):
        return await capture_project_directory(claim, pool=app.state.repository._pool)

    adapter = ProjectDirectoryWorkerAdapter(
        app.state.repository, user=None,
        fetch_packet=packet_fetcher or registered_packet, schedule=schedule,
        initial_bindings=initial_bindings,import_service=app.state.secure_import_service,
        session_checker=app.state.session_checker,impact_graph=app.state.impact_graph)
    worker = ApiSourceNightlyWorker(
        app.state.repository, user=None, source_id=SOURCE,
        collector=adapter.collect, publisher=adapter.publish,
        schedule=schedule)
    app.state.project_directory_worker = worker
    stop = asyncio.Event()

    async def loop():
        while not stop.is_set():
            try:
                actor = await adapter.resolve_actor()
                worker.user = actor
                state = await worker.schedule.status(SOURCE, user=actor) if actor is not None else {}
                config = state.get("config") or {}
                if config.get("enabled") and config.get("publish_enabled"):
                    await _run_enabled_tick(worker, adapter)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A failed output job leaves the old output readable and a
                # durable pending state. The next tick retries that state.
                LOG.warning("project_directory_tick_failed error_type=%s",
                            type(exc).__name__)
            if os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_SOURCE_ONLY","0")!="1":
                try:
                    await adapter.reconcile_review_jobs()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    LOG.warning("project_directory_review_jobs_failed error_type=%s",type(error).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except TimeoutError:
                pass

    async def start():
        if app.state.project_directory_task is not None:
            raise RuntimeError("api_project_directory_already_started")
        app.state.project_directory_task = asyncio.create_task(
            loop(), name="api-project-directory-nightly")

    async def shutdown():
        stop.set()
        task = app.state.project_directory_task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.state.project_directory_shutdown = shutdown
    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    @app.get("/read-models/project-directory-financial-status")
    async def financial_status(request_user=Depends(authenticate)):
        return await adapter.publication.financial_status(user=request_user)

    router = APIRouter(prefix="/api-sources/project-master/nightly",
                       tags=["api-source-project"])

    def require_admin(request_user):
        if request_user.org_id != "local" or request_user.role not in {"admin", "super_admin"}:
            raise HTTPException(403, detail={"code": "api_project_directory_nightly_forbidden"})

    @router.get("")
    async def status(request: Request, request_user=Depends(authenticate)):
        require_admin(request_user)
        schedule = await worker.schedule.status(SOURCE, user=request_user)
        task = request.app.state.project_directory_task
        schedule["worker_state"] = (
            "not_started" if task is None else "running" if not task.done()
            else "stopped" if task.cancelled() or task.exception() is None else "failed")
        schedule["financial"] = await adapter.publication.financial_status(user=request_user)
        schedule["pending_review"] = await adapter.publication.pending_reviews(user=request_user)
        schedule["actionable_review_count"]=sum(item["actionable"] for item in schedule["pending_review"])
        return schedule

    @router.post("/runs", status_code=202)
    async def request_update(body: ProjectRunRequest, request: Request,
                             request_user=Depends(authenticate)):
        require_admin(request_user)
        task = request.app.state.project_directory_task
        if task is None or task.done():
            raise HTTPException(503, detail={"code": "api_project_directory_worker_not_running"})
        session = await require_original_import_config_authority(request.app, user=request_user,
            source_id=SOURCE, session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))
        actor = await adapter.resolve_actor()
        if actor is None:
            raise HTTPException(409, detail={"code": "api_project_directory_configured_actor_missing"})
        try:
            return await worker.schedule.request_update(SOURCE, str(body.request_id),
                user=actor, requested_by=request_user, actor_session_id=session)
        except ValueError as error:
            if error.args == (ORIGINAL_IMPORT_DENIED,):
                raise HTTPException(403, detail={"code": ORIGINAL_IMPORT_DENIED}) from None
            if error.args in (("api_source_run_identity_conflict",),
                              ("api_source_schedule_config_changed",)):
                raise HTTPException(409, detail={"code": error.args[0]}) from None
            raise

    @router.get("/runs/{request_id}")
    async def run_status(request_id: UUID, request: Request,
                         request_user=Depends(authenticate)):
        require_admin(request_user)
        await require_original_import_config_authority(request.app, user=request_user,
            source_id=SOURCE, session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))
        result = await worker.schedule.lookup_run(SOURCE, str(request_id), user=request_user)
        if result is None:
            raise HTTPException(404, detail={"code": "api_source_run_not_found"})
        return result

    @router.put("")
    async def configure(body: ProjectScheduleConfig, request: Request,
                        request_user=Depends(authenticate)):
        require_admin(request_user)
        task = request.app.state.project_directory_task
        if body.enabled and (task is None or task.done()):
            raise HTTPException(503, detail={"code": "api_project_directory_worker_not_running"})
        session = await require_original_import_config_authority(request.app, user=request_user,
            source_id=SOURCE, session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))
        try:
            await worker.schedule.configure(
                SOURCE, user=request_user, enabled=body.enabled,
                time_zone=body.time_zone, local_time=body.local_time,
                expected_config_revision=body.expected_config_revision,
                bind_import_actor=True, actor_session_id=session)
        except ValueError as error:
            if error.args == ("api_source_schedule_config_revision_changed",):
                raise HTTPException(409, detail={"code": error.args[0]}) from None
            raise
        return await worker.schedule.status(SOURCE, user=request_user)

    @router.post("/reviews/{origin_run_id}/preview")
    async def review_preview(origin_run_id: UUID, request: Request, request_user=Depends(authenticate)):
        require_admin(request_user)
        try:body=await request.json()
        except ValueError:
            raise HTTPException(422,detail={"code":"api_project_directory_review_invalid"}) from None
        if not isinstance(body,dict) or set(body)!={"request_id","entries"} or not isinstance(body["entries"],list):
            raise HTTPException(422,detail={"code":"api_project_directory_review_invalid"})
        try:request_id=UUID(body["request_id"])
        except (ValueError,TypeError,AttributeError):
            raise HTTPException(422,detail={"code":"api_project_directory_review_invalid"}) from None
        session=await require_original_import_config_authority(request.app,user=request_user,source_id=SOURCE,
            session_id=request.headers.get("X-CostFlow-Actor-Session-Id",""))
        try:
            return await adapter.publication.review_preview(service=adapter.service,user=request_user,
                actor_session_id=session,origin_run_id=origin_run_id,request_id=request_id,entries=body["entries"])
        except KeyError:
            raise HTTPException(404,detail={"code":"api_project_directory_review_not_found"}) from None
        except PermissionError:
            raise HTTPException(403,detail={"code":"api_project_directory_review_forbidden"}) from None
        except (ValueError,RuntimeError) as error:
            code=str(error) if str(error).startswith("api_project_directory_") else "api_project_directory_review_conflict"
            raise HTTPException(409,detail={"code":code}) from None

    @router.post("/reviews/{review_run_id}/confirm")
    async def review_confirm(review_run_id: UUID, request: Request, request_user=Depends(authenticate)):
        require_admin(request_user)
        try:body=await request.json()
        except ValueError:
            raise HTTPException(422,detail={"code":"api_project_directory_review_invalid"}) from None
        if (not isinstance(body,dict) or set(body)!={"preview_token","base_revision"} or type(body["base_revision"]) is not int
                or not isinstance(body["preview_token"],str)):
            raise HTTPException(422,detail={"code":"api_project_directory_review_invalid"})
        session=await require_original_import_config_authority(request.app,user=request_user,source_id=SOURCE,
            session_id=request.headers.get("X-CostFlow-Actor-Session-Id",""))
        try:
            return await adapter.publication.review_confirm(service=adapter.service,user=request_user,
                actor_session_id=session,run_id=review_run_id,token=body["preview_token"],base_revision=body["base_revision"])
        except KeyError:
            raise HTTPException(404,detail={"code":"api_project_directory_review_not_found"}) from None
        except PermissionError:
            raise HTTPException(403,detail={"code":"api_project_directory_review_forbidden"}) from None
        except (ValueError,RuntimeError) as error:
            code=str(error) if str(error).startswith("api_project_directory_") else "api_project_directory_review_conflict"
            raise HTTPException(409,detail={"code":code}) from None

    app.include_router(router)

"""Default-off product entry for the complete project directory and its output jobs."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import time

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.errors import LockNotAvailable, QueryCanceled
from pydantic import BaseModel, ConfigDict, Field

from .api_project_directory_capture import capture_project_directory
from .api_project_directory_publication import ProjectDirectoryWorkerAdapter
from .api_project_directory_read_status import mount_financial_status_route
from .api_source_nightly_worker import FEATURE, ApiSourceNightlyWorker, SourceRetryableError
from .models import UserContext
from .postgres_repository import PostgresBusinessRepository

ENABLED = "BUSINESS_API_PROJECT_DIRECTORY_RUNTIME_ENABLED"
SOURCE = "project_master"
LOG = logging.getLogger(__name__)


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


def install_project_directory_runtime(app, authenticate, *, packet_fetcher=None):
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
    user = UserContext(user_id="api-source-nightly:project-master",
                       role="super_admin", org_id="local")
    adapter = ProjectDirectoryWorkerAdapter(
        app.state.repository, user=user,
        fetch_packet=packet_fetcher or capture_project_directory)
    worker = ApiSourceNightlyWorker(
        app.state.repository, user=user, source_id=SOURCE,
        collector=adapter.collect, publisher=adapter.publish)
    app.state.project_directory_worker = worker
    stop = asyncio.Event()

    async def loop():
        while not stop.is_set():
            try:
                state = await worker.schedule.status(SOURCE, user=user)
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
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except TimeoutError:
                pass

    async def start():
        if app.state.project_directory_task is not None:
            raise RuntimeError("api_project_directory_already_started")
        await worker.schedule.status(SOURCE, user=user)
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
    mount_financial_status_route(app, require_user=authenticate)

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
        return schedule

    @router.put("")
    async def configure(body: ProjectScheduleConfig, request: Request,
                        request_user=Depends(authenticate)):
        require_admin(request_user)
        task = request.app.state.project_directory_task
        if body.enabled and (task is None or task.done()):
            raise HTTPException(503, detail={"code": "api_project_directory_worker_not_running"})
        try:
            await worker.schedule.configure(
                SOURCE, user=request_user, enabled=body.enabled,
                time_zone=body.time_zone, local_time=body.local_time,
                expected_config_revision=body.expected_config_revision)
        except ValueError as error:
            if error.args == ("api_source_schedule_config_revision_changed",):
                raise HTTPException(409, detail={"code": error.args[0]}) from None
            raise
        return await worker.schedule.status(SOURCE, user=request_user)

    app.include_router(router)

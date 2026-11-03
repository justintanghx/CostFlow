"""Default-off product clock and status for the complete Speed source."""

from __future__ import annotations

import asyncio
import os
from datetime import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from .api_source_nightly_schedule import ApiSourceNightlySchedule
from .api_source_nightly_worker import FEATURE
from .api_speed_source_nightly_binding import SOURCE, ConfiguredSpeedSourceWorker
from .postgres_repository import PostgresBusinessRepository

ENABLED = "BUSINESS_API_SPEED_SOURCE_RUNTIME_ENABLED"


class SpeedScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time_zone: str
    local_time: time


def _source_state(schedule: dict) -> str:
    """Present the durable business slot, never a technical Speed table."""
    config = schedule.get("config")
    if config is None:
        return "unconfigured"
    if not config.get("enabled") or not config.get("publish_enabled"):
        return "disabled"
    slot = schedule.get("latest_slot") or {}
    if slot and slot.get("config_revision") != config.get("config_revision"):
        return "waiting"
    return {
        "running": "running",
        "published": "succeeded",
        "failed": "failed",
    }.get(slot.get("state"), "waiting")


def install_speed_source_nightly_runtime(app, authenticate, *, transport=None):
    """Register one Speed clock without starting capture until configured."""
    app.state.speed_source_nightly_worker = None
    app.state.speed_source_nightly_task = None
    app.state.speed_source_nightly_shutdown = None
    if os.environ.get(ENABLED, "0") != "1":
        return
    if not isinstance(app.state.repository, PostgresBusinessRepository):
        raise RuntimeError("api_speed_nightly_postgres_required")
    if (os.environ.get(FEATURE, "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"):
        raise RuntimeError("api_speed_nightly_publication_gate_required")
    authorizer = getattr(app.state, "scheduled_original_import_authorizer", None)
    schedule = getattr(authorizer, "__self__", None)
    if (not isinstance(schedule, ApiSourceNightlySchedule)
            or getattr(authorizer, "__func__", None) is not ApiSourceNightlySchedule.require_backend_import_authorization
            or schedule.repository is not app.state.repository
            or schedule.pool is not app.state.repository._pool
            or schedule.pool is not getattr(app.state, "async_postgres_pool", None)
            or not callable(schedule.current_actor_resolver)):
        raise RuntimeError("api_speed_backend_identity_unwired")
    worker = ConfiguredSpeedSourceWorker(app.state.repository, app=app, transport=transport, schedule=schedule)
    app.state.speed_source_nightly_worker = worker
    stop = asyncio.Event()

    async def start():
        if app.state.speed_source_nightly_task is not None:
            raise RuntimeError("api_speed_nightly_already_started")
        app.state.speed_source_nightly_task = asyncio.create_task(
            worker.run(stop, poll_seconds=60), name="api-speed-source-nightly")

    async def shutdown():
        stop.set()
        task = app.state.speed_source_nightly_task
        if task is not None:
            try:
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True), timeout=10)
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.state.speed_source_nightly_shutdown = shutdown
    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    router = APIRouter(prefix="/api-sources/speed-lark/nightly",
                       tags=["api-source-speed"])

    def require_admin(user):
        if user.org_id != "local" or user.role not in {"admin", "super_admin"}:
            raise HTTPException(403, detail={"code": "api_speed_nightly_forbidden"})

    async def response(request, user):
        schedule = await worker.schedule.status(SOURCE, user=user)
        task = request.app.state.speed_source_nightly_task
        schedule["source_state"] = _source_state(schedule)
        schedule["worker_state"] = (
            "not_started" if task is None else "running" if not task.done()
            else "stopped" if task.cancelled() or task.exception() is None else "failed")
        # The original durable import receipt/jobs own financial readiness.
        return schedule

    @router.get("")
    async def status(request: Request, user=Depends(authenticate)):
        require_admin(user)
        return await response(request, user)

    @router.put("")
    async def configure(body: SpeedScheduleConfig, request: Request,
                        user=Depends(authenticate)):
        require_admin(user)
        task = request.app.state.speed_source_nightly_task
        if body.enabled and (task is None or task.done()):
            raise HTTPException(503, detail={"code": "api_speed_nightly_worker_not_running"})
        await worker.schedule.configure(
            SOURCE, user=user, enabled=body.enabled,
            time_zone=body.time_zone, local_time=body.local_time, bind_import_actor=True)
        return await response(request, user)

    app.include_router(router)

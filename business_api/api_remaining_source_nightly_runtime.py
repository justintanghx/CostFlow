"""Default-off host wiring for Payment and four business source clocks.

Project, Vendor and Speed keep their existing installers. This uses the same
schedule and worker for the remaining sources; no new timer or scheduler.
"""

from __future__ import annotations

import asyncio
import os
from datetime import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from .api_business_source_capture import ROLES, ApiBusinessSourceCapturePublication
from .api_business_source_nightly_binding import build_business_source_worker
from .api_payment_source_nightly_binding import ConfiguredPaymentSourceWorker
from .api_source_nightly_schedule import ApiSourceNightlySchedule
from .api_source_nightly_worker import FEATURE
from .models import UserContext
from .postgres_repository import PostgresBusinessRepository

SOURCES = ("payment", "sfh_budget", "budget_directory",
           "sfh_contracts", "adu_contracts")
SOURCE_ENABLED = {
    source: f"BUSINESS_API_{source.upper()}_SOURCE_RUNTIME_ENABLED"
    for source in SOURCES
}


class SourceScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time_zone: str
    local_time: time


def install_remaining_source_nightly_runtime(app, authenticate, *,
                                             payment_transport=None,
                                             verified_packet_fetchers=None):
    """Register source clocks; all production paths stay off by default.

    A per-role trusted fetcher must deliver a verified complete packet with
    every raw member classified. A source starts only when its own switch is
    on and its capture dependency is wired. Other sources remain independent.
    """
    app.state.remaining_source_nightly_workers = {}
    app.state.remaining_source_nightly_tasks = {}
    app.state.remaining_source_nightly_stop = None
    app.state.remaining_source_nightly_shutdown = None
    app.state.remaining_source_nightly_unwired = ()
    requested = tuple(source for source in SOURCES
                      if os.environ.get(SOURCE_ENABLED[source], "0") == "1")
    if not requested:
        return
    fetchers = verified_packet_fetchers
    if fetchers is None:
        sealed_root = os.environ.get("BUSINESS_API_LARK_LIVE_SEAL_ROOT", "").strip()
        if sealed_root:
            from pathlib import Path

            from .api_business_live_capture import live_four_role_fetchers
            fetchers = live_four_role_fetchers(
                app.state.repository, sealed_root=Path(sealed_root))
    fetchers = fetchers or {}
    wired = tuple(source for source in requested
                  if source == "payment" or callable(fetchers.get(source)))
    app.state.remaining_source_nightly_unwired = tuple(
        source for source in requested if source not in wired)
    if not wired:
        return
    if not isinstance(app.state.repository, PostgresBusinessRepository):
        raise RuntimeError("api_remaining_nightly_postgres_required")
    if (os.environ.get(FEATURE, "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"):
        raise RuntimeError("api_remaining_nightly_publication_gate_required")
    users = {source: UserContext(
        user_id=f"api-source-nightly:{source}", role="super_admin", org_id="local")
        for source in wired if source != "payment"}
    workers = {}
    if "payment" in wired:
        authorizer = getattr(app.state, "scheduled_original_import_authorizer", None)
        schedule = getattr(authorizer, "__self__", None)
        if (not isinstance(schedule, ApiSourceNightlySchedule)
                or getattr(authorizer, "__func__", None)
                is not ApiSourceNightlySchedule.require_backend_import_authorization
                or schedule.repository is not app.state.repository
                or schedule.pool is not app.state.repository._pool
                or schedule.pool is not getattr(app.state, "async_postgres_pool", None)
                or not callable(schedule.current_actor_resolver)):
            raise RuntimeError("api_payment_backend_identity_unwired")
        workers["payment"] = ConfiguredPaymentSourceWorker(
            app.state.repository, app=app, transport=payment_transport,
            schedule=schedule)
    for source in wired:
        if source == "payment":
            continue
        workers[source] = build_business_source_worker(
            app.state.repository, user=users[source], source_id=source,
            fetch_verified_packet=fetchers[source])
    app.state.remaining_source_nightly_workers = workers
    stop = asyncio.Event()
    app.state.remaining_source_nightly_stop = stop

    async def start():
        if app.state.remaining_source_nightly_tasks:
            raise RuntimeError("api_remaining_nightly_already_started")
        for source in wired:
            if source != "payment":
                await workers[source].schedule.status(source, user=users[source])
        app.state.remaining_source_nightly_tasks = {
            source: asyncio.create_task(
                workers[source].run(stop, poll_seconds=60),
                name=f"api-source-nightly:{source}")
            for source in wired}

    async def shutdown():
        stop.set()
        tasks = list(app.state.remaining_source_nightly_tasks.values())
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=10)
            except TimeoutError:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    app.state.remaining_source_nightly_shutdown = shutdown
    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    def require_admin(user):
        if user.org_id != "local" or user.role not in {"admin", "super_admin"}:
            raise HTTPException(403, detail={"code": "api_source_nightly_forbidden"})

    async def response(source, request, user):
        status = await workers[source].schedule.status(source, user=user)
        task = request.app.state.remaining_source_nightly_tasks.get(source)
        status["worker_state"] = (
            "not_started" if task is None else "running" if not task.done()
            else "stopped" if task.cancelled() or task.exception() is None
            else "failed")
        if source in ROLES:
            status["source_capture"] = await ApiBusinessSourceCapturePublication(
                app.state.repository).financial_status(source, user=user)
        return status

    def install_source_routes(source):
        router = APIRouter(prefix=f"/api-sources/{source}/nightly",
                           tags=["api-source-nightly"])

        async def status(request: Request, user=Depends(authenticate)):
            require_admin(user)
            return await response(source, request, user)

        async def configure(body: SourceScheduleConfig, request: Request,
                            user=Depends(authenticate)):
            require_admin(user)
            task = request.app.state.remaining_source_nightly_tasks.get(source)
            if body.enabled and (task is None or task.done()):
                raise HTTPException(
                    503, detail={"code": "api_source_nightly_worker_not_running"})
            actor_binding = {"bind_import_actor": True} if source == "payment" else {}
            await workers[source].schedule.configure(
                source, user=user, enabled=body.enabled,
                time_zone=body.time_zone, local_time=body.local_time, **actor_binding)
            return await response(source, request, user)

        router.add_api_route("", status, methods=["GET"])
        router.add_api_route("", configure, methods=["PUT"])
        app.include_router(router)

    for source in wired:
        install_source_routes(source)

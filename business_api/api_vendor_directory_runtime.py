"""Default-off product entry for the complete vendor directory and its output jobs."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import time

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.errors import LockNotAvailable, QueryCanceled
from pydantic import BaseModel, ConfigDict, Field

from .api_source_nightly_worker import (
    FEATURE, ApiSourceNightlyWorker, OriginalMasterImportAdapter, SourceRetryableError,
)
from .api_vendor_directory_capture import capture_vendor_directory
from .api_vendor_directory_publication import VendorDirectoryWorkerAdapter
from .api_vendor_directory_read_status import mount_financial_status_route
from .api_source_nightly_schedule import (
    ORIGINAL_IMPORT_DENIED, _scheduled_actor, require_original_import_config_authority,
)
from .models import UserContext
from .postgres_repository import PostgresBusinessRepository
from .sessions import PostgresSessionChecker

ENABLED = "BUSINESS_API_VENDOR_DIRECTORY_RUNTIME_ENABLED"
SOURCE = "vendor_master"
CAPTURE_MODE = "BUSINESS_API_VENDOR_CAPTURE_MODE"
LOG = logging.getLogger(__name__)


class VendorScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time_zone: str
    local_time: time
    expected_config_revision: int | None = Field(default=None, ge=0, strict=True)
    original_import_authorization: dict | None = None


_TICK_CODES = frozenset({
    ORIGINAL_IMPORT_DENIED,
    'api_vendor_directory_recalculation_source_changed',
    'api_vendor_retained_payment_unready', 'api_vendor_retained_payment_outcome_unknown',
    'api_vendor_retained_payment_output_missing',
    'api_vendor_directory_recalculation_not_published',
    'api_vendor_directory_recalculation_output_missing',
    'api_vendor_directory_source_not_initialized', 'api_atomic_prior_inputs_pending',
    'api_atomic_job_claim_changed', 'api_atomic_handler_not_allowed',
    'api_atomic_job_bound', 'api_interactive_inputs_busy', 'api_hot_promotion_disabled',
})
_TICK_CLASSES = frozenset({
    'ValueError', 'TimeoutError', 'ReadModelUnavailable', 'SourceRetryableError', 'LockNotAvailable',
    'QueryCanceled', 'InsufficientPrivilege', 'UniqueViolation', 'SerializationFailure',
    'DeadlockDetected', 'OperationalError', 'UndefinedTable', 'UndefinedColumn',
    'NotNullViolation', 'ForeignKeyViolation', 'CheckViolation', 'ReadOnlySqlTransaction',
    'AdminShutdown', 'PoolTimeout',
})

_TICK_SQLSTATES = frozenset({'42501', '23505', '40001', '40P01', '57014',
    '55P03', '42P01', '42703', '23502', '23503', '23514', '25006', '57P01',
    '08006', '08001', '53300'})


def _safe_tick_failure(error):
    # Never serialize exception text, parameters, SQL, headers or credentials.
    name = type(error).__name__
    args = getattr(error, 'args', ())
    code = getattr(error, 'code', None)
    if type(code) is not str or code not in _TICK_CODES:
        code = args[0] if len(args) == 1 and type(args[0]) is str and args[0] in _TICK_CODES else None
    state = getattr(error, 'sqlstate', None)
    if type(state) is not str or state not in _TICK_SQLSTATES:
        state = None
    return {'error_class': name if name in _TICK_CLASSES else 'OtherError',
            'code': code, 'sqlstate': state}


async def _run_enabled_tick(worker, adapter, *, original_excel=False):
    """Retry durable financial work even when this tick's capture fails."""
    source_failure = None
    # This explicitly admitted repair consumes retained inputs only. Production
    # keeps its normal schedule/capture path when the fixed flag is absent.
    if original_excel or os.environ.get("BUSINESS_API_VENDOR_RETAINED_PAYMENT_PROJECTION_ENABLED") != "1":
        try:
            await worker.run_once()
        except asyncio.CancelledError:
            raise
        except (SourceRetryableError, LockNotAvailable, QueryCanceled, TimeoutError) as exc:
            source_failure = _safe_tick_failure(exc)
            LOG.warning("vendor_directory_source_tick_failed error_type=%s",
                        type(exc).__name__)
    try:
        await adapter.reconcile_pending()
    except ValueError as exc:
        if str(exc) != "api_vendor_directory_source_not_initialized":
            raise
    return source_failure


def install_vendor_directory_runtime(app, authenticate, *, packet_fetcher=None,
                                     original_master_import_factory=None):
    """Register authenticated status and two bounded ticks only when opted in."""
    app.state.vendor_directory_worker = None
    app.state.vendor_directory_task = None
    app.state.vendor_directory_shutdown = None
    app.state.vendor_directory_last_failure = None
    if os.environ.get(ENABLED, "0") != "1":
        return
    if not isinstance(app.state.repository, PostgresBusinessRepository):
        raise RuntimeError("api_vendor_directory_postgres_required")
    if (os.environ.get(FEATURE, "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"):
        raise RuntimeError("api_vendor_directory_publication_gate_required")
    capture_mode = os.environ.get(CAPTURE_MODE, "in_process")
    original_excel = capture_mode == "original_excel"
    if original_excel:
        if not callable(original_master_import_factory):
            raise RuntimeError("api_vendor_original_excel_unwired")
        adapter = original_master_import_factory(app=app, source_id=SOURCE)
        if (not isinstance(adapter, OriginalMasterImportAdapter) or adapter.source_id != SOURCE
                or adapter.repository is not app.state.repository
                or adapter.service is not app.state.secure_import_service
                or adapter.sessions is not app.state.session_checker
                or not isinstance(adapter.sessions, PostgresSessionChecker) or not adapter.sessions.enabled):
            raise RuntimeError("api_vendor_original_excel_binding_changed")
        user = adapter.user
    else:
        if capture_mode != "in_process":
            raise RuntimeError("api_vendor_directory_capture_mode_invalid")
        user = UserContext(user_id="api-source-nightly:vendor-master",
                           role="super_admin", org_id="local")
        adapter = VendorDirectoryWorkerAdapter(
            app.state.repository, user=user,
            fetch_packet=packet_fetcher or capture_vendor_directory)
    worker = ApiSourceNightlyWorker(
        app.state.repository, user=user, source_id=SOURCE,
        collector=adapter.collect, publisher=adapter.publish,
        schedule=adapter.schedule if original_excel else None)
    app.state.vendor_directory_worker = worker
    stop = asyncio.Event()

    async def loop():
        while not stop.is_set():
            try:
                state = await worker.schedule.status(SOURCE, user=user)
                config = state.get("config") or {}
                if config.get("enabled") and config.get("publish_enabled"):
                    app.state.vendor_directory_last_failure = await _run_enabled_tick(
                        worker, adapter, original_excel=original_excel)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if (original_excel and _scheduled_actor(SOURCE, user)
                        and not (isinstance(exc, ValueError) and exc.args == (ORIGINAL_IMPORT_DENIED,))):
                    raise
                # A failed output job leaves the old output readable and a
                # durable pending state. The next tick retries that state.
                app.state.vendor_directory_last_failure = _safe_tick_failure(exc)
                LOG.warning("vendor_directory_tick_failed error_type=%s",
                            type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except TimeoutError:
                pass

    async def start():
        if app.state.vendor_directory_task is not None:
            raise RuntimeError("api_vendor_directory_already_started")
        if original_excel and not _scheduled_actor(SOURCE, user):
            await adapter._active()
        await worker.schedule.status(SOURCE, user=user)
        app.state.vendor_directory_task = asyncio.create_task(
            loop(), name="api-vendor-directory-nightly")

    async def shutdown():
        stop.set()
        task = app.state.vendor_directory_task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.state.vendor_directory_shutdown = shutdown
    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    async def original_financial_status(*, user):
        if user.org_id != "local" or not user.user_id:
            raise ValueError("api_vendor_directory_read_forbidden")
        result = adapter.last_import_result or {}
        return {"financial_state": "not_ready", "financial_is_current": False,
            "source_head": None, "displayed_financial_revision": None,
            "last_confirmed_financial_revision": None, "ready_financial_revision": None,
            "original_import": {"status": "committed" if result.get("ok") is True else "not_verified",
                **{key: result.get(key) for key in ("import_type", "audit_id", "operation_id",
                   "diagnostics_id", "revision", "rows_imported", "rows_changed", "business_changed")}},
            "post_commit_compute": {"status": adapter.last_compute.get("status", "pending"),
                "target_job_ids": [job["job_id"] for job in result.get("queued_jobs", [])]}}

    mount_financial_status_route(app, require_user=authenticate,
        status_reader=original_financial_status if original_excel else None)

    router = APIRouter(prefix="/api-sources/vendor-master/nightly",
                       tags=["api-source-vendor"])

    def require_admin(request_user):
        if request_user.org_id != "local" or request_user.role not in {"admin", "super_admin"}:
            raise HTTPException(403, detail={"code": "api_vendor_directory_nightly_forbidden"})

    @router.get("")
    async def status(request: Request, request_user=Depends(authenticate)):
        require_admin(request_user)
        schedule = await worker.schedule.status(SOURCE, user=request_user)
        task = request.app.state.vendor_directory_task
        schedule["worker_state"] = (
            "not_started" if task is None else "running" if not task.done()
            else "stopped" if task.cancelled() or task.exception() is None else "failed")
        if original_excel:
            financial = await original_financial_status(user=request_user)
            schedule["financial"] = {key: value for key, value in financial.items()
                                     if key not in {"original_import", "post_commit_compute"}}
            schedule["original_import"] = financial["original_import"]
            schedule["post_commit_compute"] = financial["post_commit_compute"]
        else:
            schedule["financial"] = await adapter.publication.financial_status(user=request_user)
        schedule["last_tick_failure"] = request.app.state.vendor_directory_last_failure
        schedule["execution_mode"] = ("original_excel" if original_excel else "reconciliation" if os.environ.get(
            "BUSINESS_API_VENDOR_RETAINED_PAYMENT_PROJECTION_ENABLED") == "1" else "nightly")
        return schedule

    @router.put("")
    async def configure(body: VendorScheduleConfig, request: Request,
                        request_user=Depends(authenticate)):
        require_admin(request_user)
        task = request.app.state.vendor_directory_task
        if body.enabled and (task is None or task.done()):
            raise HTTPException(503, detail={"code": "api_vendor_directory_worker_not_running"})
        options = {}
        if body.original_import_authorization is not None:
            if not original_excel:
                raise HTTPException(400, detail={"code": "api_vendor_original_excel_unwired"})
            session = await require_original_import_config_authority(request.app, user=request_user,
                source_id=SOURCE, session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))
            options.update(original_import_authorization=body.original_import_authorization,
                authorization_deadline=request.app.state.original_master_import_authorization_deadline,
                actor_session_id=session)
        try:
            await worker.schedule.configure(
                SOURCE, user=request_user, enabled=body.enabled,
                time_zone=body.time_zone, local_time=body.local_time,
                expected_config_revision=body.expected_config_revision, **options)
        except ValueError as error:
            if error.args == ("api_source_schedule_config_revision_changed",):
                raise HTTPException(409, detail={"code": error.args[0]}) from None
            if error.args in ((ORIGINAL_IMPORT_DENIED,), ("api_source_original_import_authorization_invalid",)):
                raise HTTPException(403, detail={"code": error.args[0]}) from None
            raise
        return await worker.schedule.status(SOURCE, user=request_user)

    app.include_router(router)
